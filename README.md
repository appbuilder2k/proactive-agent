# proactive-agent

A lightweight, zero-dependency Python framework that makes **any AI agent, chatbot, or multi-agent system proactive**—using event loops, durable timers, anti-spam guardrails, and a **BYOK (Bring Your Own Key)** tiny LLM evaluator.

---

## Why `proactive-agent`?

Most AI agents are **passive**: they sit dead until a user sends a prompt or a dumb `cron` job fires.

`proactive-agent` sits in front of your existing agent/system as a **24/7 Perception & Heartbeat Layer** with two modes powered by one core engine:

1. **Mode A — Proactive Chat Front-Layer:**
   * A tiny/cheap model (`gpt-4o-mini`, Gemini Flash, Groq, or local Ollama) watches idle time and chat history.
   * When the user goes idle, it emits a natural follow-up question or thought.
   * When the user replies, **both the proactive nudge and the user's reply** are passed to your **Main LLM** so it understands the full context seamlessly.
2. **Mode B — 24/7 Autonomous Wake-Up Engine:**
   * Watches behavioral events & inactivity (`user_idle`, `no_login`, `no_click`, `viewed_pricing`).
   * Evaluates **zero-cost deterministic policies & rules** first (`CooldownPolicy`, `EventAbsenceRule`, `EventCountRule`).
   * Only wakes up expensive downstream autonomous agents (via Python callbacks or HTTP webhooks with retries) when signals actually justify action.
3. **HTTP Sidecar (`proactive-agent serve`):**
   * Run the engine as a standalone local/container HTTP sidecar so **TypeScript/Next.js, Go, or any backend** can use it without rewriting in Python.

---

## Installation

```bash
pip install proactive-layer
```

For local development:

```bash
pip install -e ".[dev]"
```

*(Zero required runtime dependencies—runs on Python 3.10+ stdlib.)*

---

## Quickstart: BYOK Presets

```python
from proactive_agent import OpenAICompatibleLLM

# Pick any cheap/fast model or local Ollama:
llm = OpenAICompatibleLLM.openai(api_key="sk-...", model="gpt-4o-mini")
llm = OpenAICompatibleLLM.groq(api_key="gsk_...", model="llama-3.1-8b-instant")
llm = OpenAICompatibleLLM.openrouter(api_key="sk-or-...", model="google/gemini-2.0-flash-lite-001")
llm = OpenAICompatibleLLM.ollama(model="qwen2.5:1.5b")
```

---

## Mode A: Proactive Chat Front-Layer

```python
import asyncio
from proactive_agent import (
    CooldownPolicy,
    OpenAICompatibleLLM,
    ProactiveChatSession,
    ProactiveEngine,
    SQLiteStore,
)

engine = ProactiveEngine(
    llm=OpenAICompatibleLLM.openai(api_key="YOUR_API_KEY"),
    policy=CooldownPolicy(
        min_idle_seconds=30,
        cooldown_seconds=120,
        max_consecutive_unanswered=2,
    ),
    store=SQLiteStore("proactive.db"),  # Survives restarts
)

def my_main_agent(messages):
    # `messages` includes [Proactive follow-up] nudges + user replies
    return f"Main agent received {len(messages)} turns."

async def main():
    session = ProactiveChatSession(
        engine=engine,
        main_agent=my_main_agent,
        session_id="user-123",
        on_proactive=lambda msg, _d: print(f"[Proactive] {msg}"),
    )
    print(await session.send_user_message("I'm stuck setting up OAuth."))
    await session.check_proactive()

asyncio.run(main())
```

---

## Mode B: 24/7 Autonomous Wake-Up Monitor

```python
import asyncio
from proactive_agent import (
    AgentTarget,
    AutonomousMonitor,
    CooldownPolicy,
    EventAbsenceRule,
    ProactiveEngine,
    RuleBasedLLM,
)

rule = EventAbsenceRule(
    name="abandoned_pricing",
    after_event="viewed_pricing",
    missing_event="checkout_completed",
    wait_seconds=3600,
    target_agent="retention_agent",
    suggested_goal="Send personalized follow-up email or 20% annual offer.",
)

engine = ProactiveEngine(
    llm=RuleBasedLLM(default_agent="retention_agent"),
    policy=CooldownPolicy(min_idle_seconds=0, cooldown_seconds=3600, dedup_window_seconds=7200),
    rules=[rule],
)

monitor = AutonomousMonitor(engine=engine)
monitor.register_agent(
    AgentTarget(
        name="retention_agent",
        description="Sends personalized follow-up emails or offers to idle users.",
        webhook_url="https://example.com/agents/retention/wake",
    )
)

async def main():
    monitor.track_event("cust-42", "viewed_pricing", {"plan": "pro"})
    await monitor.run_once()

asyncio.run(main())
```

---

## CLI & HTTP Sidecar

Run built-in demos without an API key (or set `OPENAI_API_KEY` / `PROACTIVE_API_KEY`):

```bash
proactive-agent demo chat
proactive-agent demo autonomous
```

Start the HTTP sidecar server:

```bash
proactive-agent serve --host 127.0.0.1 --port 8765 --db proactive.db
```

Endpoints:
* `GET /health`
* `POST /events`
* `POST /sessions/{id}/messages`
* `POST /sessions/{id}/evaluate`
* `GET /sessions/{id}/state`

---

## Built-in Anti-Spam & Circuit Breakers

Every evaluation passes through `CooldownPolicy` **before** calling any LLM:
* `min_idle_seconds` — don't interrupt active users
* `cooldown_seconds` — minimum gap between proactive actions
* `max_consecutive_unanswered` — stop nagging if the user ignores N nudges
* `max_per_day` — hard daily cap per session
* `quiet_hours_utc` — stay silent during configured hours
* `dedup_window_seconds` — prevent duplicate wake-ups for the same reason/target

---

## Running Tests & Building

```bash
pip install -e ".[dev]"
pytest -v
python -m build
twine check dist/*
```

## License

MIT
