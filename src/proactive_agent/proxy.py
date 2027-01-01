"""Proactive Gateway Proxy: multi-tenant LLM API gateway, test mode, observer, and Web App."""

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

from .accounts import AccountStore, GatewayProfile, UserAccount
from .cache import ResponseCache
from .dashboard import DASHBOARD_HTML
from .engine import ProactiveEngine
from .guardrails import GuardDecision, GuardPolicy, InboundGuard, redact_pii_text
from .metrics import GatewayMetrics
from .models import ProactiveDecision


class ProactiveGatewayProxy:
    """Drop-in LLM API Gateway, Multi-Profile Control Plane, Test Mode & Web App."""

    def __init__(
        self,
        engine: ProactiveEngine,
        upstream_url: str = "https://api.openai.com",
        guard: InboundGuard | None = None,
        cache: ResponseCache | None = None,
        metrics: GatewayMetrics | None = None,
        account_store: AccountStore | None = None,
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
        self.account_store = account_store or AccountStore(":memory:")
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
        self._profile_guards: dict[str, InboundGuard] = {}
        self._profile_caches: dict[str, ResponseCache] = {}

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

    def _get_guard_for_profile(self, profile: GatewayProfile | None) -> InboundGuard:
        if profile is None:
            return self.guard
        cached = self._profile_guards.get(profile.id)
        if (
            cached is None
            or cached.policy.allowed_scope != profile.allowed_scope
            or cached.policy.redact_pii != profile.redact_pii
        ):
            cached = InboundGuard(
                policy=GuardPolicy(
                    allowed_scope=profile.allowed_scope,
                    redact_pii=profile.redact_pii,
                    block_prompt_injections=self.guard.policy.block_prompt_injections,
                    max_requests_per_minute=self.guard.policy.max_requests_per_minute,
                    max_violations_before_trip=self.guard.policy.max_violations_before_trip,
                    circuit_open_seconds=self.guard.policy.circuit_open_seconds,
                ),
                llm=self.guard.llm or self.engine.llm,
            )
            self._profile_guards[profile.id] = cached
        return cached

    def _get_cache_for_profile(self, profile: GatewayProfile | None) -> ResponseCache:
        if profile is None:
            return self.cache
        cached = self._profile_caches.get(profile.id)
        if cached is None or cached.ttl_seconds != profile.cache_ttl_seconds:
            cached = ResponseCache(ttl_seconds=profile.cache_ttl_seconds)
            self._profile_caches[profile.id] = cached
        return cached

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
        if auth and not auth.startswith("Bearer pl_"):
            headers["Authorization"] = auth
        req = urllib.request.Request(
            target_url, data=body_bytes, headers=headers, method="POST"
        )
        return urllib.request.urlopen(req, timeout=self.upstream_timeout_seconds)

    def _forward_upstream(
        self,
        session_id: str,
        primary_url: str,
        fallback_url: str | None,
        path: str,
        body_bytes: bytes,
        incoming_headers: Any,
    ) -> tuple[int, dict[str, str], bytes]:
        try:
            with self._open_upstream(
                primary_url, path, body_bytes, incoming_headers
            ) as resp:
                if resp.status >= 500 and fallback_url:
                    raise urllib.error.HTTPError(
                        resp.url, resp.status, "Upstream 5xx", resp.headers, None
                    )
                return resp.status, dict(resp.headers), resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            status_code = getattr(exc, "code", 502)
            if fallback_url and (
                isinstance(exc, (urllib.error.URLError, TimeoutError))
                or status_code >= 500
            ):
                self.metrics.record_failover(
                    session_id, f"Primary failed ({exc}); using fallback"
                )
                try:
                    with self._open_upstream(
                        fallback_url, path, body_bytes, incoming_headers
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

    def _resolve_auth_user(self, headers: Any) -> UserAccount | None:
        token = headers.get("X-Auth-Token") or ""
        if not token:
            auth = headers.get("Authorization") or ""
            if auth.startswith("Bearer sess_"):
                token = auth[7:].strip()
        if not token:
            return None
        return self.account_store.get_user_by_token(token)

    def _resolve_profile(self, headers: Any) -> GatewayProfile | None:
        auth = headers.get("Authorization") or ""
        if auth.startswith("Bearer pl_"):
            return self.account_store.get_profile_by_key(auth[7:].strip())
        pid = headers.get("X-Profile-Id")
        if pid:
            return self.account_store.get_profile(pid)
        return None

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

            def _require_user(self) -> UserAccount | None:
                user = proxy_ref._resolve_auth_user(self.headers)
                if user is None:
                    self._send_json(
                        HTTPStatus.UNAUTHORIZED, {"error": "authentication_required"}
                    )
                    return None
                return user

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

                if path == "/api/auth/me":
                    user = self._require_user()
                    if user:
                        self._send_json(HTTPStatus.OK, {"user": user.to_dict()})
                    return

                if path == "/api/profiles":
                    user = self._require_user()
                    if user:
                        profiles = [
                            p.to_dict()
                            for p in proxy_ref.account_store.list_profiles(user.id)
                        ]
                        self._send_json(HTTPStatus.OK, {"profiles": profiles})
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
                primary_url: str,
                fallback_url: str | None,
                path: str,
                body_bytes: bytes,
            ) -> None:
                t0 = time.monotonic()
                try:
                    upstream_resp = proxy_ref._open_upstream(
                        primary_url, path, body_bytes, self.headers
                    )
                except Exception as exc:
                    if fallback_url:
                        proxy_ref.metrics.record_failover(
                            session_id, f"Stream primary failed ({exc}); using fallback"
                        )
                        upstream_resp = proxy_ref._open_upstream(
                            fallback_url, path, body_bytes, self.headers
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

            def _process_chat_completion(
                self,
                path: str,
                body: dict[str, Any],
                profile: GatewayProfile | None = None,
                force_test_mode: bool = False,
            ) -> None:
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

                guard = proxy_ref._get_guard_for_profile(profile)
                cache = proxy_ref._get_cache_for_profile(profile)
                primary_url = (
                    profile.upstream_url if profile else proxy_ref.upstream_url
                )
                fallback_url = (
                    profile.fallback_upstream_url
                    if profile
                    else proxy_ref.fallback_upstream_url
                )
                is_test_mode = force_test_mode or (
                    profile.test_mode if profile else False
                )

                # 1. Inbound Guardrail + Circuit Breaker
                guard_res: GuardDecision = proxy_ref._run_coro(
                    guard.check(session_id, last_user_text)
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
                                "test_mode": is_test_mode,
                            },
                        },
                        extra_headers={
                            "X-Proactive-Gateway": f"blocked:{guard_res.category}"
                        },
                    )
                    return

                # 1b. Simple chit-chat handled directly by the tiny model ($0 Main LLM)
                if guard_res.category == "simple_chat" and guard_res.direct_reply:
                    if last_user_text:
                        proxy_ref.engine.record_message(
                            session_id, role="user", content=last_user_text
                        )
                    proxy_ref.engine.record_message(
                        session_id,
                        role="assistant",
                        content=guard_res.direct_reply,
                        metadata={"handled_by": "tiny_model"},
                    )
                    proxy_ref.metrics.record_cache_hit(session_id)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "id": f"gw-tiny-{int(time.time())}",
                            "object": "chat.completion",
                            "model": body.get("model", "proactive-1.5b"),
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": guard_res.direct_reply,
                                    },
                                    "finish_reason": "stop",
                                }
                            ],
                            "gateway": {
                                "blocked": False,
                                "handled_by": "tiny_model",
                                "category": "simple_chat",
                            },
                        },
                        extra_headers={"X-Proactive-Gateway": "tiny-model-reply"},
                    )
                    return

                # 2. Optional PII & secret redaction before forwarding
                redacted_kinds: list[str] = []
                if guard.policy.redact_pii and last_user_idx >= 0:
                    redacted_text, found_kinds = redact_pii_text(last_user_text)
                    if found_kinds:
                        redacted_kinds = found_kinds
                        last_user_text = redacted_text
                        messages[last_user_idx] = {
                            **messages[last_user_idx],
                            "content": redacted_text,
                        }
                        body["messages"] = messages
                        proxy_ref.metrics.record_pii_redaction(
                            session_id, found_kinds
                        )

                # 3. Response Cache check
                is_stream = bool(body.get("stream", False))
                pending = proxy_ref._pending_nudges.pop(session_id, [])
                model_name = str(body.get("model", "default"))
                cache_key = (
                    cache.make_key(model_name, last_user_text)
                    if (not is_stream and not pending and last_user_text)
                    else None
                )
                if cache_key:
                    cached_bytes = cache.get(cache_key)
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

                # 6. Test Mode (Mock Main LLM at $0) vs Live Upstream
                if is_test_mode:
                    mock_reply = (
                        f"[Test Mode · $0 Main LLM] Received {len(messages)} turn(s). "
                        f"Latest prompt: {last_user_text}"
                    )
                    if redacted_kinds:
                        mock_reply += f" (PII redacted: {', '.join(redacted_kinds)})"
                    resp_obj = {
                        "id": f"gw-test-{int(time.time())}",
                        "object": "chat.completion",
                        "model": model_name,
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": mock_reply,
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "gateway": {
                            "blocked": False,
                            "test_mode": True,
                            "pii_redacted": redacted_kinds,
                            "injected_nudges": pending,
                        },
                    }
                    resp_bytes = json.dumps(resp_obj).encode("utf-8")
                    if cache_key:
                        cache.set(cache_key, resp_bytes)
                    proxy_ref.engine.record_message(
                        session_id,
                        role="assistant",
                        content=mock_reply,
                        metadata={"test_mode": True},
                    )
                    proxy_ref.metrics.record_passed(
                        session_id, latency_ms=1.0, streamed=False
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        resp_obj,
                        extra_headers={"X-Proactive-Gateway": "test-mode-passed"},
                    )
                    return

                encoded_body = json.dumps(body).encode("utf-8")
                if is_stream:
                    self._handle_streaming_chat(
                        session_id, primary_url, fallback_url, path, encoded_body
                    )
                    return

                t0 = time.monotonic()
                status, _resp_headers, resp_bytes = proxy_ref._forward_upstream(
                    session_id,
                    primary_url,
                    fallback_url,
                    path,
                    encoded_body,
                    self.headers,
                )
                latency_ms = round((time.monotonic() - t0) * 1000.0, 1)

                if status == 200 and cache_key:
                    cache.set(cache_key, resp_bytes)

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

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                path = parsed.path
                clean_path = path.rstrip("/")

                try:
                    body = self._read_json()
                except Exception as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"error": f"invalid_json: {exc}"}
                    )
                    return

                # Auth endpoints
                if clean_path == "/api/auth/register":
                    try:
                        user = proxy_ref.account_store.create_user(
                            email=str(body.get("email", "")),
                            name=str(body.get("name", "")),
                            password=str(body.get("password", "")),
                        )
                        token = proxy_ref.account_store.create_auth_token(user.id)
                        default_profile = proxy_ref.account_store.create_profile(
                            user_id=user.id,
                            name="Default Gateway Profile",
                            upstream_url=proxy_ref.upstream_url,
                            fallback_upstream_url=proxy_ref.fallback_upstream_url,
                            allowed_scope=proxy_ref.guard.policy.allowed_scope,
                            redact_pii=proxy_ref.guard.policy.redact_pii,
                            cache_ttl_seconds=proxy_ref.cache.ttl_seconds,
                            test_mode=True,
                        )
                        self._send_json(
                            HTTPStatus.CREATED,
                            {
                                "user": user.to_dict(),
                                "token": token,
                                "default_profile": default_profile.to_dict(),
                            },
                        )
                    except ValueError as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST, {"error": str(exc)}
                        )
                    return

                if clean_path == "/api/auth/login":
                    auth_res = proxy_ref.account_store.authenticate(
                        email=str(body.get("email", "")),
                        password=str(body.get("password", "")),
                    )
                    if auth_res is None:
                        self._send_json(
                            HTTPStatus.UNAUTHORIZED,
                            {"error": "Invalid email or password"},
                        )
                        return
                    user, token = auth_res
                    self._send_json(
                        HTTPStatus.OK, {"user": user.to_dict(), "token": token}
                    )
                    return

                if clean_path == "/api/auth/logout":
                    token = self.headers.get("X-Auth-Token") or ""
                    if token:
                        proxy_ref.account_store.revoke_token(token)
                    self._send_json(HTTPStatus.OK, {"ok": True})
                    return

                # Profiles CRUD
                if clean_path == "/api/profiles":
                    user = self._require_user()
                    if not user:
                        return
                    profile = proxy_ref.account_store.create_profile(
                        user_id=user.id,
                        name=str(body.get("name", "New Profile")),
                        upstream_url=str(
                            body.get("upstream_url") or proxy_ref.upstream_url
                        ),
                        fallback_upstream_url=body.get("fallback_upstream_url") or None,
                        allowed_scope=body.get("allowed_scope") or None,
                        redact_pii=bool(body.get("redact_pii", False)),
                        cache_ttl_seconds=float(body.get("cache_ttl_seconds", 0.0) or 0.0),
                        min_idle_seconds=float(body.get("min_idle_seconds", 30.0) or 30.0),
                        cooldown_seconds=float(body.get("cooldown_seconds", 120.0) or 120.0),
                        test_mode=bool(body.get("test_mode", True)),
                    )
                    self._send_json(HTTPStatus.CREATED, {"profile": profile.to_dict()})
                    return

                # Playground test endpoint
                if clean_path == "/api/playground/test":
                    user = self._require_user()
                    if not user:
                        return
                    profile_id = str(body.get("profile_id", ""))
                    profile = proxy_ref.account_store.get_profile(profile_id)
                    if profile is None or profile.user_id != user.id:
                        self._send_json(
                            HTTPStatus.NOT_FOUND, {"error": "profile_not_found"}
                        )
                        return
                    prompt = str(body.get("prompt", ""))
                    session_id = str(body.get("session_id") or f"pg-{profile.id}")
                    force_test = bool(body.get("test_mode", profile.test_mode))
                    self.headers["X-Session-Id"] = session_id
                    self._process_chat_completion(
                        path="/v1/chat/completions",
                        body={
                            "model": str(body.get("model", "gpt-4o-mini")),
                            "messages": [{"role": "user", "content": prompt}],
                        },
                        profile=profile,
                        force_test_mode=force_test,
                    )
                    return

                parts = [p for p in clean_path.split("/") if p]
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

                if clean_path in ("/v1/chat/completions", "/chat/completions"):
                    profile = proxy_ref._resolve_profile(self.headers)
                    force_test = (
                        self.headers.get("X-Test-Mode", "").lower() == "true"
                    )
                    self._process_chat_completion(
                        path=path,
                        body=body,
                        profile=profile,
                        force_test_mode=force_test,
                    )
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def do_PATCH(self) -> None:
                path = urlparse(self.path).path.rstrip("/")
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "profiles":
                    user = self._require_user()
                    if not user:
                        return
                    try:
                        body = self._read_json()
                    except Exception as exc:
                        self._send_json(
                            HTTPStatus.BAD_REQUEST, {"error": f"invalid_json: {exc}"}
                        )
                        return
                    updated = proxy_ref.account_store.update_profile(
                        parts[2], user.id, body
                    )
                    if updated is None:
                        self._send_json(
                            HTTPStatus.NOT_FOUND, {"error": "profile_not_found"}
                        )
                        return
                    self._send_json(HTTPStatus.OK, {"profile": updated.to_dict()})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def do_DELETE(self) -> None:
                path = urlparse(self.path).path.rstrip("/")
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "profiles":
                    user = self._require_user()
                    if not user:
                        return
                    ok = proxy_ref.account_store.delete_profile(parts[2], user.id)
                    if not ok:
                        self._send_json(
                            HTTPStatus.NOT_FOUND, {"error": "profile_not_found"}
                        )
                        return
                    self._send_json(HTTPStatus.OK, {"deleted": True})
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
