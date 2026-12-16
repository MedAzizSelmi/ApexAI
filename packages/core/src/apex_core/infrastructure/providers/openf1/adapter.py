"""High-level OpenF1 adapter: calendar plus per-session timing data."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime

from apex_core.domain.f1.enums import SessionStatus, SessionType
from apex_core.infrastructure.providers.base import AdapterBatch
from apex_core.infrastructure.providers.jolpica.mapper import deduplicate
from apex_core.infrastructure.providers.openf1.client import OpenF1Client
from apex_core.infrastructure.providers.openf1.mapper import (
    PROVIDER,
    CalendarSession,
    map_calendar,
    map_session_data,
)

logger = logging.getLogger(__name__)

SESSION_ENDPOINTS = ("drivers", "laps", "stints", "pit", "race_control", "weather")


class OpenF1Adapter:
    """Fetches OpenF1 data and returns canonical records plus coverage observations.

    Budget: 2 requests for the calendar, then 6 per session. A race-only season is
    about 150 requests, roughly 5-6 minutes at the free tier's 30 requests/minute.
    """

    provider = PROVIDER

    def __init__(self, client: OpenF1Client) -> None:
        self._client = client

    def fetch_calendar(
        self, year: int, *, now: datetime | None = None
    ) -> tuple[AdapterBatch, list[CalendarSession]]:
        meetings = self._client.fetch("meetings", year=year)
        sessions = self._client.fetch("sessions", year=year)
        mapped = map_calendar(meetings, sessions, now=now or datetime.now(UTC))
        batch = AdapterBatch(
            provider=PROVIDER,
            responses=[meetings, sessions],
            records=mapped.records,
            warnings=mapped.warnings,
        )
        return batch, mapped.sessions

    def fetch_session(self, selected: CalendarSession) -> AdapterBatch:
        key = selected.session.session_key
        payloads = {name: self._client.fetch(name, session_key=key) for name in SESSION_ENDPOINTS}
        mapped = map_session_data(selected.session, payloads)
        return AdapterBatch(
            provider=PROVIDER,
            responses=list(payloads.values()),
            records=mapped.records,
            warnings=mapped.warnings,
            coverage=mapped.coverage,
        )

    def fetch_season(
        self,
        year: int,
        round_: int | None = None,
        *,
        sessions: Iterable[SessionType] = (SessionType.RACE,),
        now: datetime | None = None,
    ) -> AdapterBatch:
        """Calendar plus timing data for completed sessions of the requested types."""
        wanted = set(sessions)
        batch, calendar = self.fetch_calendar(year, now=now)
        selected_sessions = [
            s
            for s in calendar
            if s.session_type in wanted
            and (round_ is None or s.round == round_)
            and s.status is SessionStatus.COMPLETED
        ]
        total = len(selected_sessions)
        for number, selected in enumerate(selected_sessions, start=1):
            batch.extend(self.fetch_session(selected))
            logger.info(
                "openf1 %s: session %d/%d fetched (round %d %s, ~%d/%d requests)",
                year, number, total, selected.round, selected.session_type.value,
                2 + 6 * number, 2 + 6 * total,
            )  # fmt: skip
        batch.records = deduplicate(batch.records)
        return batch
