from datetime import datetime, timedelta, timezone
import json

import pytest

from proactive_agent import (
    AgentTarget,
    AutonomousMonitor,
    CallableLLM,
    CooldownPolicy,
    ProactiveEngine,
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
