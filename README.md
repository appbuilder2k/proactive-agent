# proactive-layer (`proactive-agent`)

[![PyPI version](https://img.shields.io/pypi/v/proactive-layer.svg)](https://pypi.org/project/proactive-layer/)
[![CI](https://github.com/appbuilder2k/proactive-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/appbuilder2k/proactive-agent/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

**Make any AI agent, chatbot, or multi-agent system proactive like a human—using event loops, durable timers, anti-spam guardrails, and a tiny BYOK LLM.**

> Most AI agents are **passive**: they sit dead until a user sends a prompt or a dumb `cron` job fires.  
> `proactive-layer` sits in front of your existing agent as a **24/7 Perception & Heartbeat Layer**—using a cheap/tiny model (or zero-cost rules) to watch idle time & events, and waking up your expensive Main LLM or downstream autonomous agents only when it actually matters.

---

## Architecture

```mermaid
flowchart LR
    S["Events / Chat / Idle Timers"] --> G["CooldownPolicy & TriggerRules\n(Zero-Cost Deterministic Gate)"]
    G -- "Blocked (Cooldown / Quiet Hours / Cap)" --> X["Stay Silent ($0)"]
    G -- "Allowed" --> L["Tiny BYOK LLM\n(gpt-4o-mini / Groq / Ollama)"]
    L -- "Mode A: Chat Nudge" --> C["Inject [Proactive follow-up]\ninto Main LLM Context"]
    L -- "Mode B: Wake Agent" --> W["WakeUpDispatcher\n(Python Callback / Webhook)"]
```

---

## Installation

```bash
pip install proactive-layer
```

> **Note:** The PyPI package name is `proactive-layer` and the Python import name is `proactive_agent`.  
> Zero required runtime dependencies—runs on Python 3.10+ stdlib.

---

## What It Looks Like (Mode A: Proactive Chat)

```text
[User] I'm getting an OAuth error.
[Assistant] [Main LLM saw 1 turns] Addressing your reply: I'm getting an OAuth error.

  ... 45 seconds of user inactivity ...

[Proactive Nudge] Still working on that OAuth callback? Want me to check common redirect URI mismatches?

[User] Yes! It says redirect_uri_mismatch.
[Assistant] [Main LLM saw 4 turns] Addressing your reply: Yes! It says redirect_uri_mismatch.
```

Your **tiny BYOK model** handles the idle check and generates the nudge; when the user replies, **both the nudge and the user's reply** flow directly to your **Main LLM** so it has seamless context.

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

Monitor behavioral signals (`viewed_pricing`, `no_login`, `api_error`) and wake downstream agents (LangGraph, CrewAI, webhooks) only when rules or your tiny LLM decide action is needed:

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

## CLI & LLM API Gateway Proxy

Run the **zero-code-change LLM API Gateway & Proactive Proxy** in front of OpenAI, Ollama, or any OpenAI-compatible agent:

```bash
proactive-agent proxy --upstream https://api.openai.com --port 8765 \
  --scope "Customer support for billing, orders, and troubleshooting" \
  --redact-pii --cache-ttl 300
```

Just point your app's `base_url` to `http://127.0.0.1:8765/v1` and open **`http://127.0.0.1:8765/dashboard`** for the full **Multi-Tab Control Plane Web App**:
* **Accounts & Multi-Profile Management:** Sign up / sign in, create separate gateway profiles per bot/environment, and generate `pl_live_...` plug-and-play keys.
* **Plug-and-Play Snippets:** Copy-paste OpenAI SDK config for any profile with zero code rewrite.
* **Test Mode Playground (`$0` Main LLM):** Test prompt injections, off-topic blocks, PII redaction, and proactive idle nudges in the browser before going live.
* **Inbound Guardrails & Circuit Breakers (`InboundGuard`):** Blocks prompt injections, off-topic token burn, and abusive users *before* hitting your Main LLM—preventing wasted tokens and context pollution.
* **PII & Secret Redaction (`--redact-pii`):** Automatically masks emails, phone numbers, credit cards, and API keys before forwarding to upstream LLMs.
* **Streaming Passthrough (`stream=True`) & TTL Cache (`--cache-ttl`):** Full SSE streaming support plus instant `$0` responses for repeated FAQ queries, with optional `--fallback-upstream` failover.
* **Passive Observer + Auto-Context Injection:** Logs every query/response/latency and automatically injects prior `[Proactive follow-up]` nudges into the next upstream request.
* **Real-Time SSE Stream:** Subscribe to `GET /proactive/stream?session_id=...` to receive proactive nudges in any frontend.

Or run the built-in demos / standalone sidecar:

Run built-in demos without an API key:

```bash
proactive-agent demo chat
proactive-agent demo autonomous
```

Start the HTTP sidecar so **TypeScript / Next.js / Go / any backend** can use `proactive-layer`:

```bash
proactive-agent serve --host 127.0.0.1 --port 8765 --db proactive.db
```

```js
// TypeScript / Node.js example (see examples/sidecar_client.mjs)
await fetch("http://127.0.0.1:8765/events", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ session_id: "user-42", kind: "viewed_pricing" }),
});

const decision = await fetch("http://127.0.0.1:8765/sessions/user-42/evaluate", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ mode: "autonomous" }),
}).then((r) => r.json());
```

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

## Roadmap

- [x] Core `ProactiveEngine` with `CooldownPolicy` & deterministic `TriggerRule`s
- [x] Mode A (`ProactiveChatSession`) & Mode B (`AutonomousMonitor` + webhook retries)
- [x] `SQLiteStore` durable persistence & HTTP Sidecar (`proactive-agent serve`)
- [ ] SSE / WebSocket push stream from the HTTP sidecar
- [ ] Redis `StateStore` backend for distributed multi-worker deployments
- [ ] Official TypeScript/Node SDK (`npm install proactive-layer`)
- [ ] First-class LangGraph & CrewAI wake-up adapters

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

MIT
