"""Core 24/7 Proactive Engine: event logs, timers, policies, rules, and BYOK evaluation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
import inspect
import json
import re
from typing import Any, Literal

from .llm import ProactiveLLM
from .models import Event, Message, ProactiveDecision, TimerState, utc_now
from .policies import CooldownPolicy
from .rules import TriggerRule
from .storage import InMemoryStore, StateStore

DecisionHandler = Callable[[str, ProactiveDecision], Any | Awaitable[Any]]

_CHAT_SYSTEM_PROMPT = """You are a tiny, ultra-concise Proactive Engine sitting in front of a main AI agent.
Your ONLY job is to decide whether to send a helpful, human-like proactive nudge/question/thought based on idle time, timer logs, and recent conversation/events.
Do NOT answer complex questions yourself—only spark engagement or follow up naturally.
If there is nothing genuinely helpful to say, set should_act to false.
Respond ONLY with valid JSON:
{
  "should_act": true or false,
  "action_type": "chat_nudge" or "none",
  "message": "short, natural follow-up question or thought (if should_act is true)",
  "reason": "brief explanation",
  "confidence": 0.0 to 1.0
}"""

_AUTONOMOUS_SYSTEM_PROMPT = """You are a 24/7 Proactive Monitor watching user/system events, inactivity timers, and logs.
Your job is to decide whether to wake up one of the available downstream autonomous agents to take action (e.g., send follow-up email, create offer, alert ops).
Only wake an agent when the signals justify action.
Respond ONLY with valid JSON:
{
  "should_act": true or false,
  "action_type": "wake_agent" or "none",
  "target_agent": "exact agent name from AVAILABLE AGENTS or null",
  "suggested_goal": "concise instruction/goal for the downstream agent",
  "reason": "brief explanation based on events/timers",
  "confidence": 0.0 to 1.0
}"""


def _extract_json(raw: str) -> dict[str, Any]:
    """Parse JSON from LLM output, tolerating markdown code fences."""
    cleaned = raw.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        brace_match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace_match:
            cleaned = brace_match.group(0)
    return json.loads(cleaned)


class ProactiveEngine:
    """Central proactive engine managing sessions, events, timers, and evaluation."""

    def __init__(
        self,
        llm: ProactiveLLM,
        policy: CooldownPolicy | None = None,
        store: StateStore | None = None,
        rules: list[TriggerRule] | None = None,
        max_events_per_session: int = 50,
        max_messages_per_session: int = 30,
        now_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self.llm = llm
        self.policy = policy or CooldownPolicy()
        self.store: StateStore = store or InMemoryStore()
        self.rules: list[TriggerRule] = list(rules or [])
        self.max_events_per_session = max_events_per_session
        self.max_messages_per_session = max_messages_per_session
        self._now_fn = now_fn

        self._handlers: list[DecisionHandler] = []
        self._dedup_cache: dict[tuple[str, str], datetime] = {}
        self._task: asyncio.Task[None] | None = None
        self._running = False

    def add_rule(self, rule: TriggerRule) -> None:
        """Register a deterministic trigger rule evaluated before the LLM."""
        self.rules.append(rule)

    def ensure_session(self, session_id: str) -> TimerState:
        """Load or create session state in the configured store."""
        state, _, _ = self.store.load_session(session_id)
        if state is None:
            now = self._now_fn()
            state = TimerState(
                session_id=session_id,
                last_activity_at=now,
                today_date=now.strftime("%Y-%m-%d"),
            )
            self.store.save_state(state)
        return state

    def get_state(self, session_id: str) -> TimerState:
        return self.ensure_session(session_id)

    def get_events(self, session_id: str) -> list[Event]:
        self.ensure_session(session_id)
        _, events, _ = self.store.load_session(session_id)
        return events

    def get_messages(self, session_id: str) -> list[Message]:
        self.ensure_session(session_id)
        _, _, messages = self.store.load_session(session_id)
        return messages

    def list_sessions(self) -> list[str]:
        return self.store.list_sessions()

    def on_decision(self, handler: DecisionHandler) -> None:
        """Register a callback invoked whenever ``tick()`` produces ``should_act=True``."""
        self._handlers.append(handler)

    def record_event(
        self,
        session_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        source: str = "system",
        reset_idle: bool = True,
    ) -> Event:
        """Record an event signal for a session."""
        state = self.ensure_session(session_id)
        now = self._now_fn()
        event = Event(
            kind=kind,
            session_id=session_id,
            source=source,
            payload=payload or {},
            timestamp=now,
        )
        self.store.append_event(event, self.max_events_per_session)
        if reset_idle:
            state.last_activity_at = now
            self.store.save_state(state)
        return event

    def record_message(
        self,
        session_id: str,
        role: Literal["user", "assistant", "proactive", "system"],
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        """Record a chat message and update activity/anti-spam counters."""
        state = self.ensure_session(session_id)
        now = self._now_fn()
        msg = Message(
            role=role,
            content=content,
            timestamp=now,
            metadata=metadata or {},
        )
        self.store.append_message(session_id, msg, self.max_messages_per_session)

        if role == "user":
            state.last_activity_at = now
            state.consecutive_proactive_count = 0
        elif role == "assistant":
            state.last_activity_at = now
        elif role == "proactive":
            state.last_proactive_at = now
            state.consecutive_proactive_count += 1
            state.roll_day_if_needed(now)
            state.total_proactive_today += 1

        self.store.save_state(state)
        self.store.append_event(
            Event(
                kind=f"message_{role}",
                session_id=session_id,
                source=role,
                payload={"preview": content[:120]},
                timestamp=now,
            ),
            self.max_events_per_session,
        )
        return msg

    def _build_prompt(
        self,
        session_id: str,
        mode: Literal["chat", "autonomous"],
        available_agents: dict[str, str] | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> str:
        now = self._now_fn()
        state, events, messages = self.store.load_session(session_id)
        if state is None:
            state = self.ensure_session(session_id)
        events = events[-15:]
        messages = messages[-10:]

        lines = [
            f"MODE: {mode}",
            f"SESSION_ID: {session_id}",
            f"CURRENT_UTC: {now.isoformat()}",
            f"IDLE_SECONDS: {state.idle_seconds(now):.1f}",
            f"CONSECUTIVE_PROACTIVE_UNANSWERED: {state.consecutive_proactive_count}",
            f"TOTAL_PROACTIVE_TODAY: {state.total_proactive_today}",
        ]
        if available_agents:
            lines.append("AVAILABLE AGENTS:")
            for name, desc in available_agents.items():
                lines.append(f"  - {name}: {desc}")

        if messages:
            lines.append("RECENT MESSAGES:")
            for m in messages:
                lines.append(f"  [{m.role}] {m.content}")

        if events:
            lines.append("RECENT EVENT / TIMER LOGS:")
            for e in events:
                payload_str = json.dumps(e.payload) if e.payload else "{}"
                lines.append(
                    f"  - {e.timestamp.isoformat()} | {e.kind} (source={e.source}) {payload_str}"
                )

        if extra_context:
            lines.append(f"EXTRA_CONTEXT: {json.dumps(extra_context)}")

        return "\n".join(lines)

    def _is_dedup_blocked(
        self, session_id: str, decision: ProactiveDecision, now: datetime
    ) -> bool:
        if self.policy.dedup_window_seconds <= 0 or not decision.should_act:
            return False
        signature = (
            f"{decision.action_type}:{decision.target_agent or ''}:"
            f"{decision.suggested_goal or decision.message or ''}"
        )
        key = (session_id, signature)
        last_seen = self._dedup_cache.get(key)
        if last_seen is not None:
            elapsed = (now - last_seen).total_seconds()
            if elapsed < self.policy.dedup_window_seconds:
                return True
        self._dedup_cache[key] = now
        return False

    async def evaluate_session(
        self,
        session_id: str,
        mode: Literal["chat", "autonomous"] = "chat",
        available_agents: dict[str, str] | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> ProactiveDecision:
        """Evaluate whether to act for ``session_id`` right now."""
        now = self._now_fn()
        state = self.ensure_session(session_id)
        allowed, gate_reason = self.policy.check(state, now)
        if not allowed:
            state.last_decision_reason = gate_reason
            self.store.save_state(state)
            return ProactiveDecision(
                should_act=False,
                action_type="none",
                reason=gate_reason,
                blocked_by_policy=True,
            )

        # 1. Check deterministic trigger rules first (zero LLM cost)
        _, events, _ = self.store.load_session(session_id)
        for rule in self.rules:
            rule_decision = rule.evaluate(state, events, now)
            if rule_decision is not None and rule_decision.should_act:
                if self._is_dedup_blocked(session_id, rule_decision, now):
                    return ProactiveDecision(
                        should_act=False,
                        action_type="none",
                        reason="dedup_window_active",
                        blocked_by_policy=True,
                    )
                state.last_decision_reason = rule_decision.reason
                if mode == "autonomous":
                    state.last_proactive_at = now
                    state.consecutive_proactive_count += 1
                    state.roll_day_if_needed(now)
                    state.total_proactive_today += 1
                self.store.save_state(state)
                return rule_decision

        # 2. Fall back to BYOK Proactive LLM evaluation
        system_prompt = (
            _AUTONOMOUS_SYSTEM_PROMPT if mode == "autonomous" else _CHAT_SYSTEM_PROMPT
        )
        user_prompt = self._build_prompt(
            session_id=session_id,
            mode=mode,
            available_agents=available_agents,
            extra_context=extra_context,
        )

        try:
            raw = await self.llm.complete(system_prompt, user_prompt)
            data = _extract_json(raw)
        except Exception as exc:
            return ProactiveDecision(
                should_act=False,
                action_type="none",
                reason=f"llm_error: {exc}",
            )

        should_act = bool(data.get("should_act", False))
        action_type = data.get("action_type", "none")
        if not should_act:
            action_type = "none"
        elif action_type not in ("chat_nudge", "wake_agent"):
            action_type = "wake_agent" if mode == "autonomous" else "chat_nudge"

        decision = ProactiveDecision(
            should_act=should_act,
            action_type=action_type,
            message=data.get("message"),
            target_agent=data.get("target_agent"),
            suggested_goal=data.get("suggested_goal"),
            reason=str(data.get("reason", "")),
            confidence=float(data.get("confidence", 0.0) or 0.0),
        )

        if self._is_dedup_blocked(session_id, decision, now):
            return ProactiveDecision(
                should_act=False,
                action_type="none",
                reason="dedup_window_active",
                blocked_by_policy=True,
            )

        state.last_decision_reason = decision.reason
        if decision.should_act and mode == "autonomous":
            # In chat mode, record_message("proactive", ...) updates these counters.
            state.last_proactive_at = now
            state.consecutive_proactive_count += 1
            state.roll_day_if_needed(now)
            state.total_proactive_today += 1
        self.store.save_state(state)

        return decision

    async def tick(
        self,
        mode: Literal["chat", "autonomous"] = "chat",
        available_agents: dict[str, str] | None = None,
    ) -> dict[str, ProactiveDecision]:
        """Evaluate all tracked sessions once and notify registered handlers."""
        results: dict[str, ProactiveDecision] = {}
        for session_id in self.store.list_sessions():
            try:
                decision = await self.evaluate_session(
                    session_id=session_id,
                    mode=mode,
                    available_agents=available_agents,
                )
                results[session_id] = decision
                if decision.should_act:
                    for handler in self._handlers:
                        res = handler(session_id, decision)
                        if inspect.isawaitable(res):
                            await res
            except Exception as exc:
                results[session_id] = ProactiveDecision(
                    should_act=False,
                    action_type="none",
                    reason=f"tick_error: {exc}",
                )
        return results

    def start(
        self,
        interval_seconds: float = 5.0,
        mode: Literal["chat", "autonomous"] = "chat",
        available_agents: dict[str, str] | None = None,
    ) -> asyncio.Task[None]:
        """Start the background proactive loop in the current asyncio event loop."""
        if self._task is not None and not self._task.done():
            return self._task

        self._running = True

        async def _loop() -> None:
            while self._running:
                await self.tick(mode=mode, available_agents=available_agents)
                await asyncio.sleep(interval_seconds)

        self._task = asyncio.create_task(_loop())
        return self._task

    async def stop(self) -> None:
        """Stop the background proactive loop cleanly."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
