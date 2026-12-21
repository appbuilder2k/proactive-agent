"""BYOK (Bring Your Own Key) LLM adapters for the proactive evaluator."""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any, Awaitable, Callable, Protocol
import urllib.error
import urllib.request


class ProactiveLLM(Protocol):
    """Protocol for any cheap/tiny model used to decide proactive actions."""

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        """Return raw text (expected JSON) from the proactive model."""
        ...


class OpenAICompatibleLLM:
    """Zero-dependency client for any OpenAI-compatible ``/chat/completions`` API.

    Works with OpenAI (``gpt-4o-mini``, ``gpt-4.1-nano``), Groq, OpenRouter,
    Together, Ollama (``http://localhost:11434/v1``), and vLLM.
    """

    def __init__(
        self,
        model: str,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        temperature: float = 0.4,
        max_tokens: int = 250,
        timeout_seconds: float = 20.0,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self.extra_headers = extra_headers or {}

    def _post_sync(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Proactive LLM HTTP {exc.code} from {url}: {detail}"
            ) from exc

        choices = body.get("choices") or []
        if not choices:
            return "{}"
        return choices[0].get("message", {}).get("content", "") or "{}"

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        return await asyncio.to_thread(self._post_sync, system_prompt, user_prompt)


class CallableLLM:
    """Wrap any sync or async ``(system_prompt, user_prompt) -> str`` function."""

    def __init__(
        self,
        fn: Callable[[str, str], str | Awaitable[str]],
    ) -> None:
        self._fn = fn

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        result = self._fn(system_prompt, user_prompt)
        if inspect.isawaitable(result):
            return await result
        return result


class RuleBasedLLM:
    """Zero-cost deterministic fallback evaluator (no external API needed)."""

    def __init__(
        self,
        default_chat_nudge: str = "Hey, just checking in—let me know if you'd like to continue or try another approach.",
        default_agent: str | None = None,
        default_goal: str = "Follow up on idle session",
    ) -> None:
        self.default_chat_nudge = default_chat_nudge
        self.default_agent = default_agent
        self.default_goal = default_goal

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        is_autonomous = "MODE: autonomous" in user_prompt
        if is_autonomous and self.default_agent:
            return json.dumps(
                {
                    "should_act": True,
                    "action_type": "wake_agent",
                    "target_agent": self.default_agent,
                    "suggested_goal": self.default_goal,
                    "reason": "Idle threshold reached (rule-based evaluator)",
                    "confidence": 0.75,
                }
            )
        if not is_autonomous:
            return json.dumps(
                {
                    "should_act": True,
                    "action_type": "chat_nudge",
                    "message": self.default_chat_nudge,
                    "reason": "User idle threshold reached (rule-based evaluator)",
                    "confidence": 0.75,
                }
            )
        return json.dumps(
            {
                "should_act": False,
                "action_type": "none",
                "reason": "No matching rule",
                "confidence": 0.0,
            }
        )
