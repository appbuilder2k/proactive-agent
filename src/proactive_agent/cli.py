"""Command-line interface for proactive-agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from .autonomous import AgentTarget, AutonomousMonitor
from .chat import ProactiveChatSession
from .engine import ProactiveEngine
from .llm import OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .policies import CooldownPolicy
from .server import ProactiveSidecarServer
from .storage import SQLiteStore


def _build_llm_from_env(default_agent: str | None = None) -> ProactiveLLM:
    api_key = os.environ.get("PROACTIVE_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if api_key:
        model = os.environ.get("PROACTIVE_MODEL", "gpt-4o-mini")
        base_url = os.environ.get("PROACTIVE_BASE_URL", "https://api.openai.com/v1")
        return OpenAICompatibleLLM(model=model, api_key=api_key, base_url=base_url)
    return RuleBasedLLM(default_agent=default_agent)


async def _run_chat_demo() -> None:
    engine = ProactiveEngine(
        llm=_build_llm_from_env(),
        policy=CooldownPolicy(min_idle_seconds=0.0, cooldown_seconds=0.0),
    )
    session = ProactiveChatSession(
        engine=engine,
        main_agent=lambda msgs: f"[Main LLM saw {len(msgs)} turns] Reply: {msgs[-1]['content']}",
        session_id="cli-demo",
        on_proactive=lambda msg, _d: print(f"[Proactive] {msg}"),
    )
    print(await session.send_user_message("Hello, I need help integrating webhooks."))
    await session.check_proactive()
    print(await session.send_user_message("Yes, show me the payload format."))


async def _run_autonomous_demo() -> None:
    engine = ProactiveEngine(
        llm=_build_llm_from_env(default_agent="retention_agent"),
        policy=CooldownPolicy(min_idle_seconds=0.0, cooldown_seconds=0.0),
    )
    monitor = AutonomousMonitor(engine=engine)
    monitor.register_agent(
        AgentTarget(
            name="retention_agent",
            description="Follows up with idle leads.",
            handler=lambda p: print(json.dumps(p.to_dict(), indent=2)),
        )
    )
    monitor.track_event("lead-1", "viewed_pricing", {"plan": "pro"})
    await monitor.run_once()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="proactive-agent",
        description="CLI for running proactive-agent demos and the HTTP sidecar server.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_parser = sub.add_parser("demo", help="Run a built-in demo.")
    demo_parser.add_argument("mode", choices=["chat", "autonomous"])

    serve_parser = sub.add_parser("serve", help="Start the HTTP sidecar server.")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--db", default="proactive_agent.db")
    serve_parser.add_argument("--min-idle", type=float, default=30.0)
    serve_parser.add_argument("--cooldown", type=float, default=120.0)

    args = parser.parse_args(argv)

    if args.command == "demo":
        if args.mode == "chat":
            asyncio.run(_run_chat_demo())
        else:
            asyncio.run(_run_autonomous_demo())
        return 0

    if args.command == "serve":
        engine = ProactiveEngine(
            llm=_build_llm_from_env(),
            policy=CooldownPolicy(
                min_idle_seconds=args.min_idle,
                cooldown_seconds=args.cooldown,
            ),
            store=SQLiteStore(args.db),
        )
        server = ProactiveSidecarServer(engine=engine, host=args.host, port=args.port)
        host, port = server.start(blocking=False)
        print(f"proactive-agent sidecar listening on http://{host}:{port}")
        try:
            server._httpd.serve_forever()  # type: ignore[union-attr]
        except KeyboardInterrupt:
            server.stop()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
