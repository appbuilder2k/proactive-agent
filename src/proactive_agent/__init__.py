"""proactive_agent: A lightweight Python framework for proactive AI agents."""

from .autonomous import (
    AgentTarget,
    AutonomousMonitor,
    WakeUpDispatcher,
    WakeUpPayload,
)
from .chat import ProactiveChatSession
from .engine import ProactiveEngine
from .llm import CallableLLM, OpenAICompatibleLLM, ProactiveLLM, RuleBasedLLM
from .models import Event, Message, ProactiveDecision, TimerState
from .policies import CooldownPolicy

__version__ = "0.1.0"

__all__ = [
    "AgentTarget",
    "AutonomousMonitor",
    "CallableLLM",
    "CooldownPolicy",
    "Event",
    "Message",
    "OpenAICompatibleLLM",
    "ProactiveChatSession",
    "ProactiveDecision",
    "ProactiveEngine",
    "ProactiveLLM",
    "RuleBasedLLM",
    "TimerState",
    "WakeUpDispatcher",
    "WakeUpPayload",
    "__version__",
]
