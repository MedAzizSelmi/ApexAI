"""OpenF1 HTTP access. No pagination: each query returns every matching row."""

from __future__ import annotations

import time
from collections.abc import Callable

import httpx

from apex_core.infrastructure.providers.http import (
    ProviderError,
    ProviderHttpClient,
    RateLimiter,
    RawResponse,
    shared_rate_limiter,
)

BASE_URL = "https://api.openf1.org/v1"


class OpenF1Client:
    PROVIDER = "openf1"

    def __init__(self, http: ProviderHttpClient) -> None:
        self._http = http

    @classmethod
    def create(
        cls,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> OpenF1Client:
        # Free tier: 3 requests/second and 30 requests/minute. We stay just under both.
        def make() -> RateLimiter:
            return RateLimiter(
                per_second=2.5, per_window=28, window_seconds=60, clock=clock, sleep=sleep
            )

        # Real time -> one limiter for the whole process; injected time (tests) -> private.
        is_real_time = clock is time.monotonic and sleep is time.sleep
        limiter = shared_rate_limiter(cls.PROVIDER, make) if is_real_time else make()
        http = ProviderHttpClient(cls.PROVIDER, BASE_URL, limiter, transport=transport, sleep=sleep)
        return cls(http)

    def fetch(self, endpoint: str, **params: int | str) -> RawResponse:
        """Fetch one endpoint. Rows are validated one by one in the mapper, so a single
        malformed row is reported and skipped instead of failing the whole response."""
        raw = self._http.get_json(endpoint, params, not_found_payload=[])
        if not isinstance(raw.payload, list):
            raise ProviderError(f"openf1 {endpoint}: expected a JSON list")
        return raw

    def close(self) -> None:
        self._http.close()
