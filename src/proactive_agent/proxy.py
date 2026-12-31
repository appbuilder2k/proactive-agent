"""Proactive Gateway Proxy: transparent LLM API gateway, observer, and SSE streamer."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import threading
import time
from typing import Any
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlparse

from .engine import ProactiveEngine
from .guardrails import GuardDecision, InboundGuard
from .models import ProactiveDecision


class ProactiveGatewayProxy:
    """Drop-in LLM API Gateway & Proactive Observer.

    - Proxies OpenAI-compatible ``/v1/chat/completions`` requests to ``upstream_url``.
    - Runs ``InboundGuard`` (injection defense, rate limit, tiny-LLM scope check,
      circuit breaker) *before* hitting the Main LLM, preventing token burn and
      context pollution.
    - Observes all allowed traffic, auto-injects prior ``[Proactive follow-up]``
      nudges into the next upstream request, and streams proactive nudges over
      SSE (``GET /proactive/stream?session_id=...``).
    """

    def __init__(
        self,
        engine: ProactiveEngine,
        upstream_url: str,
        guard: InboundGuard | None = None,
        host: str = "127.0.0.1",
        port: int = 8765,
        upstream_timeout_seconds: float = 60.0,
    ) -> None:
        self.engine = engine
        self.upstream_url = upstream_url.rstrip("/")
        self.guard = guard or InboundGuard()
        self.host = host
        self.port = port
        self.upstream_timeout_seconds = upstream_timeout_seconds

        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._run_loop, daemon=True, name="proactive-gateway-loop"
        )
        self._httpd: ThreadingHTTPServer | None = None
        self._sse_subscribers: dict[str, list[queue.Queue[str]]] = {}
        self._sse_lock = threading.Lock()
        self._pending_nudges: dict[str, list[str]] = {}

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _publish_sse(self, session_id: str, decision: ProactiveDecision) -> None:
        payload = json.dumps(asdict(decision))
        with self._sse_lock:
            queues = list(self._sse_subscribers.get(session_id, ()))
        for q in queues:
            q.put(payload)

    def _run_coro(self, coro: Any) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=30.0)

    def _forward_upstream(
        self,
        path: str,
        body_bytes: bytes,
        incoming_headers: Any,
    ) -> tuple[int, dict[str, str], bytes]:
        target_url = f"{self.upstream_url}{path}"
        headers = {"Content-Type": "application/json"}
        auth = incoming_headers.get("Authorization")
        if auth:
            headers["Authorization"] = auth

        req = urllib.request.Request(
            target_url, data=body_bytes, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(
                req, timeout=self.upstream_timeout_seconds
            ) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def start(
        self,
        blocking: bool = False,
        proactive_interval_seconds: float | None = None,
    ) -> tuple[str, int]:
        """Start the gateway proxy and optional 24/7 proactive background loop."""
        if not self._loop_thread.is_alive():
            self._loop_thread.start()

        # Register decision handler so proactive ticks push to SSE & pending nudges
        def _on_decision(session_id: str, decision: ProactiveDecision) -> None:
            if decision.should_act and decision.message:
                self.engine.record_message(
                    session_id,
                    role="proactive",
                    content=decision.message,
                    metadata={"reason": decision.reason},
                )
                self._pending_nudges.setdefault(session_id, []).append(decision.message)
                self._publish_sse(session_id, decision)

        self.engine.on_decision(_on_decision)
        if proactive_interval_seconds is not None:
            self._loop.call_soon_threadsafe(
                self.engine.start, proactive_interval_seconds, "chat"
            )

        proxy_ref = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_json(
                self, status: int, data: Any, extra_headers: dict[str, str] | None = None
            ) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if extra_headers:
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length == 0:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/")

                if path == "/health":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "mode": "gateway_proxy",
                            "upstream": proxy_ref.upstream_url,
                            "sessions": len(proxy_ref.engine.list_sessions()),
                        },
                    )
                    return

                if path == "/proactive/stream":
                    qs = parse_qs(parsed.query)
                    session_id = (qs.get("session_id") or ["default"])[0]
                    q: queue.Queue[str] = queue.Queue()
                    with proxy_ref._sse_lock:
                        proxy_ref._sse_subscribers.setdefault(session_id, []).append(q)

                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    try:
                        while True:
                            try:
                                msg = q.get(timeout=15.0)
                                frame = f"event: proactive\ndata: {msg}\n\n".encode("utf-8")
                                self.wfile.write(frame)
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with proxy_ref._sse_lock:
                            subs = proxy_ref._sse_subscribers.get(session_id, [])
                            if q in subs:
                                subs.remove(q)
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "state":
                    session_id = parts[1]
                    state = proxy_ref.engine.get_state(session_id)
                    events = [
                        e.to_dict() for e in proxy_ref.engine.get_events(session_id)[-10:]
                    ]
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "session_id": state.session_id,
                            "idle_seconds": state.idle_seconds(
                                proxy_ref.engine._now_fn()
                            ),
                            "total_proactive_today": state.total_proactive_today,
                            "recent_events": events,
                        },
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path

                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"error": f"invalid_json: {exc}"}
                    )
                    return

                # Proactive evaluation endpoint
                parts = [p for p in path.rstrip("/").split("/") if p]
                if len(parts) == 3 and parts[0] == "sessions" and parts[2] == "evaluate":
                    session_id = parts[1]
                    decision: ProactiveDecision = proxy_ref._run_coro(
                        proxy_ref.engine.evaluate_session(
                            session_id=session_id,
                            mode=body.get("mode", "chat"),
                            available_agents=body.get("available_agents"),
                            extra_context=body.get("extra_context"),
                        )
                    )
                    if decision.should_act and decision.message:
                        proxy_ref.engine.record_message(
                            session_id,
                            role="proactive",
                            content=decision.message,
                            metadata={"reason": decision.reason},
                        )
                        proxy_ref._pending_nudges.setdefault(session_id, []).append(
                            decision.message
                        )
                        proxy_ref._publish_sse(session_id, decision)
                    self._send_json(HTTPStatus.OK, asdict(decision))
                    return

                # OpenAI-compatible chat completions gateway proxy
                if path.rstrip("/") in ("/v1/chat/completions", "/chat/completions"):
                    session_id = (
                        self.headers.get("X-Session-Id")
                        or body.get("user")
                        or "default"
                    )
                    messages = list(body.get("messages") or [])
                    last_user_text = ""
                    for m in reversed(messages):
                        if m.get("role") == "user":
                            last_user_text = str(m.get("content", ""))
                            break

                    # 1. Inbound Guardrail + Circuit Breaker (never pollutes context)
                    guard_res: GuardDecision = proxy_ref._run_coro(
                        proxy_ref.guard.check(session_id, last_user_text)
                    )
                    if not guard_res.allowed:
                        proxy_ref.engine.record_event(
                            session_id=session_id,
                            kind="gateway_blocked",
                            payload={
                                "category": guard_res.category,
                                "reason": guard_res.reason,
                            },
                            source="gateway_guard",
                            reset_idle=False,
                        )
                        refusal = (
                            guard_res.refusal_message
                            or "Request blocked by LLM gateway policy."
                        )
                        self._send_json(
                            HTTPStatus.OK,
                            {
                                "id": f"gw-blocked-{int(time.time())}",
                                "object": "chat.completion",
                                "model": body.get("model", "proactive-gateway"),
                                "choices": [
                                    {
                                        "index": 0,
                                        "message": {
                                            "role": "assistant",
                                            "content": refusal,
                                        },
                                        "finish_reason": "stop",
                                    }
                                ],
                                "gateway": {
                                    "blocked": True,
                                    "category": guard_res.category,
                                    "reason": guard_res.reason,
                                },
                            },
                            extra_headers={"X-Proactive-Gateway": f"blocked:{guard_res.category}"},
                        )
                        return

                    # 2. Auto-inject any pending [Proactive follow-up] nudges before Main LLM
                    pending = proxy_ref._pending_nudges.pop(session_id, [])
                    if pending and messages:
                        injected = [
                            {
                                "role": "assistant",
                                "content": f"[Proactive follow-up] {nudge}",
                            }
                            for nudge in pending
                        ]
                        # Insert right before the latest user message
                        messages = messages[:-1] + injected + [messages[-1]]
                        body["messages"] = messages

                    # 3. Record allowed user message & forward to Main LLM
                    if last_user_text:
                        proxy_ref.engine.record_message(
                            session_id, role="user", content=last_user_text
                        )

                    t0 = time.monotonic()
                    status, _resp_headers, resp_bytes = proxy_ref._forward_upstream(
                        path,
                        json.dumps(body).encode("utf-8"),
                        self.headers,
                    )
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

                    # 4. Observe upstream response
                    try:
                        resp_json = json.loads(resp_bytes.decode("utf-8"))
                        reply_text = (
                            (resp_json.get("choices") or [{}])[0]
                            .get("message", {})
                            .get("content", "")
                        )
                        if reply_text:
                            proxy_ref.engine.record_message(
                                session_id,
                                role="assistant",
                                content=reply_text,
                                metadata={"latency_ms": latency_ms, "status": status},
                            )
                    except Exception:
                        proxy_ref.engine.record_event(
                            session_id,
                            kind="upstream_response",
                            payload={"status": status, "latency_ms": latency_ms},
                            source="gateway_proxy",
                        )

                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp_bytes)))
                    self.send_header("X-Proactive-Gateway", "passed")
                    self.end_headers()
                    self.wfile.write(resp_bytes)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        bound_host, bound_port = self._httpd.server_address[:2]
        if blocking:
            self._httpd.serve_forever()
        else:
            t = threading.Thread(
                target=self._httpd.serve_forever,
                daemon=True,
                name="proactive-gateway-http",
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
