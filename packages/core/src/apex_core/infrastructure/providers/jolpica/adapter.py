"""High-level Jolpica adapter: one call per dataset, canonical records out."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

from apex_core.domain.f1.enums import SessionType
from apex_core.infrastructure.providers.base import AdapterBatch
from apex_core.infrastructure.providers.jolpica.client import JolpicaClient, merge_races
from apex_core.infrastructure.providers.jolpica.mapper import (
    PROVIDER,
    deduplicate,
    map_results,
    map_schedule,
    map_standings,
)

_RESULT_ENDPOINTS = {
    SessionType.RACE: "results",
    SessionType.QUALIFYING: "qualifying",
    SessionType.SPRINT: "sprint",
}


def _parse_warnings(pages) -> list[str]:
    return [warning for _, mrdata in pages for warning in mrdata.warnings]


def _path(year: int, round_: int | None, endpoint: str) -> str:
    return f"{year}/{round_}/{endpoint}/" if round_ is not None else f"{year}/{endpoint}/"


class JolpicaAdapter:
    """Fetches Jolpica data and returns validated canonical records.

    Persisting the batch (identity resolution, upserts, coverage) is the ingestion
    pipeline's job (APEX-015). The adapter never touches the database.
    """

    provider = PROVIDER

    def __init__(self, client: JolpicaClient) -> None:
        self._client = client

    def fetch_schedule(
        self, year: int, round_: int | None = None, *, now: datetime | None = None
    ) -> AdapterBatch:
        pages = self._client.fetch_pages(_path(year, round_, "races"))
        mapped = map_schedule(merge_races(pages), now=now or datetime.now(UTC))
        return AdapterBatch(
            provider=PROVIDER,
            responses=[raw for raw, _ in pages],
            records=mapped.records,
            warnings=_parse_warnings(pages) + mapped.warnings,
        )

    def fetch_results(
        self, year: int, session_type: SessionType, round_: int | None = None
    ) -> AdapterBatch:
        pages = self._client.fetch_pages(_path(year, round_, _RESULT_ENDPOINTS[session_type]))
        mapped = map_results(merge_races(pages), session_type)
        return AdapterBatch(
            provider=PROVIDER,
            responses=[raw for raw, _ in pages],
            records=mapped.records,
            warnings=_parse_warnings(pages) + mapped.warnings,
        )

    def fetch_standings(self, year: int, round_: int | None = None) -> AdapterBatch:
        """Driver and constructor standings after a round (default: the latest one)."""
        batch = AdapterBatch(provider=PROVIDER)
        for endpoint in ("driverstandings", "constructorstandings"):
            pages = self._client.fetch_pages(_path(year, round_, endpoint))
            mapped = map_standings(
                [(table, raw) for raw, mrdata in pages for table in mrdata.standings]
            )
            batch.extend(
                AdapterBatch(
                    provider=PROVIDER,
                    responses=[raw for raw, _ in pages],
                    records=mapped.records,
                    warnings=_parse_warnings(pages) + mapped.warnings,
                )
            )
        batch.records = deduplicate(batch.records)
        return batch

    def fetch_season(
        self,
        year: int,
        round_: int | None = None,
        *,
        sessions: Iterable[SessionType] = (
            SessionType.QUALIFYING,
            SessionType.SPRINT,
            SessionType.RACE,
        ),
        now: datetime | None = None,
    ) -> AdapterBatch:
        """Schedule, results and standings for a season (or one round), de-duplicated."""
        batch = self.fetch_schedule(year, round_, now=now)
        for session_type in sessions:
            batch.extend(self.fetch_results(year, session_type, round_))
        batch.extend(self.fetch_standings(year, round_))
        batch.records = deduplicate(batch.records)
        return batch
