"""proactive_agent: A lightweight Python framework & Living Model Gateway for proactive AI agents."""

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
from .living_model import (
    SILENT_TOKEN,
    format_time_aware_state,
    parse_living_model_output,
)
from .llm import CallableLLM, OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .metrics import GatewayMetrics
from .models import Event, Message, ProactiveDecision, TimerState
from .policies import CooldownPolicy
from .proxy import ProactiveGatewayProxy
from .rules import EventAbsenceRule, EventCountRule, TriggerRule
from .server import ProactiveSidecarServer
from .storage import InMemoryStore, SQLiteStore, StateStore

__version__ = "0.5.1"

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
    "SILENT_TOKEN",
    "SQLiteStore",
    "StateStore",
    "TimerState",
    "TriggerRule",
    "UserAccount",
    "WakeUpDispatcher",
    "WakeUpPayload",
    "__version__",
    "format_time_aware_state",
    "parse_living_model_output",
    "redact_pii_text",
]
