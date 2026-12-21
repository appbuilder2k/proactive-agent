from datetime import datetime, timedelta, timezone
import json

import pytest

from proactive_agent import (
    CallableLLM,
    CooldownPolicy,
    ProactiveChatSession,
    ProactiveEngine,
)


@pytest.mark.asyncio
async def test_chat_session_routes_proactive_context_to_main_llm():
    clock = [datetime(2026, 12, 22, 10, 0, 0, tzinfo=timezone.utc)]
    llm_calls = 0

    def fake_proactive_llm(_sys: str, _usr: str) -> str:
        nonlocal llm_calls
        llm_calls += 1
        return json.dumps(
            {
                "should_act": True,
                "action_type": "chat_nudge",
                "message": "Need help finishing your setup?",
                "reason": "Idle after initial question",
                "confidence": 0.9,
            }
        )

    captured_history: list[list[dict[str, str]]] = []

    def main_agent(messages: list[dict[str, str]]) -> str:
        captured_history.append(messages)
        return "Sure, let's finish setup."

    engine = ProactiveEngine(
        llm=CallableLLM(fake_proactive_llm),
        policy=CooldownPolicy(
            min_idle_seconds=30,
            cooldown_seconds=60,
            max_consecutive_unanswered=2,
        ),
        now_fn=lambda: clock[0],
    )
    emitted: list[str] = []
    session = ProactiveChatSession(
        engine=engine,
        main_agent=main_agent,
        session_id="u1",
        on_proactive=lambda msg, _d: emitted.append(msg),
    )

    await session.send_user_message("Hello")
    # Too early: policy blocks without calling LLM
    d1 = await session.check_proactive()
    assert not d1.should_act
    assert d1.blocked_by_policy
    assert llm_calls == 0

    # Advance past min_idle_seconds
    clock[0] += timedelta(seconds=40)
    d2 = await session.check_proactive()
    assert d2.should_act
    assert llm_calls == 1
    assert emitted == ["Need help finishing your setup?"]

    # User responds: main_agent must see the proactive nudge + user reply
    await session.send_user_message("Yes please")
    last_history = captured_history[-1]
    assert any(
        m["role"] == "assistant" and "[Proactive follow-up]" in m["content"]
        for m in last_history
    )
    assert last_history[-1] == {"role": "user", "content": "Yes please"}
    # Consecutive counter resets after user replies
    assert engine.get_state("u1").consecutive_proactive_count == 0
