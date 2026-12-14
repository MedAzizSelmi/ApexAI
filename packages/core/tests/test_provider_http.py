"""Shared provider HTTP layer: rate limiting, retries and provenance fingerprints."""

import httpx
import pytest
from apex_core.infrastructure.providers.http import (
    ProviderError,
    ProviderHttpClient,
    ProviderUnavailableError,
    RateLimiter,
    content_hash,
    request_fingerprint,
)


class FakeClock:
    """Deterministic time: sleeping just advances the clock."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_client(handler, clock: FakeClock, **kwargs) -> ProviderHttpClient:
    limiter = RateLimiter(per_second=1000, clock=clock, sleep=clock.sleep)
    return ProviderHttpClient(
        "testprov",
        "https://example.test/api",
        limiter,
        transport=httpx.MockTransport(handler),
        sleep=clock.sleep,
        **kwargs,
    )


# --------------------------------------------------------------------------- rate limiter


def test_burst_limit_spaces_requests():
    clock = FakeClock()
    limiter = RateLimiter(per_second=4, clock=clock, sleep=clock.sleep)
    for _ in range(5):
        limiter.acquire()
    assert sum(clock.sleeps) == pytest.approx(1.0)  # 4 gaps of 0.25s


def test_sustained_limit_waits_for_the_window_to_free_up():
    clock = FakeClock()
    limiter = RateLimiter(
        per_second=1000, per_window=3, window_seconds=10, clock=clock, sleep=clock.sleep
    )
    for _ in range(3):
        limiter.acquire()
    started = clock.now
    limiter.acquire()  # 4th request in the same 10s window must wait
    assert clock.now - started == pytest.approx(10.0 - 0.002, abs=0.01)


# --------------------------------------------------------------------------- fingerprints


def test_request_fingerprint_ignores_parameter_order():
    a = request_fingerprint("2023/results/", {"limit": 100, "offset": 0})
    b = request_fingerprint("2023/results/", {"offset": 0, "limit": 100})
    assert a == b
    assert a != request_fingerprint("2023/results/", {"limit": 100, "offset": 100})


def test_content_hash_ignores_key_order():
    assert content_hash({"a": 1, "b": [1, 2]}) == content_hash({"b": [1, 2], "a": 1})
    assert content_hash({"a": 1}) != content_hash({"a": 2})


# --------------------------------------------------------------------------- client


def test_success_returns_a_complete_raw_response():
    clock = FakeClock()
    client = make_client(lambda request: httpx.Response(200, json={"ok": True}), clock)
    raw = client.get_json("2023/races/", {"limit": 100})
    assert raw.payload == {"ok": True}
    assert raw.provider == "testprov"
    assert raw.url.startswith("https://example.test/api/2023/races/")
    assert raw.fetched_at.tzinfo is not None
    assert len(raw.request_fingerprint) == len(raw.content_hash) == 64


def test_429_honours_retry_after_then_succeeds():
    clock = FakeClock()
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(200, json={"ok": True}),
        ]
    )
    client = make_client(lambda request: next(responses), clock)
    assert client.get_json("x").payload == {"ok": True}
    assert 7.0 in clock.sleeps


def test_transport_errors_are_retried():
    clock = FakeClock()
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json=[])

    assert make_client(handler, clock).get_json("x").payload == []
    assert calls["n"] == 2


def test_persistent_server_errors_give_up_with_exponential_backoff():
    clock = FakeClock()
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503)

    client = make_client(handler, clock, max_retries=3, backoff_seconds=1.0)
    with pytest.raises(ProviderUnavailableError, match="after 4 attempts"):
        client.get_json("x")
    assert calls["n"] == 4
    assert [s for s in clock.sleeps if s >= 1] == [1.0, 2.0, 4.0]


def test_client_errors_are_not_retried():
    clock = FakeClock()
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(404)

    with pytest.raises(ProviderError, match="HTTP 404"):
        make_client(handler, clock).get_json("x")
    assert calls["n"] == 1
