from datetime import datetime, timedelta, timezone

from proactive_agent.models import TimerState
from proactive_agent.policies import CooldownPolicy


def test_policy_blocks_before_min_idle():
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    state = TimerState(session_id="s1", last_activity_at=now)
    policy = CooldownPolicy(min_idle_seconds=30.0)

    allowed, reason = policy.check(state, now + timedelta(seconds=10))
    assert not allowed
    assert "idle_below_threshold" in reason

    allowed, reason = policy.check(state, now + timedelta(seconds=35))
    assert allowed
    assert reason == "allowed"


def test_policy_blocks_max_consecutive_unanswered_and_daily_cap():
    now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
    state = TimerState(
        session_id="s1",
        last_activity_at=now - timedelta(minutes=10),
        consecutive_proactive_count=2,
    )
    policy = CooldownPolicy(min_idle_seconds=10, max_consecutive_unanswered=2)
    allowed, reason = policy.check(state, now)
    assert not allowed
    assert "max_consecutive_unanswered_reached" in reason

    state.consecutive_proactive_count = 0
    state.total_proactive_today = 5
    policy.max_per_day = 5
    allowed, reason = policy.check(state, now)
    assert not allowed
    assert "max_per_day_reached" in reason


def test_policy_quiet_hours_wrap_midnight():
    policy = CooldownPolicy(min_idle_seconds=0, quiet_hours_utc=(22, 7))
    state = TimerState(session_id="s1")

    late_night = datetime(2026, 12, 22, 23, 30, 0, tzinfo=timezone.utc)
    allowed, reason = policy.check(state, late_night)
    assert not allowed
    assert "quiet_hours_active" in reason

    morning = datetime(2026, 12, 22, 8, 0, 0, tzinfo=timezone.utc)
    allowed, _ = policy.check(state, morning)
    assert allowed
