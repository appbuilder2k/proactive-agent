"""Proactive Gateway Proxy: LLM API gateway, streaming passthrough, observer, and dashboard."""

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

from .cache import ResponseCache
from .dashboard import DASHBOARD_HTML
from .engine import ProactiveEngine
from .guardrails import GuardDecision, InboundGuard, redact_pii_text
from .metrics import GatewayMetrics
from .models import ProactiveDecision


class ProactiveGatewayProxy:
    """Drop-in LLM API Gateway, Proactive Observer & Live Dashboard.

    - Proxies OpenAI-compatible ``/v1/chat/completions`` (both JSON and
      ``stream=true`` SSE passthrough) to ``upstream_url`` with optional
      ``fallback_upstream_url`` failover.
    - Runs ``InboundGuard`` (injection defense, rate limit, tiny-LLM scope check,
      circuit breaker) and optional PII redaction *before* hitting the Main LLM.
    - Caches repeated in-scope non-streaming queries when ``cache`` is enabled.
    - Observes all traffic, auto-injects prior ``[Proactive follow-up]`` nudges,
      streams nudges via ``GET /proactive/stream``, and serves a live Webapp
      Dashboard at ``GET /dashboard``.
    """

    def __init__(
        self,
        engine: ProactiveEngine,
        upstream_url: str,
        guard: InboundGuard | None = None,
        cache: ResponseCache | None = None,
        metrics: GatewayMetrics | None = None,
        fallback_upstream_url: str | None = None,
        host: str = "127.0.0.1",
        port: int = 8765,
        upstream_timeout_seconds: float = 60.0,
    ) -> None:
        self.engine = engine
        self.upstream_url = upstream_url.rstrip("/")
        self.fallback_upstream_url = (
            fallback_upstream_url.rstrip("/") if fallback_upstream_url else None
        )
        self.guard = guard or InboundGuard()
        self.cache = cache or ResponseCache(ttl_seconds=0.0)
        self.metrics = metrics or GatewayMetrics()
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

    def _open_upstream(
        self,
        base_url: str,
        path: str,
        body_bytes: bytes,
        incoming_headers: Any,
    ):
        target_url = f"{base_url}{path}"
        headers = {"Content-Type": "application/json"}
        auth = incoming_headers.get("Authorization")
        if auth:
            headers["Authorization"] = auth
        req = urllib.request.Request(
            target_url, data=body_bytes, headers=headers, method="POST"
        )
        return urllib.request.urlopen(req, timeout=self.upstream_timeout_seconds)

    def _forward_upstream(
        self,
        session_id: str,
        path: str,
        body_bytes: bytes,
        incoming_headers: Any,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            with self._open_upstream(
                self.upstream_url, path, body_bytes, incoming_headers
            ) as resp:
                if resp.status >= 500 and self.fallback_upstream_url:
                    raise urllib.error.HTTPError(
                        resp.url, resp.status, "Upstream 5xx", resp.headers, None
                    )
                return resp.status, dict(resp.headers), resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            status_code = getattr(exc, "code", 502)
            if self.fallback_upstream_url and (
                isinstance(exc, (urllib.error.URLError, TimeoutError))
                or status_code >= 500
            ):
                self.metrics.record_failover(
                    session_id, f"Primary failed ({exc}); using fallback"
                )
                try:
                    with self._open_upstream(
                        self.fallback_upstream_url, path, body_bytes, incoming_headers
                    ) as fb_resp:
                        return fb_resp.status, dict(fb_resp.headers), fb_resp.read()
                except urllib.error.HTTPError as fb_exc:
                    return fb_exc.code, dict(fb_exc.headers), fb_exc.read()
            if isinstance(exc, urllib.error.HTTPError):
                return exc.code, dict(exc.headers), exc.read()
            return (
                HTTPStatus.BAD_GATEWAY,
                {},
                json.dumps({"error": f"upstream_error: {exc}"}).encode("utf-8"),
            )

    def start(
        self,
        blocking: bool = False,
        proactive_interval_seconds: float | None = None,
    ) -> tuple[str, int]:
        """Start the gateway proxy and optional 24/7 proactive background loop."""
        if not self._loop_thread.is_alive():
            self._loop_thread.start()

        def _on_decision(session_id: str, decision: ProactiveDecision) -> None:
            if decision.should_act and decision.message:
                self.engine.record_message(
                    session_id,
                    role="proactive",
                    content=decision.message,
                    metadata={"reason": decision.reason},
                )
                self._pending_nudges.setdefault(session_id, []).append(decision.message)
                self.metrics.record_proactive(session_id, decision.message)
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

                if path in ("", "/dashboard"):
                    html_bytes = DASHBOARD_HTML.encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if path == "/api/metrics":
                    snap = proxy_ref.metrics.snapshot(
                        active_sessions=len(proxy_ref.engine.list_sessions())
                    )
                    self._send_json(HTTPStatus.OK, snap)
                    return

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

            def _handle_streaming_chat(
                self,
                session_id: str,
                path: str,
                body_bytes: bytes,
            ) -> None:
                t0 = time.monotonic()
                try:
                    upstream_resp = proxy_ref._open_upstream(
                        proxy_ref.upstream_url, path, body_bytes, self.headers
                    )
                except Exception as exc:
                    if proxy_ref.fallback_upstream_url:
                        proxy_ref.metrics.record_failover(
                            session_id, f"Stream primary failed ({exc}); using fallback"
                        )
                        upstream_resp = proxy_ref._open_upstream(
                            proxy_ref.fallback_upstream_url, path, body_bytes, self.headers
                        )
                    else:
                        self._send_json(
                            HTTPStatus.BAD_GATEWAY, {"error": f"upstream_error: {exc}"}
                        )
                        return

                self.send_response(upstream_resp.status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("X-Proactive-Gateway", "stream-passed")
                self.end_headers()

                assembled_parts: list[str] = []
                try:
                    while True:
                        line = upstream_resp.readline()
                        if not line:
                            break
                        self.wfile.write(line)
                        self.wfile.flush()
                        decoded = line.decode("utf-8", errors="ignore").strip()
                        if decoded.startswith("data:") and decoded != "data: [DONE]":
                            chunk_str = decoded[5:].strip()
                            try:
                                chunk = json.loads(chunk_str)
                                delta = (
                                    (chunk.get("choices") or [{}])[0]
                                    .get("delta", {})
                                    .get("content")
                                )
                                if delta:
                                    assembled_parts.append(delta)
                            except Exception:
                                pass
                finally:
                    upstream_resp.close()

                latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                full_reply = "".join(assembled_parts)
                if full_reply:
                    proxy_ref.engine.record_message(
                        session_id,
                        role="assistant",
                        content=full_reply,
                        metadata={"latency_ms": latency_ms, "stream": True},
                    )
                proxy_ref.metrics.record_passed(
                    session_id, latency_ms=latency_ms, streamed=True
                )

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
                        proxy_ref.metrics.record_proactive(session_id, decision.message)
                        proxy_ref._publish_sse(session_id, decision)
                    self._send_json(HTTPStatus.OK, asdict(decision))
                    return

                if path.rstrip("/") in ("/v1/chat/completions", "/chat/completions"):
                    session_id = (
                        self.headers.get("X-Session-Id")
                        or body.get("user")
                        or "default"
                    )
                    messages = list(body.get("messages") or [])
                    last_user_idx = -1
                    last_user_text = ""
                    for idx in range(len(messages) - 1, -1, -1):
                        if messages[idx].get("role") == "user":
                            last_user_idx = idx
                            last_user_text = str(messages[idx].get("content", ""))
                            break

                    # 1. Inbound Guardrail + Circuit Breaker
                    guard_res: GuardDecision = proxy_ref._run_coro(
                        proxy_ref.guard.check(session_id, last_user_text)
                    )
                    if not guard_res.allowed:
                        proxy_ref.metrics.record_blocked(
                            session_id, guard_res.category, guard_res.reason
                        )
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
                            extra_headers={
                                "X-Proactive-Gateway": f"blocked:{guard_res.category}"
                            },
                        )
                        return

                    # 2. Optional PII & secret redaction before forwarding
                    if proxy_ref.guard.policy.redact_pii and last_user_idx >= 0:
                        redacted_text, found_kinds = redact_pii_text(last_user_text)
                        if found_kinds:
                            last_user_text = redacted_text
                            messages[last_user_idx] = {
                                **messages[last_user_idx],
                                "content": redacted_text,
                            }
                            body["messages"] = messages
                            proxy_ref.metrics.record_pii_redaction(
                                session_id, found_kinds
                            )

                    # 3. Response Cache check (non-streaming only, when no pending nudge)
                    is_stream = bool(body.get("stream", False))
                    pending = proxy_ref._pending_nudges.pop(session_id, [])
                    model_name = str(body.get("model", "default"))
                    cache_key = (
                        proxy_ref.cache.make_key(model_name, last_user_text)
                        if (not is_stream and not pending and last_user_text)
                        else None
                    )
                    if cache_key:
                        cached_bytes = proxy_ref.cache.get(cache_key)
                        if cached_bytes is not None:
                            proxy_ref.metrics.record_cache_hit(session_id)
                            self.send_response(HTTPStatus.OK)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(cached_bytes)))
                            self.send_header("X-Proactive-Gateway", "cache-hit")
                            self.end_headers()
                            self.wfile.write(cached_bytes)
                            return

                    # 4. Auto-inject any pending [Proactive follow-up] nudges
                    if pending and messages:
                        injected = [
                            {
                                "role": "assistant",
                                "content": f"[Proactive follow-up] {nudge}",
                            }
                            for nudge in pending
                        ]
                        messages = messages[:-1] + injected + [messages[-1]]
                        body["messages"] = messages

                    # 5. Record allowed user message
                    if last_user_text:
                        proxy_ref.engine.record_message(
                            session_id, role="user", content=last_user_text
                        )

                    encoded_body = json.dumps(body).encode("utf-8")

                    if is_stream:
                        self._handle_streaming_chat(session_id, path, encoded_body)
                        return

                    t0 = time.monotonic()
                    status, _resp_headers, resp_bytes = proxy_ref._forward_upstream(
                        session_id, path, encoded_body, self.headers
                    )
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

                    if status == 200 and cache_key:
                        proxy_ref.cache.set(cache_key, resp_bytes)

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
                        pass

                    proxy_ref.metrics.record_passed(
                        session_id, latency_ms=latency_ms, streamed=False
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
