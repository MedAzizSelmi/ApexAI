"""LiteLLMClient: what it sends, and how it parses replies (litellm is mocked)."""

from types import SimpleNamespace

import litellm
import pytest
from apex_core.intelligence.llm import (
    LiteLLMClient,
    LLMNotConfiguredError,
    LLMQuotaExceededError,
    LLMUnavailableError,
)


def fake_response(**message):
    msg = SimpleNamespace(content=message.get("content"), tool_calls=message.get("tool_calls"))
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)


def test_no_temperature_is_sent_by_default_and_unsupported_params_are_dropped(monkeypatch):
    sent = {}
    monkeypatch.setattr(
        litellm, "completion", lambda **kw: sent.update(kw) or fake_response(content="hi")
    )
    reply = LiteLLMClient("gemini/some-model", "key").complete(
        [{"role": "user", "content": "x"}], None
    )
    assert "temperature" not in sent
    assert sent["drop_params"] is True
    assert reply.content == "hi" and reply.usage == {"prompt_tokens": 11, "completion_tokens": 7}


def test_explicit_temperature_is_passed_through(monkeypatch):
    sent = {}
    monkeypatch.setattr(
        litellm, "completion", lambda **kw: sent.update(kw) or fake_response(content="ok")
    )
    LiteLLMClient("openai/some-model", "key", temperature=0.2).complete([], None)
    assert sent["temperature"] == 0.2


def test_tool_calls_are_parsed_and_bad_json_is_kept_visible(monkeypatch):
    calls = [
        SimpleNamespace(
            id="a", function=SimpleNamespace(name="find_session", arguments='{"year": 2025}')
        ),
        SimpleNamespace(id="b", function=SimpleNamespace(name="find_session", arguments="{oops")),
    ]
    monkeypatch.setattr(litellm, "completion", lambda **kw: fake_response(tool_calls=calls))
    reply = LiteLLMClient("gemini/m", "k").complete([], [{"type": "function"}])
    assert reply.tool_calls[0].arguments == {"year": 2025}
    assert reply.tool_calls[1].arguments == {"__invalid_json__": "{oops"}


# --------------------------------------------------------------------------- resilience


def overloaded(model):
    return litellm.ServiceUnavailableError("high demand", "gemini", model)


def client(**kwargs):
    sleeps = []
    return LiteLLMClient("gemini/main", "k", sleep=sleeps.append, **kwargs), sleeps


def test_transient_errors_are_retried_with_backoff(monkeypatch):
    attempts = []

    def flaky(**kw):
        attempts.append(kw["model"])
        if len(attempts) < 3:
            raise overloaded(kw["model"])
        return fake_response(content="ok")

    monkeypatch.setattr(litellm, "completion", flaky)
    llm, sleeps = client()
    reply = llm.complete([], None)
    assert reply.content == "ok" and reply.model == "gemini/main"
    assert sleeps == [2.0, 4.0]


def test_fallback_model_answers_when_the_main_one_stays_down(monkeypatch):
    def main_down(**kw):
        if kw["model"] == "gemini/main":
            raise overloaded(kw["model"])
        return fake_response(content="from fallback")

    monkeypatch.setattr(litellm, "completion", main_down)
    llm, _ = client(fallback_model="gemini/backup")
    reply = llm.complete([], None)
    assert (reply.content, reply.model) == ("from fallback", "gemini/backup")


def test_everything_down_raises_a_clear_error(monkeypatch):
    def down(**kw):
        raise overloaded(kw["model"])

    monkeypatch.setattr(litellm, "completion", down)
    llm, sleeps = client(fallback_model="gemini/backup")
    with pytest.raises(LLMUnavailableError, match="gemini/main, gemini/backup"):
        llm.complete([], None)
    assert len(sleeps) == 4  # two retries per model


def test_permanent_errors_are_not_retried(monkeypatch):
    calls = []

    def bad_key(**kw):
        calls.append(1)
        raise litellm.AuthenticationError("invalid key", "gemini", kw["model"])

    monkeypatch.setattr(litellm, "completion", bad_key)
    llm, sleeps = client(fallback_model="gemini/backup")
    with pytest.raises(litellm.AuthenticationError):
        llm.complete([], None)
    assert calls == [1] and sleeps == []


def not_found(model):
    return litellm.NotFoundError("model is no longer available", "gemini", model)


def test_a_retired_model_is_skipped_for_the_fallback(monkeypatch):
    attempts = []

    def retired_main(**kw):
        attempts.append(kw["model"])
        if kw["model"] == "gemini/main":
            raise not_found(kw["model"])
        return fake_response(content="from fallback")

    monkeypatch.setattr(litellm, "completion", retired_main)
    llm, sleeps = client(fallback_model="gemini/backup")
    reply = llm.complete([], None)
    assert reply.model == "gemini/backup"
    assert attempts == ["gemini/main", "gemini/backup"] and sleeps == []  # no pointless retries


def test_every_model_retired_is_a_configuration_error(monkeypatch):
    def gone(**kw):
        raise not_found(kw["model"])

    monkeypatch.setattr(litellm, "completion", gone)
    llm, _ = client(fallback_model="gemini/backup")
    with pytest.raises(LLMNotConfiguredError, match="gemini/main, gemini/backup"):
        llm.complete([], None)


def test_down_main_and_retired_fallback_says_both(monkeypatch):
    def mixed(**kw):
        raise overloaded(kw["model"]) if kw["model"] == "gemini/main" else not_found(kw["model"])

    monkeypatch.setattr(litellm, "completion", mixed)
    llm, _ = client(fallback_model="gemini/backup")
    with pytest.raises(LLMUnavailableError, match="not served by the provider: gemini/backup"):
        llm.complete([], None)


def test_a_used_up_quota_is_not_retried(monkeypatch):
    """Live: '429 You exceeded your current quota' was retried and waited on for 6 min."""
    calls = []

    def quota(**kw):
        calls.append(kw["model"])
        raise litellm.RateLimitError(
            "You exceeded your current quota, please check your plan", "gemini", kw["model"]
        )

    monkeypatch.setattr(litellm, "completion", quota)
    llm, sleeps = client(fallback_model="gemini/backup")
    with pytest.raises(LLMQuotaExceededError, match="Quota used up for gemini/main, gemini/backup"):
        llm.complete([], None)
    assert calls == ["gemini/main", "gemini/backup"] and sleeps == []
