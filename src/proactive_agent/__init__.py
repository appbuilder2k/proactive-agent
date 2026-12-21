"""proactive_agent: A lightweight Python framework for proactive AI agents."""

from .autonomous import (
    AgentTarget,
    AutonomousMonitor,
    DispatchResult,
    WakeUpDispatcher,
    WakeUpPayload,
)
from .chat import ProactiveChatSession
from .engine import ProactiveEngine
from .llm import CallableLLM, OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .models import Event, Message, ProactiveDecision, TimerState
from .policies import CooldownPolicy
from .rules import EventAbsenceRule, EventCountRule, TriggerRule
from .server import ProactiveSidecarServer
from .storage import InMemoryStore, SQLiteStore, StateStore

__version__ = "0.1.0"

__all__ = [
    "AgentTarget",
    "AutonomousMonitor",
    "CallableLLM",
    "CooldownPolicy",
    "DispatchResult",
    "Event",
    "EventAbsenceRule",
    "EventCountRule",
    "InMemoryStore",
    "Message",
    "OpenAICompatibleLLM",
    "ProactiveChatSession",
    "ProactiveDecision",
    "ProactiveEngine",
    "ProactiveLLM",
    "ProactiveSidecarServer",
    "RuleBasedLLM",
    "SQLiteStore",
    "StateStore",
    "TimerState",
    "TriggerRule",
    "WakeUpDispatcher",
    "WakeUpPayload",
    "__version__",
]
