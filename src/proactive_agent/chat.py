"""Mode A: Chat Front-Layer middleware for making any chatbot proactive."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import inspect
from typing import Any

from .engine import ProactiveEngine
from .models import Message, ProactiveDecision

MainAgentCallable = Callable[[list[dict[str, str]]], str | Awaitable[str]]
ProactiveCallback = Callable[[str, ProactiveDecision], Any | Awaitable[Any]]


class ProactiveChatSession:
    """Front-layer wrapper around any main LLM / chatbot.

    - The cheap proactive engine monitors idle time & history to emit nudges.
    - When the user replies, *both* the proactive nudge and the user's reply
      are sent to the user's ``main_agent`` so it understands full context.
    """

    def __init__(
        self,
        engine: ProactiveEngine,
        main_agent: MainAgentCallable,
        session_id: str = "default",
        on_proactive: ProactiveCallback | None = None,
    ) -> None:
        self.engine = engine
        self.main_agent = main_agent
        self.session_id = session_id
        self.on_proactive = on_proactive
        self.engine.ensure_session(session_id)

    def get_history_for_main_llm(self) -> list[dict[str, str]]:
        """Return OpenAI-formatted messages including proactive nudges."""
        return [
            m.to_openai_dict() for m in self.engine.get_messages(self.session_id)
        ]

    async def send_user_message(self, content: str) -> str:
        """Send a user message through to the main agent with full context."""
        self.engine.record_message(self.session_id, role="user", content=content)
        history = self.get_history_for_main_llm()
        reply = self.main_agent(history)
        if inspect.isawaitable(reply):
            reply = await reply
        reply_text = str(reply)
        self.engine.record_message(
            self.session_id, role="assistant", content=reply_text
        )
        return reply_text

    async def check_proactive(
        self,
        extra_context: dict[str, Any] | None = None,
    ) -> ProactiveDecision:
        """Check if the proactive engine wants to speak; record & emit if so."""
        decision = await self.engine.evaluate_session(
            session_id=self.session_id,
            mode="chat",
            extra_context=extra_context,
        )
        if decision.should_act and decision.message:
            self.engine.record_message(
                self.session_id,
                role="proactive",
                content=decision.message,
                metadata={"reason": decision.reason, "confidence": decision.confidence},
            )
            if self.on_proactive is not None:
                res = self.on_proactive(decision.message, decision)
                if inspect.isawaitable(res):
                    await res
        return decision
