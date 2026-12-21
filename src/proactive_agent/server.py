"""Zero-dependency HTTP sidecar server for language-agnostic integration."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any
from urllib.parse import urlparse

from .engine import ProactiveEngine


class ProactiveSidecarServer:
    """Lightweight HTTP sidecar exposing ProactiveEngine to any language/app."""

    def __init__(
        self,
        engine: ProactiveEngine,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        self.engine = engine
        self.host = host
        self.port = port
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._run_loop, daemon=True, name="proactive-engine-loop"
        )
        self._httpd: ThreadingHTTPServer | None = None

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _eval_sync(
        self,
        session_id: str,
        mode: str,
        available_agents: dict[str, str] | None,
        extra_context: dict[str, Any] | None,
    ) -> dict[str, Any]:
        fut = asyncio.run_coroutine_threadsafe(
            self.engine.evaluate_session(
                session_id=session_id,
                mode=mode,  # type: ignore[arg-type]
                available_agents=available_agents,
                extra_context=extra_context,
            ),
            self._loop,
        )
        decision = fut.result(timeout=30.0)
        return asdict(decision)

    def start(self, blocking: bool = False) -> tuple[str, int]:
        """Start the HTTP server (and background asyncio loop)."""
        if not self._loop_thread.is_alive():
            self._loop_thread.start()

        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(self, status: int, data: Any) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length == 0:
                    return {}
                raw = self.rfile.read(length).decode("utf-8")
                return json.loads(raw)

            def do_GET(self) -> None:
                path = urlparse(self.path).path.rstrip("/")
                if path == "/health":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "sessions": len(server_ref.engine.list_sessions()),
                        },
                    )
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "state":
                    session_id = parts[1]
                    state = server_ref.engine.get_state(session_id)
                    events = [
                        e.to_dict() for e in server_ref.engine.get_events(session_id)[-10:]
                    ]
                    messages = [
                        m.to_openai_dict()
                        for m in server_ref.engine.get_messages(session_id)[-10:]
                    ]
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "session_id": state.session_id,
                            "idle_seconds": state.idle_seconds(
                                server_ref.engine._now_fn()
                            ),
                            "consecutive_proactive_count": state.consecutive_proactive_count,
                            "total_proactive_today": state.total_proactive_today,
                            "last_decision_reason": state.last_decision_reason,
                            "recent_events": events,
                            "recent_messages": messages,
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def do_POST(self) -> None:
                path = urlparse(self.path).path.rstrip("/")
                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"error": f"invalid_json: {exc}"}
                    )
                    return

                if path == "/events":
                    session_id = body.get("session_id")
                    kind = body.get("kind")
                    if not session_id or not kind:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST,
                            {"error": "session_id and kind are required"},
                        )
                        return
                    ev = server_ref.engine.record_event(
                        session_id=str(session_id),
                        kind=str(kind),
                        payload=body.get("payload") or {},
                        source=str(body.get("source", "http")),
                        reset_idle=bool(body.get("reset_idle", True)),
                    )
                    self._send_json(HTTPStatus.CREATED, ev.to_dict())
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "messages":
                    session_id = parts[1]
                    role = body.get("role", "user")
                    content = body.get("content", "")
                    if not content:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST, {"error": "content is required"}
                        )
                        return
                    msg = server_ref.engine.record_message(
                        session_id=session_id,
                        role=role,
                        content=str(content),
                        metadata=body.get("metadata") or {},
                    )
                    self._send_json(HTTPStatus.CREATED, msg.to_openai_dict())
                    return

                if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "evaluate":
                    session_id = parts[1]
                    mode = body.get("mode", "chat")
                    result = server_ref._eval_sync(
                        session_id=session_id,
                        mode=mode,
                        available_agents=body.get("available_agents"),
                        extra_context=body.get("extra_context"),
                    )
                    self._send_json(HTTPStatus.OK, result)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        bound_host, bound_port = self._httpd.server_address[:2]
        if blocking:
            self._httpd.serve_forever()
        else:
            t = threading.Thread(
                target=self._httpd.serve_forever, daemon=True, name="proactive-http"
            )
            t.start()
        return str(bound_host), int(bound_port)

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
