from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

import pytest

from proactive_agent import (
    CallableLLM,
    CooldownPolicy,
    OpenAICompatibleLLM,
    ProactiveEngine,
    RuleBasedLLM,
)


@pytest.mark.asyncio
async def test_openai_compatible_llm_retries_on_503_and_parses_response():
    attempts = 0

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            nonlocal attempts
            attempts += 1
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            if attempts == 1:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"busy")
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            body = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "should_act": True,
                                    "action_type": "chat_nudge",
                                    "message": "Still there?",
                                    "reason": "mocked",
                                    "confidence": 0.8,
                                }
                            )
                        }
                    }
                ]
            }
            self.wfile.write(json.dumps(body).encode("utf-8"))

    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        llm = OpenAICompatibleLLM(
            model="test-mini",
            api_key="sk-test",
            base_url=f"http://127.0.0.1:{port}/v1",
            max_retries=2,
            retry_backoff_seconds=0.01,
        )
        engine = ProactiveEngine(
            llm=llm,
            policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
        )
        decision = await engine.evaluate_session("s1", mode="chat")
        assert attempts == 2
        assert decision.should_act
        assert decision.message == "Still there?"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.asyncio
async def test_malformed_llm_json_fails_safely():
    engine = ProactiveEngine(
        llm=CallableLLM(lambda _s, _u: "not valid json at all"),
        policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
    )
    decision = await engine.evaluate_session("s1", mode="chat")
    assert not decision.should_act
    assert "llm_error" in decision.reason


@pytest.mark.asyncio
async def test_rule_based_llm_chat_and_autonomous():
    llm = RuleBasedLLM(default_agent="helper")
    chat_raw = await llm.complete("", "MODE: chat")
    assert json.loads(chat_raw)["action_type"] == "chat_nudge"
    auto_raw = await llm.complete("", "MODE: autonomous")
    assert json.loads(auto_raw)["target_agent"] == "helper"


@pytest.mark.asyncio
async def test_openrouter_preset_sends_reasoning_disabled_and_falls_back():
    captured_payload: dict = {}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            captured_payload.update(json.loads(self.rfile.read(length).decode("utf-8")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            body = {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "reasoning": json.dumps(
                                {
                                    "should_act": True,
                                    "action_type": "chat_nudge",
                                    "message": "From reasoning fallback",
                                    "reason": "ok",
                                    "confidence": 0.85,
                                }
                            ),
                        }
                    }
                ]
            }
            self.wfile.write(json.dumps(body).encode("utf-8"))

    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        llm = OpenAICompatibleLLM.openrouter(api_key="sk-or-test")
        llm.base_url = f"http://127.0.0.1:{port}/v1"
        engine = ProactiveEngine(
            llm=llm,
            policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
        )
        dec = await engine.evaluate_session("s-or", mode="chat")
        assert captured_payload["reasoning"] == {"enabled": False}
        assert dec.should_act
        assert dec.message == "From reasoning fallback"
    finally:
        httpd.shutdown()
        httpd.server_close()
