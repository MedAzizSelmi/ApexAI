"""Jolpica HTTP access: endpoints, rate limits and pagination."""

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
from apex_core.infrastructure.providers.jolpica.schemas import JMRData, JRace

BASE_URL = "https://api.jolpi.ca/ergast/f1"
PAGE_LIMIT = 100  # maximum allowed by the API
MAX_PAGES = 200  # safety net against a misbehaving paginator


class JolpicaClient:
    """Fetches Ergast-compatible race tables, following pagination to the end."""

    PROVIDER = "jolpica"

    def __init__(self, http: ProviderHttpClient) -> None:
        self._http = http

    @classmethod
    def create(
        cls,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> JolpicaClient:
        # Published limits: burst 4 req/s, sustained 500 req/h (docs/rate_limits.md).
        # We stay slightly under both.
        def make() -> RateLimiter:
            return RateLimiter(per_second=3.5, per_window=480, clock=clock, sleep=sleep)

        # Real time -> one limiter for the whole process; injected time (tests) -> private.
        is_real_time = clock is time.monotonic and sleep is time.sleep
        limiter = shared_rate_limiter(cls.PROVIDER, make) if is_real_time else make()
        http = ProviderHttpClient(cls.PROVIDER, BASE_URL, limiter, transport=transport, sleep=sleep)
        return cls(http)

    def fetch_pages(self, path: str) -> list[tuple[RawResponse, JMRData]]:
        """Fetch every page of a race-table endpoint.

        Pagination is by *row* (e.g. one result), not by race, so one race's results
        can be split across two pages. Callers must merge by (season, round); see
        `merge_races`.
        """
        pages: list[tuple[RawResponse, JMRData]] = []
        offset = 0
        for _ in range(MAX_PAGES):
            raw = self._http.get_json(path, {"limit": PAGE_LIMIT, "offset": offset})
            try:
                mrdata = JMRData.model_validate(raw.payload["MRData"])
            except (KeyError, TypeError) as exc:
                raise ProviderError(f"jolpica {path}: response has no MRData envelope") from exc
            pages.append((raw, mrdata))

            # The server may return a smaller limit than requested; trust its envelope.
            offset = mrdata.offset + mrdata.limit
            if mrdata.limit <= 0 or offset >= mrdata.total:
                return pages
        raise ProviderError(f"jolpica {path}: more than {MAX_PAGES} pages; aborting")

    def close(self) -> None:
        self._http.close()


def merge_races(pages: list[tuple[RawResponse, JMRData]]) -> list[tuple[JRace, RawResponse]]:
    """Merge races split across pages, keeping each race with the response it started in.

    Without this, a race whose results straddle a page boundary would be ingested twice,
    each time with only part of its results.
    """
    merged: dict[tuple[int, int], tuple[JRace, RawResponse]] = {}
    for raw, mrdata in pages:
        for race in mrdata.races:
            key = (race.season, race.round)
            if key not in merged:
                merged[key] = (race, raw)
                continue
            existing, first_raw = merged[key]
            merged[key] = (
                existing.model_copy(
                    update={
                        "results": existing.results + race.results,
                        "qualifying_results": existing.qualifying_results + race.qualifying_results,
                        "sprint_results": existing.sprint_results + race.sprint_results,
                    }
                ),
                first_raw,
            )
    return sorted(merged.values(), key=lambda item: (item[0].season, item[0].round))
