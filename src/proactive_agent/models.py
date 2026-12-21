"""Core data models for the proactive_agent framework."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
import uuid


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


@dataclass(slots=True)
class Event:
    """A timestamped signal or interaction observed by the proactive engine."""

    kind: str
    session_id: str
    source: str = "system"
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=utc_now)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "session_id": self.session_id,
            "source": self.source,
            "payload": self.payload,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass(slots=True)
class Message:
    """A single conversational turn, including proactive nudges."""

    role: Literal["user", "assistant", "proactive", "system"]
    content: str
    timestamp: datetime = field(default_factory=utc_now)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_openai_dict(self) -> dict[str, str]:
        """Format for standard OpenAI-style chat APIs.

        Proactive messages are mapped to ``assistant`` with a subtle prefix so
        the downstream main LLM understands it already nudged the user.
        """
        if self.role == "proactive":
            return {
                "role": "assistant",
                "content": f"[Proactive follow-up] {self.content}",
            }
        return {"role": self.role, "content": self.content}


@dataclass(slots=True)
class TimerState:
    """Tracks activity, idle duration, and anti-spam counters per session."""

    session_id: str
    last_activity_at: datetime = field(default_factory=utc_now)
    last_proactive_at: datetime | None = None
    consecutive_proactive_count: int = 0
    total_proactive_today: int = 0
    today_date: str = field(default_factory=lambda: utc_now().strftime("%Y-%m-%d"))
    last_decision_reason: str | None = None

    def idle_seconds(self, now: datetime | None = None) -> float:
        current = now or utc_now()
        return max(0.0, (current - self.last_activity_at).total_seconds())

    def seconds_since_last_proactive(self, now: datetime | None = None) -> float | None:
        if self.last_proactive_at is None:
            return None
        current = now or utc_now()
        return max(0.0, (current - self.last_proactive_at).total_seconds())

    def roll_day_if_needed(self, now: datetime | None = None) -> None:
        current = now or utc_now()
        day_str = current.strftime("%Y-%m-%d")
        if day_str != self.today_date:
            self.today_date = day_str
            self.total_proactive_today = 0


@dataclass(slots=True)
class ProactiveDecision:
    """Structured output from the proactive evaluator."""

    should_act: bool
    action_type: Literal["none", "chat_nudge", "wake_agent"] = "none"
    message: str | None = None
    target_agent: str | None = None
    suggested_goal: str | None = None
    reason: str = ""
    confidence: float = 0.0
    blocked_by_policy: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
