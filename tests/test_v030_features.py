from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import urllib.request

from proactive_agent import (
    CooldownPolicy,
    GatewayMetrics,
    GuardPolicy,
    InboundGuard,
    ProactiveEngine,
    ProactiveGatewayProxy,
    ResponseCache,
    RuleBasedLLM,
)


def test_v030_streaming_pii_cache_failover_and_dashboard():
    primary_calls: list[dict] = []
    fallback_calls: list[dict] = []
    fail_primary = [False]

    class _PrimaryUpstream(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            primary_calls.append(body)

            if fail_primary[0]:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"primary down")
                return

            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    {"choices": [{"delta": {"content": "Hello "}}]},
                    {"choices": [{"delta": {"content": "world!"}}]},
                ]
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "id": "up-1",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "Primary OK"},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                ).encode("utf-8")
            )

    class _FallbackUpstream(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            fallback_calls.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "id": "fb-1",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "Fallback OK"},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                ).encode("utf-8")
            )

    primary = HTTPServer(("127.0.0.1", 0), _PrimaryUpstream)
    fallback = HTTPServer(("127.0.0.1", 0), _FallbackUpstream)
    p_port = primary.server_address[1]
    f_port = fallback.server_address[1]
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    threading.Thread(target=fallback.serve_forever, daemon=True).start()

    engine = ProactiveEngine(
        llm=RuleBasedLLM(),
        policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
    )
    proxy = ProactiveGatewayProxy(
        engine=engine,
        upstream_url=f"http://127.0.0.1:{p_port}",
        fallback_upstream_url=f"http://127.0.0.1:{f_port}",
        guard=InboundGuard(policy=GuardPolicy(redact_pii=True)),
        cache=ResponseCache(ttl_seconds=60.0),
        metrics=GatewayMetrics(),
        port=0,
    )
    host, port = proxy.start(blocking=False)
    base = f"http://{host}:{port}"

    def _post_chat(content: str, stream: bool = False) -> tuple[bytes, str]:
        req = urllib.request.Request(
            f"{base}/v1/chat/completions",
            data=json.dumps(
                {
                    "model": "gpt-4o",
                    "stream": stream,
                    "messages": [{"role": "user", "content": content}],
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": "s-v3"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            return r.read(), r.headers.get("X-Proactive-Gateway", "")

    try:
        # 1. PII redaction before upstream
        raw1, hdr1 = _post_chat("Email me at alice@example.com with key sk-1234567890abcdef1234")
        assert hdr1 == "passed"
        forwarded_prompt = primary_calls[-1]["messages"][-1]["content"]
        assert "[REDACTED_EMAIL]" in forwarded_prompt
        assert "[REDACTED_KEY]" in forwarded_prompt
        assert "alice@example.com" not in forwarded_prompt

        # 2. Cache hit on identical prompt (primary not called again)
        count_before = len(primary_calls)
        raw2, hdr2 = _post_chat("Email me at alice@example.com with key sk-1234567890abcdef1234")
        assert hdr2 == "cache-hit"
        assert len(primary_calls) == count_before

        # 3. Streaming passthrough (stream=True) + assembled assistant observation
        stream_bytes, hdr3 = _post_chat("Stream greeting", stream=True)
        assert hdr3 == "stream-passed"
        assert b"Hello " in stream_bytes and b"world!" in stream_bytes
        msgs = engine.get_messages("s-v3")
        assert any(m.role == "assistant" and m.content == "Hello world!" for m in msgs)

        # 4. Upstream failover when primary returns 503
        fail_primary[0] = True
        raw4, _ = _post_chat("Trigger failover query")
        assert json.loads(raw4)["choices"][0]["message"]["content"] == "Fallback OK"
        assert len(fallback_calls) == 1

        # 5. Live Webapp Dashboard & Metrics API
        with urllib.request.urlopen(f"{base}/dashboard") as r:
            html = r.read().decode("utf-8")
            assert "proactive-layer" in html
        with urllib.request.urlopen(f"{base}/api/metrics") as r:
            m = json.loads(r.read())
            assert m["requests_total"] == 4
            assert m["cache_hits"] == 1
            assert m["pii_redactions"] == 4  # 2 kinds redacted on each of the 2 requests
            assert m["failovers"] == 1
            assert m["estimated_tokens_saved"] > 0
    finally:
        proxy.stop()
        primary.shutdown()
        primary.server_close()
        fallback.shutdown()
        fallback.server_close()
