"""LLM interface. The agent depends on this protocol, never on a vendor SDK (ADR-0004)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from apex_core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    model: str | None = None  # which model actually answered (matters with fallbacks)


class LLMClient(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict] | None) -> LLMReply: ...


class LLMNotConfiguredError(RuntimeError):
    pass


class LLMUnavailableError(RuntimeError):
    """Every configured model stayed unavailable (overloaded, rate-limited, unreachable)."""


class LLMQuotaExceededError(LLMUnavailableError):
    """The account's quota is used up (e.g. a free tier's daily limit): waiting minutes
    won't help, so callers that wait out overloads should stop instead."""


_QUOTA_MARKERS = ("exceeded your current quota", "resource_exhausted", "quota exceeded")


def _is_quota(exc: Exception) -> bool:
    """A 429 can mean 'too many requests this minute' or 'quota used up'; only the text
    tells them apart. Live: Gemini says 'You exceeded your current quota'."""
    text = str(exc).casefold()
    return any(marker in text for marker in _QUOTA_MARKERS)


def _transient_errors() -> tuple[type[Exception], ...]:
    import litellm

    return (
        litellm.ServiceUnavailableError,  # 503: overloaded
        litellm.RateLimitError,  # 429: quota or rate limit
        litellm.Timeout,
        litellm.APIConnectionError,
        litellm.InternalServerError,  # 5xx
    )


class LiteLLMClient:
    """Any provider LiteLLM supports, e.g. 'openai/...', 'anthropic/...', 'gemini/...',
    or a local 'ollama/...' model. The model name comes from LLM_MODEL.

    Temporary provider problems (overload, rate limits, timeouts) are retried with
    exponential backoff; if the main model stays unavailable, the optional fallback model
    is tried. Permanent errors (bad key, bad request) are raised immediately.
    """

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        *,
        fallback_model: str | None = None,
        temperature: float | None = None,
        timeout: float = 60.0,
        retries: int = 2,
        backoff_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self.fallback_model = fallback_model
        self.api_key = api_key
        self.temperature = temperature
        self.timeout = timeout
        self.retries = retries
        self.backoff_seconds = backoff_seconds
        self._sleep = sleep

    def complete(self, messages: list[dict[str, Any]], tools: list[dict] | None) -> LLMReply:
        import litellm  # heavy import: only when a real model is used

        litellm.suppress_debug_info = True  # no "Give Feedback" banner on every error

        transient = _transient_errors()
        models = [self.model] + ([self.fallback_model] if self.fallback_model else [])
        last_error: Exception | None = None
        retired: list[str] = []
        exhausted: list[str] = []
        for model in models:
            for attempt in range(self.retries + 1):
                try:
                    response = self._call(litellm, model, messages, tools)
                except litellm.NotFoundError as exc:
                    # The provider doesn't serve this model (retired or misspelt).
                    # Retrying won't help; the next configured model might.
                    logger.warning("%s is not available from the provider; skipping it", model)
                    retired.append(model)
                    last_error = exc
                    break
                except transient as exc:
                    last_error = exc
                    if _is_quota(exc):
                        # Retrying in seconds can't restore a used-up quota.
                        logger.warning("%s: quota exhausted; not retrying", model)
                        exhausted.append(model)
                        break
                    if attempt < self.retries:
                        delay = self.backoff_seconds * 2**attempt
                        logger.warning(
                            "%s unavailable (%s); retry %d/%d in %.0fs",
                            model, type(exc).__name__, attempt + 1, self.retries, delay,
                        )  # fmt: skip
                        self._sleep(delay)
                    continue
                return self._parse(response, model)
            if model != models[-1]:
                logger.warning("%s still unavailable; falling back to %s", model, models[-1])
        if retired and len(retired) == len(models):
            raise LLMNotConfiguredError(
                f"The provider does not serve {', '.join(retired)}. The model may have been "
                "retired: list the current ones and update LLM_MODEL / LLM_FALLBACK_MODEL "
                "in .env."
            )
        reason = (
            f"{type(last_error).__name__}: {str(last_error)[:200]}" if last_error else "unknown"
        )
        if retired:
            reason += f" (not served by the provider: {', '.join(retired)})"
        if exhausted and len(exhausted) + len(retired) == len(models):
            raise LLMQuotaExceededError(
                f"Quota used up for {', '.join(exhausted)}. Free tiers reset daily; "
                "try again after the reset, or use a key with billing enabled."
            )
        raise LLMUnavailableError(
            f"No model could answer ({', '.join(models)}). Last error: {reason}. "
            "This is usually temporary: try again shortly, or set LLM_FALLBACK_MODEL."
        )

    def _call(self, litellm: Any, model: str, messages: list[dict], tools: list[dict] | None):
        options: dict[str, Any] = {}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        return litellm.completion(
            model=model,
            messages=messages,
            tools=tools or None,
            api_key=self.api_key,
            timeout=self.timeout,
            # Models differ in what they accept (e.g. reasoning models reject temperature).
            # Drop unsupported options instead of failing, so switching providers just works.
            drop_params=True,
            **options,
        )

    @staticmethod
    def _parse(response: Any, model: str) -> LLMReply:
        message = response.choices[0].message
        calls = []
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {"__invalid_json__": call.function.arguments}
            calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
        usage = getattr(response, "usage", None)
        return LLMReply(
            content=message.content,
            tool_calls=calls,
            usage={
                "prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
            },
            model=model,
        )


def llm_from_settings(*, use_fallback: bool = True) -> LiteLLMClient:
    """use_fallback=False for measurements: an answer from another model isn't comparable."""
    settings = get_settings()
    if not settings.llm_model:
        raise LLMNotConfiguredError(
            "LLM_MODEL is not set. Add it (and LLM_API_KEY) to .env, e.g. LLM_MODEL=openai/<model>."
        )
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    return LiteLLMClient(
        settings.llm_model,
        key or None,
        fallback_model=(settings.llm_fallback_model or None) if use_fallback else None,
    )
