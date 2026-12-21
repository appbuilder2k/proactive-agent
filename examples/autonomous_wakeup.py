"""Runnable Mode B example: 24/7 Autonomous Agent Wake-Up Monitor."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

from proactive_agent import (
    AgentTarget,
    AutonomousMonitor,
    CallableLLM,
    CooldownPolicy,
    ProactiveEngine,
    WakeUpPayload,
)


async def main() -> None:
    fake_now = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)

    proactive_llm = CallableLLM(
        lambda _s, _u: json.dumps(
            {
                "should_act": True,
                "action_type": "wake_agent",
                "target_agent": "retention_agent",
                "suggested_goal": "Send a personalized 20% annual-plan offer email.",
                "reason": "User viewed pricing 3 times and went idle for 2 hours without checkout.",
                "confidence": 0.91,
            }
        )
    )

    engine = ProactiveEngine(
        llm=proactive_llm,
        policy=CooldownPolicy(min_idle_seconds=3600, cooldown_seconds=3600),
        now_fn=lambda: fake_now,
    )

    monitor = AutonomousMonitor(engine=engine)

    def handle_retention(payload: WakeUpPayload) -> None:
        print(f"\n[Downstream Agent Woken Up: {payload.target_agent}]")
        print(json.dumps(payload.to_dict(), indent=2))

    monitor.register_agent(
        AgentTarget(
            name="retention_agent",
            description="Handles churn rescue, follow-up emails, and custom offers.",
            handler=handle_retention,
        )
    )

    monitor.track_event("lead-99", "viewed_pricing", {"plan": "pro", "visits": 3})

    # Advance 2 hours with no checkout
    fake_now += timedelta(hours=2)
    await monitor.run_once()


if __name__ == "__main__":
    asyncio.run(main())
