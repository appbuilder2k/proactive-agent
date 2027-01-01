"""Command-line interface for proactive-agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from .accounts import AccountStore
from .autonomous import AgentTarget, AutonomousMonitor
from .cache import ResponseCache
from .chat import ProactiveChatSession
from .engine import ProactiveEngine
from .guardrails import GuardPolicy, InboundGuard
from .llm import OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .metrics import GatewayMetrics
from .policies import CooldownPolicy
from .proxy import ProactiveGatewayProxy
from .server import ProactiveSidecarServer
from .storage import SQLiteStore


def _build_llm_from_env(
    default_agent: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> ProactiveLLM:
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    resolved_key = (
        api_key
        or os.environ.get("PROACTIVE_API_KEY")
        or openrouter_key
        or os.environ.get("OPENAI_API_KEY")
    )
    if resolved_key:
        resolved_base = base_url or os.environ.get(
            "PROACTIVE_BASE_URL",
            "https://openrouter.ai/api/v1" if openrouter_key else "https://api.openai.com/v1",
        )
        if "openrouter.ai" in resolved_base:
            resolved_model = model or os.environ.get(
                "PROACTIVE_MODEL", "nvidia/nemotron-3.5-lightning:free"
            )
            return OpenAICompatibleLLM.openrouter(
                api_key=resolved_key, model=resolved_model
            )
        resolved_model = model or os.environ.get("PROACTIVE_MODEL", "gpt-4o-mini")
        return OpenAICompatibleLLM(
            model=resolved_model, api_key=resolved_key, base_url=resolved_base
        )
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

    proxy_parser = sub.add_parser(
        "proxy", help="Start the LLM API Gateway & Proactive Proxy."
    )
    proxy_parser.add_argument(
        "--upstream",
        default="https://api.openai.com",
        help="Upstream LLM or agent base URL.",
    )
    proxy_parser.add_argument("--host", default="127.0.0.1")
    proxy_parser.add_argument("--port", type=int, default=8765)
    proxy_parser.add_argument("--db", default="proactive_gateway.db")
    proxy_parser.add_argument("--scope", default=None, help="Allowed topic scope.")
    proxy_parser.add_argument("--api-key", default=None, help="Explicit BYOK LLM API key (overrides env).")
    proxy_parser.add_argument("--base-url", default=None, help="Explicit LLM base URL (overrides env).")
    proxy_parser.add_argument("--model", default=None, help="Explicit tiny LLM model ID (overrides env).")
    proxy_parser.add_argument("--redact-pii", action="store_true", help="Mask PII/secrets before upstream.")
    proxy_parser.add_argument("--cache-ttl", type=float, default=0.0, help="Response cache TTL in seconds.")
    proxy_parser.add_argument("--fallback-upstream", default=None, help="Optional backup upstream URL.")
    proxy_parser.add_argument("--min-idle", type=float, default=30.0)
    proxy_parser.add_argument("--cooldown", type=float, default=120.0)
    proxy_parser.add_argument(
        "--tick-interval",
        type=float,
        default=10.0,
        help="Background proactive check interval in seconds.",
    )

    run_model_parser = sub.add_parser(
        "run-model",
        help="Launch self-contained Living Model runtime (loop + timers + Ollama/BYOK + Web App).",
    )
    run_model_parser.add_argument("--model", default="proactive-1.5b")
    run_model_parser.add_argument("--ollama-url", default="http://127.0.0.1:11434/v1")
    run_model_parser.add_argument("--upstream", default="https://api.openai.com")
    run_model_parser.add_argument("--host", default="127.0.0.1")
    run_model_parser.add_argument("--port", type=int, default=8765)
    run_model_parser.add_argument("--db", default="proactive_living.db")
    run_model_parser.add_argument("--scope", default=None)
    run_model_parser.add_argument("--tick-interval", type=float, default=5.0)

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

    if args.command == "proxy":
        llm = _build_llm_from_env(
            api_key=args.api_key,
            base_url=args.base_url,
            model=args.model,
        )
        engine = ProactiveEngine(
            llm=llm,
            policy=CooldownPolicy(
                min_idle_seconds=args.min_idle,
                cooldown_seconds=args.cooldown,
            ),
            store=SQLiteStore(args.db),
        )
        guard = InboundGuard(
            policy=GuardPolicy(
                allowed_scope=args.scope,
                redact_pii=args.redact_pii,
            ),
            llm=llm if args.scope else None,
        )
        proxy = ProactiveGatewayProxy(
            engine=engine,
            upstream_url=args.upstream,
            guard=guard,
            cache=ResponseCache(ttl_seconds=args.cache_ttl),
            metrics=GatewayMetrics(),
            account_store=AccountStore(args.db),
            fallback_upstream_url=args.fallback_upstream,
            host=args.host,
            port=args.port,
        )
        host, port = proxy.start(
            blocking=False, proactive_interval_seconds=args.tick_interval
        )
        print(
            f"proactive-layer gateway proxy listening on http://{host}:{port} -> {args.upstream}"
        )
        try:
            proxy._httpd.serve_forever()  # type: ignore[union-attr]
        except KeyboardInterrupt:
            proxy.stop()
        return 0

    if args.command == "run-model":
        llm = OpenAICompatibleLLM.ollama(model=args.model, base_url=args.ollama_url)
        engine = ProactiveEngine(
            llm=llm,
            policy=CooldownPolicy(min_idle_seconds=20.0, cooldown_seconds=60.0),
            store=SQLiteStore(args.db),
        )
        guard = InboundGuard(
            policy=GuardPolicy(
                allowed_scope=args.scope,
                semantic_security=True,
                handle_simple_chat=True,
                redact_pii=True,
            ),
            llm=llm,
        )
        proxy = ProactiveGatewayProxy(
            engine=engine,
            upstream_url=args.upstream,
            guard=guard,
            cache=ResponseCache(ttl_seconds=300.0),
            metrics=GatewayMetrics(),
            account_store=AccountStore(args.db),
            host=args.host,
            port=args.port,
        )
        host, port = proxy.start(
            blocking=False, proactive_interval_seconds=args.tick_interval
        )
        print(
            f"proactive-layer Living Model ({args.model}) running at http://{host}:{port}/dashboard"
        )
        try:
            proxy._httpd.serve_forever()  # type: ignore[union-attr]
        except KeyboardInterrupt:
            proxy.stop()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
