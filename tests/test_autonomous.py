from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

import pytest

from proactive_agent import (
    AgentTarget,
    AutonomousMonitor,
    CallableLLM,
    CooldownPolicy,
    ProactiveEngine,
    WakeUpDispatcher,
    WakeUpPayload,
)


@pytest.mark.asyncio
async def test_autonomous_monitor_wakes_target_agent_and_enforces_cooldown():
    clock = [datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)]
    woken: list[WakeUpPayload] = []

    llm = CallableLLM(
        lambda _s, _u: json.dumps(
            {
                "should_act": True,
                "action_type": "wake_agent",
                "target_agent": "followup_agent",
                "suggested_goal": "Send follow-up email",
                "reason": "User idle after pricing click",
                "confidence": 0.92,
            }
        )
    )

    engine = ProactiveEngine(
        llm=llm,
        policy=CooldownPolicy(
            min_idle_seconds=60,
            cooldown_seconds=300,
            max_consecutive_unanswered=1,
        ),
        now_fn=lambda: clock[0],
    )
    monitor = AutonomousMonitor(engine=engine)
    monitor.register_agent(
        AgentTarget(
            name="followup_agent",
            description="Sends follow-up emails",
            handler=lambda payload: woken.append(payload),
        )
    )

    monitor.track_event("acct-7", "clicked_pricing", {"tier": "pro"})

    # Before idle threshold -> blocked
    d1, ok1 = await monitor.evaluate_and_dispatch("acct-7")
    assert not d1.should_act and not ok1

    # After idle threshold -> wakes agent
    clock[0] += timedelta(seconds=120)
    d2, ok2 = await monitor.evaluate_and_dispatch("acct-7")
    assert d2.should_act and ok2
    assert len(woken) == 1
    assert woken[0].target_agent == "followup_agent"
    assert woken[0].suggested_goal == "Send follow-up email"

    # Immediate re-run -> blocked by circuit breaker (no infinite loop)
    clock[0] += timedelta(seconds=400)
    d3, ok3 = await monitor.evaluate_and_dispatch("acct-7")
    assert not d3.should_act and not ok3
    assert d3.blocked_by_policy


@pytest.mark.asyncio
async def test_webhook_dispatcher_retries_and_delivers_payload():
    received: list[dict] = []
    attempts = 0

    class _WebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            nonlocal attempts
            attempts += 1
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if attempts == 1:
                self.send_response(500)
                self.end_headers()
                return
            received.append(body)
            self.send_response(200)
            self.end_headers()

    httpd = HTTPServer(("127.0.0.1", 0), _WebhookHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    try:
        dispatcher = WakeUpDispatcher(max_retries=2, retry_backoff_seconds=0.01)
        dispatcher.register(
            AgentTarget(
                name="webhook_agent",
                description="Receives webhook wake-ups",
                webhook_url=f"http://127.0.0.1:{port}/hook",
            )
        )
        result = await dispatcher.dispatch_with_result(
            WakeUpPayload(
                target_agent="webhook_agent",
                session_id="u42",
                reason="idle",
                suggested_goal="Send email",
                idle_seconds=120.0,
                recent_events=[],
            )
        )
        assert result.success
        assert attempts == 2
        assert len(received) == 1
        assert received[0]["session_id"] == "u42"
    finally:
        httpd.shutdown()
        httpd.server_close()
