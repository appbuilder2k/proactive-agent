"""proactive_agent: A lightweight Python framework & LLM Gateway for proactive AI agents."""

from .accounts import AccountStore, GatewayProfile, UserAccount
from .autonomous import (
    AgentTarget,
    AutonomousMonitor,
    DispatchResult,
    WakeUpDispatcher,
    WakeUpPayload,
)
from .cache import ResponseCache
from .chat import ProactiveChatSession
from .engine import ProactiveEngine
from .guardrails import GuardDecision, GuardPolicy, InboundGuard, redact_pii_text
from .llm import CallableLLM, OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .metrics import GatewayMetrics
from .models import Event, Message, ProactiveDecision, TimerState
from .policies import CooldownPolicy
from .proxy import ProactiveGatewayProxy
from .rules import EventAbsenceRule, EventCountRule, TriggerRule
from .server import ProactiveSidecarServer
from .storage import InMemoryStore, SQLiteStore, StateStore

__version__ = "0.4.0"

__all__ = [
    "AccountStore",
    "AgentTarget",
    "AutonomousMonitor",
    "CallableLLM",
    "CooldownPolicy",
    "DispatchResult",
    "Event",
    "EventAbsenceRule",
    "EventCountRule",
    "GatewayMetrics",
    "GatewayProfile",
    "GuardDecision",
    "GuardPolicy",
    "InMemoryStore",
    "InboundGuard",
    "Message",
    "OpenAICompatibleLLM",
    "ProactiveChatSession",
    "ProactiveDecision",
    "ProactiveEngine",
    "ProactiveGatewayProxy",
    "ProactiveLLM",
    "ProactiveSidecarServer",
    "ResponseCache",
    "RuleBasedLLM",
    "SQLiteStore",
    "StateStore",
    "TimerState",
    "TriggerRule",
    "UserAccount",
    "WakeUpDispatcher",
    "WakeUpPayload",
    "__version__",
    "redact_pii_text",
]
