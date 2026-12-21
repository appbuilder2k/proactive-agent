"""Runnable Mode A example: Proactive Chat Front-Layer with simulated idle time."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

from proactive_agent import (
    CallableLLM,
    CooldownPolicy,
    ProactiveChatSession,
    ProactiveEngine,
)


async def main() -> None:
    fake_now = datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)

    # Simulated cheap BYOK proactive model
    proactive_llm = CallableLLM(
        lambda sys_p, usr_p: json.dumps(
            {
                "should_act": True,
                "action_type": "chat_nudge",
                "message": "Still working on that OAuth callback? Want me to check common redirect URI mismatches?",
                "reason": "User idle for 45s after mentioning OAuth error",
                "confidence": 0.88,
            }
        )
    )

    engine = ProactiveEngine(
        llm=proactive_llm,
        policy=CooldownPolicy(min_idle_seconds=30, cooldown_seconds=60),
        now_fn=lambda: fake_now,
    )

    # Simulated Main LLM that sees full context (including proactive nudges)
    def main_agent(messages: list[dict[str, str]]) -> str:
        last = messages[-1]["content"]
        return f"[Main LLM saw {len(messages)} turns] Addressing your reply: {last}"

    session = ProactiveChatSession(
        engine=engine,
        main_agent=main_agent,
        session_id="demo-user",
        on_proactive=lambda msg, _d: print(f"\n[Proactive Nudge] {msg}"),
    )

    print("[User] I'm getting an OAuth error.")
    print("[Assistant]", await session.send_user_message("I'm getting an OAuth error."))

    # Advance clock by 45 seconds of user inactivity
    fake_now += timedelta(seconds=45)
    await session.check_proactive()

    # User replies to the proactive nudge -> routed to Main LLM with full context
    print("\n[User] Yes! It says redirect_uri_mismatch.")
    print("[Assistant]", await session.send_user_message("Yes! It says redirect_uri_mismatch."))


if __name__ == "__main__":
    asyncio.run(main())
