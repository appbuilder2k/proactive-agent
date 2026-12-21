from datetime import datetime, timedelta, timezone

import pytest

from proactive_agent import (
    CooldownPolicy,
    EventAbsenceRule,
    EventCountRule,
    ProactiveEngine,
    RuleBasedLLM,
)


@pytest.mark.asyncio
async def test_event_absence_rule_fires_without_llm():
    clock = [datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)]
    rule = EventAbsenceRule(
        name="abandoned_pricing",
        after_event="viewed_pricing",
        missing_event="checkout_completed",
        wait_seconds=600,
        target_agent="sales_agent",
        suggested_goal="Offer onboarding call",
    )
    engine = ProactiveEngine(
        llm=RuleBasedLLM(),
        policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=0),
        rules=[rule],
        now_fn=lambda: clock[0],
    )

    engine.record_event("u1", "viewed_pricing")
    d1 = await engine.evaluate_session("u1", mode="autonomous")
    # Wait < 600s -> rule does not fire, RuleBasedLLM has no default_agent so should_act=False
    assert not d1.should_act

    clock[0] += timedelta(seconds=650)
    d2 = await engine.evaluate_session("u1", mode="autonomous")
    assert d2.should_act
    assert d2.target_agent == "sales_agent"
    assert d2.metadata.get("rule") == "abandoned_pricing"

    # If checkout_completed happens, rule no longer fires
    engine.record_event("u1", "checkout_completed")
    clock[0] += timedelta(seconds=700)
    d3 = await engine.evaluate_session("u1", mode="autonomous")
    assert not d3.should_act


@pytest.mark.asyncio
async def test_event_count_rule_and_dedup():
    clock = [datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)]
    rule = EventCountRule(
        name="error_spike",
        event_kind="api_error",
        threshold=3,
        window_seconds=300,
        target_agent="ops_agent",
        suggested_goal="Inspect error spike",
    )
    engine = ProactiveEngine(
        llm=RuleBasedLLM(),
        policy=CooldownPolicy(
            min_idle_seconds=0,
            cooldown_seconds=0,
            max_consecutive_unanswered=10,
            dedup_window_seconds=600,
        ),
        rules=[rule],
        now_fn=lambda: clock[0],
    )

    for _ in range(3):
        engine.record_event("svc-1", "api_error")

    d1 = await engine.evaluate_session("svc-1", mode="autonomous")
    assert d1.should_act
    assert d1.target_agent == "ops_agent"

    # Within dedup_window_seconds -> blocked
    clock[0] += timedelta(seconds=60)
    d2 = await engine.evaluate_session("svc-1", mode="autonomous")
    assert not d2.should_act
    assert d2.blocked_by_policy
    assert d2.reason == "dedup_window_active"
