# proactive-agent

A lightweight, zero-dependency Python framework that makes **any AI agent, chatbot, or multi-agent system proactive**—using event loops, timers, anti-spam guardrails, and a **BYOK (Bring Your Own Key)** tiny LLM evaluator.

---

## Why `proactive-agent`?

Most AI agents are **passive**: they sit dead until a user sends a prompt or a dumb `cron` job fires.

`proactive-agent` sits in front of your existing agent/system as a **24/7 Perception & Heartbeat Layer** with two modes powered by one core engine:

1. **Mode A — Proactive Chat Front-Layer:**
   * A tiny/cheap model (e.g. `gpt-4o-mini`, Gemini Flash, Groq, or local Ollama) watches idle time and chat history.
   * When the user goes idle, it emits a natural follow-up question or thought.
   * When the user replies, **both the proactive nudge and the user's reply** are passed to your **Main LLM** so it understands the full context seamlessly.
2. **Mode B — 24/7 Autonomous Wake-Up Engine:**
   * Watches behavioral events & inactivity (`user_idle`, `no_login`, `no_click`, `pricing_viewed`).
   * Runs a **zero-cost deterministic policy gate** first (cooldowns, quiet hours, max-per-day, circuit breakers).
   * Only wakes up expensive downstream autonomous agents (via Python callbacks or HTTP webhooks) when signals actually justify action.

---

## Installation

```bash
pip install -e .
```

*(Zero required runtime dependencies—works out of the box with Python 3.10+ stdlib.)*

---

## Quickstart: Mode A (Proactive Chat Front-Layer)

```python
import asyncio
from proactive_agent import (
    CooldownPolicy,
    OpenAICompatibleLLM,
    ProactiveChatSession,
    ProactiveEngine,
)

# 1. Bring your own cheap/tiny model for the proactive engine
proactive_llm = OpenAICompatibleLLM(
    model="gpt-4o-mini",
    api_key="YOUR_API_KEY",  # or Ollama: base_url="http://localhost:11434/v1"
)

engine = ProactiveEngine(
    llm=proactive_llm,
    policy=CooldownPolicy(
        min_idle_seconds=30,
        cooldown_seconds=120,
        max_consecutive_unanswered=2,
    ),
)

# 2. Wrap your existing Main LLM / Agent
def my_main_agent(messages):
    # `messages` includes any [Proactive follow-up] nudges + user replies
    return f"Main agent received {len(messages)} messages."

async def main():
    session = ProactiveChatSession(
        engine=engine,
        main_agent=my_main_agent,
        session_id="user-123",
        on_proactive=lambda msg, decision: print(f"[Proactive] {msg}"),
    )
    print(await session.send_user_message("I'm stuck setting up OAuth."))
    # After idle time passes, calling check_proactive() can emit a nudge.
    await session.check_proactive()

asyncio.run(main())
```

---

## Quickstart: Mode B (24/7 Autonomous Wake-Up Monitor)

```python
import asyncio
from proactive_agent import (
    AgentTarget,
    AutonomousMonitor,
    CooldownPolicy,
    ProactiveEngine,
    RuleBasedLLM,
)

engine = ProactiveEngine(
    llm=RuleBasedLLM(default_agent="retention_agent"),
    policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=60),
)

monitor = AutonomousMonitor(engine=engine)
monitor.register_agent(
    AgentTarget(
        name="retention_agent",
        description="Sends personalized follow-up emails or offers to idle users.",
        handler=lambda payload: print(
            f"Waking {payload.target_agent} for {payload.session_id}: {payload.suggested_goal}"
        ),
    )
)

async def main():
    monitor.track_event("cust-42", "viewed_pricing", {"plan": "pro"})
    await monitor.run_once()

asyncio.run(main())
```

---

## Built-in Anti-Spam & Circuit Breakers

Every evaluation passes through `CooldownPolicy` **before** calling any LLM:
* `min_idle_seconds` — don't interrupt active users
* `cooldown_seconds` — minimum gap between proactive actions
* `max_consecutive_unanswered` — stop nagging if the user ignores N nudges
* `max_per_day` — hard daily cap per session
* `quiet_hours_utc` — stay silent during configured hours

---

## Running Tests

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT
