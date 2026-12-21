"""Deterministic anti-spam, cooldown, and circuit-breaker policies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .models import TimerState, utc_now


@dataclass(slots=True)
class CooldownPolicy:
    """Guards against spamming users or triggering infinite agent loops.

    Evaluated deterministically *before* calling any LLM so blocked checks
    cost zero tokens.
    """

    min_idle_seconds: float = 30.0
    cooldown_seconds: float = 120.0
    max_consecutive_unanswered: int = 2
    max_per_day: int = 10
    quiet_hours_utc: tuple[int, int] | None = None
    dedup_window_seconds: float = 0.0

    def check(
        self,
        state: TimerState,
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Return ``(allowed, reason)`` for whether evaluation may proceed."""
        current = now or utc_now()
        state.roll_day_if_needed(current)

        if self.quiet_hours_utc is not None:
            start_h, end_h = self.quiet_hours_utc
            hour = current.hour
            in_quiet = (
                start_h <= hour < end_h
                if start_h < end_h
                else (hour >= start_h or hour < end_h)
            )
            if in_quiet:
                return False, f"quiet_hours_active ({start_h}:00-{end_h}:00 UTC)"

        idle = state.idle_seconds(current)
        if idle < self.min_idle_seconds:
            return (
                False,
                f"idle_below_threshold ({idle:.1f}s < {self.min_idle_seconds:.1f}s)",
            )

        if state.consecutive_proactive_count >= self.max_consecutive_unanswered:
            return (
                False,
                f"max_consecutive_unanswered_reached ({state.consecutive_proactive_count})",
            )

        if state.total_proactive_today >= self.max_per_day:
            return False, f"max_per_day_reached ({state.total_proactive_today})"

        since_last = state.seconds_since_last_proactive(current)
        if since_last is not None and since_last < self.cooldown_seconds:
            return (
                False,
                f"cooldown_active ({since_last:.1f}s < {self.cooldown_seconds:.1f}s)",
            )

        return True, "allowed"
