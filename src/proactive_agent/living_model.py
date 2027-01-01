"""Time-aware Living Model protocol: compact state tokens and <|SILENT|> control parsing."""

from __future__ import annotations

import json
import re
from typing import Any

from .models import Event, Message, ProactiveDecision, TimerState

SILENT_TOKEN = "<|SILENT|>"


def format_time_aware_state(
    state: TimerState,
    events: list[Event],
    messages: list[Message],
    idle_seconds: float,
    available_agents: dict[str, str] | None = None,
) -> str:
    """Format session state with compact time-aware tokens for tiny models."""
    ev_names = ",".join(e.kind for e in events[-5:]) or "none"
    header = (
        f"<|idle:{idle_seconds:.0f}s|> "
        f"<|unanswered:{state.consecutive_proactive_count}|> "
        f"<|today:{state.total_proactive_today}|> "
        f"<|events:{ev_names}|>"
    )
    lines = [header]
    if available_agents:
        lines.append("AGENTS: " + ", ".join(available_agents.keys()))
    for m in messages[-6:]:
        lines.append(f"[{m.role}] {m.content}")
    return "\n".join(lines)


def parse_living_model_output(raw: str) -> ProactiveDecision:
    """Parse either native control tokens (<|SILENT|>, <|NUDGE|>, <|WAKE:agent|>) or JSON."""
    text = raw.strip()
    if not text or SILENT_TOKEN in text:
        return ProactiveDecision(
            should_act=False,
            action_type="none",
            reason="model_emitted_silent",
            confidence=1.0,
        )

    wake_match = re.match(r"^<\|WAKE:([a-zA-Z0-9_-]+)\|>\s*(.*)$", text, re.DOTALL)
    if wake_match:
        agent = wake_match.group(1)
        goal = wake_match.group(2).strip() or "Follow up on idle session"
        return ProactiveDecision(
            should_act=True,
            action_type="wake_agent",
            target_agent=agent,
            suggested_goal=goal,
            reason="living_model_wake_token",
            confidence=0.9,
        )

    nudge_match = re.match(r"^<\|NUDGE\|>\s*(.+)$", text, re.DOTALL)
    if nudge_match:
        return ProactiveDecision(
            should_act=True,
            action_type="chat_nudge",
            message=nudge_match.group(1).strip(),
            reason="living_model_nudge_token",
            confidence=0.9,
        )

    # Fallback: parse JSON if the model returned structured JSON
    brace = re.search(r"\{.*\}", text, re.DOTALL)
    if brace:
        try:
            data: dict[str, Any] = json.loads(brace.group(0))
            should_act = bool(data.get("should_act", False))
            return ProactiveDecision(
                should_act=should_act,
                action_type=data.get("action_type", "chat_nudge" if should_act else "none"),
                message=data.get("message"),
                target_agent=data.get("target_agent"),
                suggested_goal=data.get("suggested_goal"),
                reason=str(data.get("reason", "json_decision")),
                confidence=float(data.get("confidence", 0.0) or 0.0),
            )
        except Exception:
            pass

    return ProactiveDecision(
        should_act=True,
        action_type="chat_nudge",
        message=text,
        reason="living_model_direct_text",
        confidence=0.7,
    )
