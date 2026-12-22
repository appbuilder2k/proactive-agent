"""Live BYOK example using OpenAI (OPENAI_API_KEY) or local Ollama."""

import asyncio
import os

from proactive_agent import (
    CooldownPolicy,
    OpenAICompatibleLLM,
    ProactiveChatSession,
    ProactiveEngine,
    SQLiteStore,
)


async def main() -> None:
    api_key = os.environ.get("OPENAI_API_KEY")
    if api_key:
        proactive_llm = OpenAICompatibleLLM.openai(api_key=api_key, model="gpt-4o-mini")
    else:
        # Falls back to local Ollama (run: `ollama pull qwen2.5:1.5b`)
        proactive_llm = OpenAICompatibleLLM.ollama(model="qwen2.5:1.5b")

    engine = ProactiveEngine(
        llm=proactive_llm,
        policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=30),
        store=SQLiteStore("live_demo.db"),
    )

    def main_agent(messages: list[dict[str, str]]) -> str:
        return f"[Main LLM received {len(messages)} messages] Last: {messages[-1]['content']}"

    session = ProactiveChatSession(
        engine=engine,
        main_agent=main_agent,
        session_id="live-user",
        on_proactive=lambda msg, _d: print(f"\n[Proactive] {msg}"),
    )

    print(await session.send_user_message("I want to deploy a Python worker on Fly.io."))
    await session.check_proactive()


if __name__ == "__main__":
    asyncio.run(main())
