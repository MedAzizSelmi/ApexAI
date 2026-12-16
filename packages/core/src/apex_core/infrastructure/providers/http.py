"""Shared HTTP layer for all provider adapters.

Responsibilities: respect each provider's rate limits, retry transient failures politely,
and describe every response well enough to store it as a `SourceRecord` (provenance).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

USER_AGENT = "apex-ai/0.1 (F1 intelligence portfolio project; +https://github.com/MedAzizSelmi)"


class ProviderError(Exception):
    """A provider request failed and should not be retried further."""


class ProviderUnavailableError(ProviderError):
    """The provider kept failing (5xx, timeouts or throttling) after all retries."""


# --------------------------------------------------------------------------- rate limiting


class RateLimiter:
    """Client-side limiter enforcing a burst rate and a sustained (windowed) quota.

    Example (Jolpica): 4 requests/second burst, 500 requests/hour sustained.
    Waiting is done *before* sending, so we never rely on the provider to throttle us.
    `clock` and `sleep` are injectable so tests run instantly and deterministically.

    This limiter is per-process. A shared, Redis-backed limiter for multiple workers
    is APEX-018.
    """

    def __init__(
        self,
        per_second: float,
        per_window: int | None = None,
        window_seconds: float = 3600.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._min_interval = 1.0 / per_second
        self._per_window = per_window
        self._window = window_seconds
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """Block until a request may be sent. Returns the seconds waited."""
        with self._lock:
            waited = 0.0
            now = self._clock()

            if self._per_window is not None:
                while self._sent and now - self._sent[0] >= self._window:
                    self._sent.popleft()
                if len(self._sent) >= self._per_window:
                    delay = self._window - (now - self._sent[0])
                    # Short waits are normal pacing; only long ones are worth showing.
                    log = logger.info if delay >= 5 else logger.debug
                    log("Rate limit reached; waiting %.0fs", delay)
                    self._sleep(delay)
                    waited += delay
                    now = self._clock()
                    while self._sent and now - self._sent[0] >= self._window:
                        self._sent.popleft()

            if self._last is not None:
                delay = self._min_interval - (now - self._last)
                if delay > 0:
                    self._sleep(delay)
                    waited += delay
                    now = self._clock()

            self._last = now
            self._sent.append(now)
            return waited


_SHARED_LIMITERS: dict[str, RateLimiter] = {}
_SHARED_LOCK = threading.Lock()


def shared_rate_limiter(key: str, factory: Callable[[], RateLimiter]) -> RateLimiter:
    """One limiter per provider per process, shared by every client in that process.

    Long jobs create many clients (one per season); a per-client limiter would forget the
    requests made by previous seasons and exceed sustained quotas. Sharing across several
    processes or machines needs a Redis-backed limiter (APEX-018).
    """
    with _SHARED_LOCK:
        if key not in _SHARED_LIMITERS:
            _SHARED_LIMITERS[key] = factory()
        return _SHARED_LIMITERS[key]


# --------------------------------------------------------------------------- responses


def request_fingerprint(endpoint: str, params: Mapping[str, Any]) -> str:
    """Stable identity of a request: same endpoint + params (in any order) = same hash."""
    canonical = json.dumps({"endpoint": endpoint, "params": dict(params)}, sort_keys=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


def content_hash(payload: Any) -> str:
    """Hash of the response body, independent of key order and whitespace."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class RawResponse:
    """One provider response, with everything needed to persist it as a SourceRecord."""

    provider: str
    endpoint: str
    params: dict[str, Any]
    url: str
    payload: Any
    fetched_at: datetime
    request_fingerprint: str = field(init=False)
    content_hash: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "request_fingerprint", request_fingerprint(self.endpoint, self.params)
        )
        object.__setattr__(self, "content_hash", content_hash(self.payload))


# --------------------------------------------------------------------------- client

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class ProviderHttpClient:
    """JSON-over-HTTP client with rate limiting and bounded, polite retries."""

    def __init__(
        self,
        provider: str,
        base_url: str,
        rate_limiter: RateLimiter,
        *,
        max_retries: int = 4,
        backoff_seconds: float = 2.0,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.provider = provider
        self._limiter = rate_limiter
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            timeout=timeout_seconds,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            transport=transport,
            follow_redirects=True,
        )

    def get_json(
        self,
        endpoint: str,
        params: Mapping[str, Any] | None = None,
        *,
        not_found_payload: Any = None,
    ) -> RawResponse:
        """GET JSON. If `not_found_payload` is given, a 404 means "no results" and returns it."""
        params = dict(params or {})
        last_problem = "no attempt made"

        for attempt in range(self._max_retries + 1):
            self._limiter.acquire()
            try:
                response = self._http.get(endpoint.lstrip("/"), params=params)
            except httpx.TransportError as exc:
                last_problem = f"{type(exc).__name__}: {exc}"
                delay = self._backoff * 2**attempt
            else:
                if response.status_code == 200:
                    return RawResponse(
                        provider=self.provider,
                        endpoint=endpoint,
                        params=params,
                        url=str(response.url),
                        payload=response.json(),
                        fetched_at=datetime.now(UTC),
                    )
                if response.status_code == 404 and not_found_payload is not None:
                    return RawResponse(
                        provider=self.provider,
                        endpoint=endpoint,
                        params=params,
                        url=str(response.url),
                        payload=not_found_payload,
                        fetched_at=datetime.now(UTC),
                    )
                if response.status_code not in RETRYABLE_STATUS:
                    raise ProviderError(
                        f"{self.provider} {endpoint} returned HTTP {response.status_code}"
                    )
                last_problem = f"HTTP {response.status_code}"
                delay = self._retry_after(response) or self._backoff * 2**attempt

            if attempt < self._max_retries:
                logger.warning(
                    "%s %s failed (%s); retry %d/%d in %.1fs",
                    self.provider,
                    endpoint,
                    last_problem,
                    attempt + 1,
                    self._max_retries,
                    delay,
                )
                self._sleep(delay)

        raise ProviderUnavailableError(
            f"{self.provider} {endpoint} failed after {self._max_retries + 1} attempts: "
            f"{last_problem}"
        )

    @staticmethod
    def _retry_after(response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ProviderHttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
