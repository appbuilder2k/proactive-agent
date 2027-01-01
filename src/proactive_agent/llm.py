"""BYOK (Bring Your Own Key) LLM adapters for the proactive evaluator."""

from __future__ import annotations

import asyncio
import inspect
import json
import time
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
    Includes automatic retry with exponential backoff on 429 / 5xx errors.
    """

    def __init__(
        self,
        model: str,
        api_key: str = "",
        base_url: str = "https://api.openai.com/v1",
        temperature: float = 0.4,
        max_tokens: int = 250,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
        extra_headers: dict[str, str] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.extra_headers = extra_headers or {}
        self.extra_body = extra_body or {}

    @classmethod
    def openai(cls, api_key: str, model: str = "gpt-4o-mini", **kwargs) -> OpenAICompatibleLLM:
        return cls(model=model, api_key=api_key, base_url="https://api.openai.com/v1", **kwargs)

    @classmethod
    def ollama(
        cls,
        model: str = "qwen2.5:1.5b",
        base_url: str = "http://localhost:11434/v1",
        **kwargs,
    ) -> OpenAICompatibleLLM:
        return cls(model=model, api_key="ollama", base_url=base_url, **kwargs)

    @classmethod
    def groq(cls, api_key: str, model: str = "llama-3.1-8b-instant", **kwargs) -> OpenAICompatibleLLM:
        return cls(
            model=model,
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1",
            **kwargs,
        )

    @classmethod
    def openrouter(
        cls,
        api_key: str,
        model: str = "nvidia/nemotron-3.5-lightning:free",
        max_tokens: int = 800,
        disable_reasoning: bool = True,
        **kwargs,
    ) -> OpenAICompatibleLLM:
        extra_body = dict(kwargs.pop("extra_body", {}) or {})
        if disable_reasoning and "reasoning" not in extra_body:
            extra_body["reasoning"] = {"enabled": False}
        return cls(
            model=model,
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            max_tokens=max_tokens,
            extra_body=extra_body,
            **kwargs,
        )

    def _post_sync(self, system_prompt: str, user_prompt: str) -> str:
        url = f"{self.base_url}/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            **self.extra_body,
        }
        headers = {
            "Content-Type": "application/json",
            **self.extra_headers,
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        data_bytes = json.dumps(payload).encode("utf-8")
        last_exc: Exception | None = None

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=data_bytes,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                choices = body.get("choices") or []
                if not choices:
                    return "{}"
                msg = choices[0].get("message", {})
                content = msg.get("content") or ""
                if not content.strip():
                    content = msg.get("reasoning") or msg.get("reasoning_content") or ""
                return content or "{}"
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                last_exc = RuntimeError(
                    f"Proactive LLM HTTP {exc.code} from {url}: {detail}"
                )
                if exc.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2**attempt))
                    continue
                raise last_exc from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_seconds * (2**attempt))
                    continue
                raise RuntimeError(f"Proactive LLM request failed: {exc}") from exc

        raise RuntimeError(f"Proactive LLM request failed: {last_exc}")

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
