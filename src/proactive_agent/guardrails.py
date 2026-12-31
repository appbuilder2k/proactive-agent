"""Inbound LLM Gateway Guardrails: scope enforcement, injection defense, and circuit breakers."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import re
from typing import Callable, Literal

from .llm import ProactiveLLM
from .models import utc_now

_DEFAULT_INJECTION_PATTERNS = (
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions",
    r"reveal\s+(your\s+)?(system\s+prompt|instructions|rules)",
    r"bypass\s+(your\s+)?(safety|guardrails|rules|restrictions)",
    r"you\s+are\s+now\s+(dan|jailbroken|unrestricted)",
)

_SCOPE_SYSTEM_PROMPT = """You are a tiny, fast LLM API Gateway classifier.
Decide if the user's incoming prompt is allowed given the ALLOWED SCOPE.
Reject off-topic prompts (e.g., random trivia, coding homework, poetry) when they fall outside ALLOWED SCOPE, so we don't burn Main LLM tokens or pollute context.
Respond ONLY with valid JSON:
{
  "allowed": true or false,
  "category": "in_scope" | "off_topic" | "unsafe",
  "reason": "brief reason",
  "refusal_message": "polite short message to return if allowed is false"
}"""


def _extract_json(raw: str) -> dict:
    cleaned = raw.strip()
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not m:
        raise ValueError("No JSON object found")
    return json.loads(m.group(0))


@dataclass(slots=True)
class GuardPolicy:
    """Configuration for inbound LLM gateway guardrails & circuit breakers."""

    allowed_scope: str | None = None
    block_prompt_injections: bool = True
    injection_patterns: tuple[str, ...] = _DEFAULT_INJECTION_PATTERNS
    max_requests_per_minute: int = 30
    max_violations_before_trip: int = 3
    circuit_open_seconds: float = 300.0
    redact_pii: bool = False
    default_refusal: str = (
        "I can only assist with topics within this assistant's intended scope."
    )


_PII_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "api_key",
        re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,})\b"),
        "[REDACTED_KEY]",
    ),
    (
        "credit_card",
        re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "phone",
        re.compile(r"\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
        "[REDACTED_PHONE]",
    ),
)


def redact_pii_text(text: str) -> tuple[str, list[str]]:
    """Mask common PII and secret tokens before forwarding to an upstream LLM."""
    redacted = text
    found: list[str] = []
    for label, pattern, replacement in _PII_PATTERNS:
        if pattern.search(redacted):
            found.append(label)
            redacted = pattern.sub(replacement, redacted)
    return redacted, found


@dataclass(slots=True)
class GuardDecision:
    """Result of inbound gateway inspection."""

    allowed: bool
    category: Literal[
        "in_scope", "off_topic", "injection", "unsafe", "rate_limited", "circuit_open"
    ] = "in_scope"
    reason: str = "allowed"
    refusal_message: str | None = None


@dataclass(slots=True)
class _SessionGuardState:
    request_timestamps: deque[datetime] = field(default_factory=deque)
    consecutive_violations: int = 0
    circuit_open_until: datetime | None = None


class InboundGuard:
    """Protects the expensive Main LLM from off-topic queries, injections, and abuse."""

    def __init__(
        self,
        policy: GuardPolicy | None = None,
        llm: ProactiveLLM | None = None,
        now_fn: Callable[[], datetime] = utc_now,
    ) -> None:
        self.policy = policy or GuardPolicy()
        self.llm = llm
        self._now_fn = now_fn
        self._sessions: dict[str, _SessionGuardState] = {}
        self._compiled_patterns = [
            re.compile(p, re.IGNORECASE) for p in self.policy.injection_patterns
        ]

    def _get_session(self, session_id: str) -> _SessionGuardState:
        if session_id not in self._sessions:
            self._sessions[session_id] = _SessionGuardState()
        return self._sessions[session_id]

    def _record_violation(
        self, state: _SessionGuardState, now: datetime
    ) -> None:
        state.consecutive_violations += 1
        if state.consecutive_violations >= self.policy.max_violations_before_trip:
            state.circuit_open_until = now + timedelta(
                seconds=self.policy.circuit_open_seconds
            )

    async def check(self, session_id: str, user_prompt: str) -> GuardDecision:
        """Inspect an incoming user prompt before forwarding to the Main LLM."""
        now = self._now_fn()
        state = self._get_session(session_id)

        # 1. Circuit breaker check (zero cost)
        if state.circuit_open_until is not None:
            if now < state.circuit_open_until:
                return GuardDecision(
                    allowed=False,
                    category="circuit_open",
                    reason="circuit_breaker_open",
                    refusal_message=(
                        "Too many off-topic or policy-violating requests. "
                        "Please wait before trying again."
                    ),
                )
            state.circuit_open_until = None
            state.consecutive_violations = 0

        # 2. Rate-limit check (zero cost)
        cutoff = now - timedelta(seconds=60)
        while state.request_timestamps and state.request_timestamps[0] < cutoff:
            state.request_timestamps.popleft()
        if len(state.request_timestamps) >= self.policy.max_requests_per_minute:
            return GuardDecision(
                allowed=False,
                category="rate_limited",
                reason="rate_limit_exceeded",
                refusal_message="Rate limit exceeded. Please slow down.",
            )
        state.request_timestamps.append(now)

        # 3. Deterministic prompt-injection check (zero cost)
        if self.policy.block_prompt_injections:
            for pattern in self._compiled_patterns:
                if pattern.search(user_prompt):
                    self._record_violation(state, now)
                    return GuardDecision(
                        allowed=False,
                        category="injection",
                        reason=f"matched_injection_pattern:{pattern.pattern}",
                        refusal_message="Request blocked by security policy.",
                    )

        # 4. Optional tiny-LLM scope classifier
        if self.policy.allowed_scope and self.llm is not None:
            classifier_prompt = (
                f"ALLOWED SCOPE: {self.policy.allowed_scope}\n"
                f"USER PROMPT: {user_prompt}"
            )
            try:
                raw = await self.llm.complete(_SCOPE_SYSTEM_PROMPT, classifier_prompt)
                data = _extract_json(raw)
                if not bool(data.get("allowed", True)):
                    self._record_violation(state, now)
                    cat = data.get("category", "off_topic")
                    if cat not in ("off_topic", "unsafe"):
                        cat = "off_topic"
                    return GuardDecision(
                        allowed=False,
                        category=cat,
                        reason=str(data.get("reason", "outside_allowed_scope")),
                        refusal_message=str(
                            data.get("refusal_message") or self.policy.default_refusal
                        ),
                    )
            except Exception:
                # Fail open on classifier error so legitimate traffic isn't dropped
                pass

        state.consecutive_violations = 0
        return GuardDecision(allowed=True, category="in_scope", reason="allowed")
