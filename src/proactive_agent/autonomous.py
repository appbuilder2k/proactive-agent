"""Mode B: 24/7 Autonomous Monitor & Wake-Up Dispatcher for downstream agents."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
import inspect
import json
import time
from typing import Any
import urllib.error
import urllib.request

from .engine import ProactiveEngine
from .models import Event, ProactiveDecision, utc_now


@dataclass(slots=True)
class WakeUpPayload:
    """Structured wake-up context sent to a downstream autonomous agent."""

    target_agent: str
    session_id: str
    reason: str
    suggested_goal: str
    idle_seconds: float
    recent_events: list[dict[str, Any]]
    timestamp: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_agent": self.target_agent,
            "session_id": self.session_id,
            "reason": self.reason,
            "suggested_goal": self.suggested_goal,
            "idle_seconds": self.idle_seconds,
            "recent_events": self.recent_events,
            "timestamp": self.timestamp.isoformat(),
        }


@dataclass(slots=True)
class DispatchResult:
    """Outcome of dispatching a wake-up payload to a downstream agent."""

    success: bool
    target_agent: str
    attempts: int = 0
    error: str | None = None


AgentHandler = Callable[[WakeUpPayload], Any | Awaitable[Any]]


@dataclass(slots=True)
class AgentTarget:
    """Describes a downstream autonomous agent that can be woken up."""

    name: str
    description: str
    handler: AgentHandler | None = None
    webhook_url: str | None = None
    webhook_headers: dict[str, str] = field(default_factory=dict)


class WakeUpDispatcher:
    """Dispatches wake-up payloads to Python handlers or HTTP webhooks with retries."""

    def __init__(
        self,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
    ) -> None:
        self._targets: dict[str, AgentTarget] = {}
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds

    def register(self, target: AgentTarget) -> None:
        self._targets[target.name] = target

    def available_descriptions(self) -> dict[str, str]:
        return {name: t.description for name, t in self._targets.items()}

    def _post_webhook_sync(self, target: AgentTarget, payload: WakeUpPayload) -> None:
        if not target.webhook_url:
            return
        body_bytes = json.dumps(payload.to_dict()).encode("utf-8")
        headers = {"Content-Type": "application/json", **target.webhook_headers}

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                target.webhook_url,
                data=body_bytes,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_seconds):
                    return
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2**attempt))
                    continue
                raise RuntimeError(f"Webhook dispatch failed: {exc}") from exc
        if last_exc:
            raise last_exc

    async def dispatch_with_result(self, payload: WakeUpPayload) -> DispatchResult:
        """Invoke the target agent's handler or webhook with error isolation."""
        target = self._targets.get(payload.target_agent)
        if target is None:
            return DispatchResult(
                success=False,
                target_agent=payload.target_agent,
                attempts=0,
                error=f"Unknown target_agent '{payload.target_agent}'",
            )

        attempts = 0
        try:
            if target.handler is not None:
                attempts += 1
                res = target.handler(payload)
                if inspect.isawaitable(res):
                    await res

            if target.webhook_url:
                attempts += 1
                await asyncio.to_thread(self._post_webhook_sync, target, payload)

            return DispatchResult(
                success=attempts > 0,
                target_agent=payload.target_agent,
                attempts=attempts,
                error=None if attempts > 0 else "No handler or webhook configured",
            )
        except Exception as exc:
            return DispatchResult(
                success=False,
                target_agent=payload.target_agent,
                attempts=max(1, attempts),
                error=str(exc),
            )

    async def dispatch(self, payload: WakeUpPayload) -> bool:
        """Invoke the target agent's handler or webhook. Returns True if dispatched."""
        result = await self.dispatch_with_result(payload)
        return result.success


class AutonomousMonitor:
    """24/7 background monitor that watches events/idle state and wakes agents."""

    def __init__(
        self,
        engine: ProactiveEngine,
        dispatcher: WakeUpDispatcher | None = None,
    ) -> None:
        self.engine = engine
        self.dispatcher = dispatcher or WakeUpDispatcher()

    def register_agent(self, target: AgentTarget) -> None:
        self.dispatcher.register(target)

    def track_event(
        self,
        session_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        source: str = "system",
        reset_idle: bool = True,
    ) -> Event:
        return self.engine.record_event(
            session_id=session_id,
            kind=kind,
            payload=payload,
            source=source,
            reset_idle=reset_idle,
        )

    async def evaluate_and_dispatch(
        self,
        session_id: str,
        extra_context: dict[str, Any] | None = None,
    ) -> tuple[ProactiveDecision, bool]:
        """Evaluate one session and dispatch wake-up if needed."""
        decision = await self.engine.evaluate_session(
            session_id=session_id,
            mode="autonomous",
            available_agents=self.dispatcher.available_descriptions(),
            extra_context=extra_context,
        )
        if not decision.should_act or not decision.target_agent:
            return decision, False

        state = self.engine.get_state(session_id)
        events = [e.to_dict() for e in self.engine.get_events(session_id)[-10:]]
        payload = WakeUpPayload(
            target_agent=decision.target_agent,
            session_id=session_id,
            reason=decision.reason,
            suggested_goal=decision.suggested_goal or decision.reason,
            idle_seconds=state.idle_seconds(self.engine._now_fn()),
            recent_events=events,
        )
        ok = await self.dispatcher.dispatch(payload)
        return decision, ok

    async def run_once(self) -> dict[str, tuple[ProactiveDecision, bool]]:
        """Evaluate and dispatch across all tracked sessions once."""
        results: dict[str, tuple[ProactiveDecision, bool]] = {}
        for session_id in self.engine.list_sessions():
            results[session_id] = await self.evaluate_and_dispatch(session_id)
        return results
