"""Deterministic trigger rules for event correlation and zero-cost pre-checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from .models import Event, ProactiveDecision, TimerState


class TriggerRule(Protocol):
    """A deterministic rule that can propose a proactive action without an LLM."""

    name: str

    def evaluate(
        self,
        state: TimerState,
        events: list[Event],
        now: datetime,
    ) -> ProactiveDecision | None:
        ...


@dataclass(slots=True)
class EventAbsenceRule:
    """Fires when ``after_event`` occurred, ``missing_event`` never followed,
    and at least ``wait_seconds`` have elapsed since ``after_event``.

    Example: User ``viewed_pricing`` but did not ``checkout_completed`` within 3600s.
    """

    name: str
    after_event: str
    missing_event: str
    wait_seconds: float
    target_agent: str
    suggested_goal: str

    def evaluate(
        self,
        state: TimerState,
        events: list[Event],
        now: datetime,
    ) -> ProactiveDecision | None:
        last_trigger: Event | None = None
        for ev in events:
            if ev.kind == self.after_event:
                last_trigger = ev
        if last_trigger is None:
            return None

        # Did missing_event occur after last_trigger?
        for ev in events:
            if ev.kind == self.missing_event and ev.timestamp >= last_trigger.timestamp:
                return None

        elapsed = (now - last_trigger.timestamp).total_seconds()
        if elapsed < self.wait_seconds:
            return None

        return ProactiveDecision(
            should_act=True,
            action_type="wake_agent",
            target_agent=self.target_agent,
            suggested_goal=self.suggested_goal,
            reason=(
                f"Rule '{self.name}': '{self.after_event}' occurred {elapsed:.0f}s ago "
                f"without '{self.missing_event}'."
            ),
            confidence=1.0,
            metadata={"rule": self.name},
        )


@dataclass(slots=True)
class EventCountRule:
    """Fires when ``event_kind`` occurs at least ``threshold`` times within ``window_seconds``."""

    name: str
    event_kind: str
    threshold: int
    window_seconds: float
    target_agent: str
    suggested_goal: str

    def evaluate(
        self,
        state: TimerState,
        events: list[Event],
        now: datetime,
    ) -> ProactiveDecision | None:
        cutoff = now - timedelta(seconds=self.window_seconds)
        count = sum(
            1 for ev in events if ev.kind == self.event_kind and ev.timestamp >= cutoff
        )
        if count < self.threshold:
            return None
        return ProactiveDecision(
            should_act=True,
            action_type="wake_agent",
            target_agent=self.target_agent,
            suggested_goal=self.suggested_goal,
            reason=(
                f"Rule '{self.name}': '{self.event_kind}' occurred {count} times "
                f"in last {self.window_seconds:.0f}s."
            ),
            confidence=1.0,
            metadata={"rule": self.name, "count": count},
        )
