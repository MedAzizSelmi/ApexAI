"""Persist an AdapterBatch: raw sources, identities, canonical rows, coverage.

Guarantees:
- **Idempotent (APEX-017):** ingesting the same batch twice creates and changes nothing.
- **Traceable (APEX-016):** every row points at its provider and its exact source record.
- **Honest updates:** a row counts as *updated* only if its data actually changed.
- **No silent overwrites across providers:** a row owned by another provider is left
  untouched (cross-provider conflict detection is APEX-019).

The pipeline never commits; the caller owns the transaction (see `jobs.py`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import CoverageStatus, Dataset, EntityType
from apex_core.domain.f1.schemas import (
    CircuitRecord,
    ConstructorRecord,
    DriverRecord,
    MeetingRecord,
    ProvenancedRecord,
    SeasonRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
    SourceRef,
)
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models import (
    Circuit,
    Constructor,
    Driver,
    F1Session,
    Meeting,
    Season,
    SessionDataCoverage,
    SessionEntry,
    SessionResult,
    SourceRecord,
)
from apex_core.infrastructure.providers.base import AdapterBatch
from apex_core.ingestion.identity import IdentityResolver
from apex_core.ingestion.report import IngestionReport, Outcome
from apex_core.ingestion.slugs import slugify, unique_slug


class MissingReferenceError(LookupError):
    """A record points at an entity that is neither in this batch nor in the database."""


class IngestionPipeline:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.ids = IdentityResolver(db)
        self._source_ids: dict[tuple[int, str, str], int] = {}
        self._latest_source: dict[tuple[int, str], int] = {}
        self._slugs: dict[type[Base], set[str]] = {}
        self._entries: dict[int, dict[int, SessionEntry]] = {}
        self._results: dict[int, dict[int, SessionResult]] = {}
        self._sessions_with_results: set[int] = set()

        self._handlers: list[tuple[type[ProvenancedRecord], str, Callable[[Any], Outcome]]] = [
            (SeasonRecord, "season", self._season),
            (CircuitRecord, "circuit", self._circuit),
            (DriverRecord, "driver", self._driver),
            (ConstructorRecord, "constructor", self._constructor),
            (MeetingRecord, "meeting", self._meeting),
            (SessionRecord, "session", self._session),
            (SessionEntryRecord, "session_entry", self._entry),
            (SessionResultRecord, "session_result", self._result),
        ]

    # ------------------------------------------------------------------ entry point

    def ingest(self, batch: AdapterBatch) -> IngestionReport:
        report = IngestionReport(warnings=list(batch.warnings))
        provider_id = self.ids.provider_id(batch.provider)
        self._store_sources(batch, provider_id, report)

        by_type: dict[type, list[ProvenancedRecord]] = defaultdict(list)
        for record in batch.records:
            by_type[type(record)].append(record)

        for record_type, name, handler in self._handlers:
            for record in by_type.pop(record_type, []):
                try:
                    report.count(name, handler(record))
                except MissingReferenceError as exc:
                    report.count(name, Outcome.SKIPPED)
                    report.warnings.append(f"{name} skipped: {exc}")

        for record_type, records in by_type.items():
            report.warnings.append(
                f"{len(records)} {record_type.__name__} not persisted: no handler yet"
            )

        self._update_coverage(provider_id)
        self.db.flush()
        return report

    # ------------------------------------------------------------------ sources

    def _store_sources(
        self, batch: AdapterBatch, provider_id: int, report: IngestionReport
    ) -> None:
        for raw in batch.responses:
            key = (provider_id, raw.request_fingerprint, raw.content_hash)
            inserted = self.db.scalar(
                insert(SourceRecord)
                .values(
                    provider_id=provider_id,
                    endpoint=raw.endpoint,
                    request_params=raw.params,
                    request_fingerprint=raw.request_fingerprint,
                    payload=raw.payload,
                    content_hash=raw.content_hash,
                    fetched_at=raw.fetched_at,
                )
                .on_conflict_do_nothing()
                .returning(SourceRecord.id)
            )
            if inserted is not None:
                report.source_records_new += 1
                source_id = inserted
            else:
                report.source_records_seen += 1
                source_id = self.db.scalar(
                    select(SourceRecord.id).where(
                        SourceRecord.provider_id == provider_id,
                        SourceRecord.request_fingerprint == raw.request_fingerprint,
                        SourceRecord.content_hash == raw.content_hash,
                    )
                )
            self._source_ids[key] = source_id
            self._latest_source[(provider_id, raw.request_fingerprint)] = source_id

    # ------------------------------------------------------------------ shared helpers

    def _provenance(self, record: ProvenancedRecord) -> dict[str, Any]:
        prov = record.provenance
        provider_id = self.ids.provider_id(prov.provider)
        source_id = (
            self._latest_source.get((provider_id, prov.source_fingerprint))
            if prov.source_fingerprint
            else None
        )
        return {
            "source_provider_id": provider_id,
            "source_record_id": source_id,
            "license_class": prov.license_class,
            "quality_status": prov.quality_status,
        }

    @staticmethod
    def _apply(obj: Base, values: dict[str, Any]) -> Outcome:
        """Update `obj` only if its data changed. Returns the outcome."""
        if obj.source_provider_id != values["source_provider_id"]:  # type: ignore[attr-defined]
            return Outcome.UNCHANGED  # owned by another provider; see module docstring
        data_keys = [k for k in values if k != "source_record_id"]
        if all(getattr(obj, k) == values[k] for k in data_keys):
            return Outcome.UNCHANGED
        for key, value in values.items():
            setattr(obj, key, value)
        return Outcome.UPDATED

    def _taken_slugs(self, model: type[Base]) -> set[str]:
        if model not in self._slugs:
            self._slugs[model] = set(self.db.scalars(select(model.slug)))  # type: ignore[attr-defined]
        return self._slugs[model]

    def _create(self, model: type[Base], values: dict[str, Any], slug_base: str | None) -> Base:
        if slug_base is not None:
            values = values | {"slug": unique_slug(slug_base, self._taken_slugs(model))}
        obj = model(**values)
        self.db.add(obj)
        self.db.flush()  # assigns the ID
        return obj

    def _upsert_entity(
        self,
        model: type[Base],
        entity_type: EntityType,
        ref: SourceRef,
        values: dict[str, Any],
        *,
        slug_base: str | None = None,
        natural: Callable[[], Base | None] | None = None,
    ) -> tuple[Base, Outcome]:
        entity_id = self.ids.resolve(entity_type, ref)
        obj = self.db.get(model, entity_id) if entity_id is not None else None
        if obj is None and natural is not None:
            obj = natural()
        if obj is None:
            obj = self._create(model, values, slug_base)
            outcome = Outcome.CREATED
        else:
            outcome = self._apply(obj, values)
        self.ids.link(entity_type, ref, obj.id)  # type: ignore[attr-defined]
        return obj, outcome

    def _require(self, entity_type: EntityType, ref: SourceRef) -> int:
        entity_id = self.ids.resolve(entity_type, ref)
        if entity_id is None:
            raise MissingReferenceError(f"unknown {entity_type} {ref.provider}:{ref.external_id}")
        return entity_id

    # ------------------------------------------------------------------ reference entities

    def _season(self, rec: SeasonRecord) -> Outcome:
        values = {"year": rec.year, **self._provenance(rec)}
        natural = lambda: self.db.scalars(select(Season).where(Season.year == rec.year)).first()  # noqa: E731
        return self._upsert_entity(Season, EntityType.SEASON, rec.source, values, natural=natural)[
            1
        ]

    def _circuit(self, rec: CircuitRecord) -> Outcome:
        values = {
            "name": rec.name,
            "locality": rec.locality,
            "country": rec.country,
            "country_code": rec.country_code,
            "latitude": rec.latitude,
            "longitude": rec.longitude,
            "timezone": rec.timezone,
            **self._provenance(rec),
        }
        return self._upsert_entity(
            Circuit, EntityType.CIRCUIT, rec.source, values, slug_base=slugify(rec.name)
        )[1]

    def _driver(self, rec: DriverRecord) -> Outcome:
        values = {
            "given_name": rec.given_name,
            "family_name": rec.family_name,
            "full_name": rec.full_name,
            "code": rec.code,
            "date_of_birth": rec.date_of_birth,
            "nationality": rec.nationality,
            "country_code": rec.country_code,
            "permanent_number": rec.permanent_number,
            **self._provenance(rec),
        }
        return self._upsert_entity(
            Driver, EntityType.DRIVER, rec.source, values, slug_base=slugify(rec.full_name)
        )[1]

    def _constructor(self, rec: ConstructorRecord) -> Outcome:
        values = {"name": rec.name, "nationality": rec.nationality, **self._provenance(rec)}
        return self._upsert_entity(
            Constructor, EntityType.CONSTRUCTOR, rec.source, values, slug_base=slugify(rec.name)
        )[1]

    # ------------------------------------------------------------------ event structure

    def _meeting(self, rec: MeetingRecord) -> Outcome:
        season_id = self.db.scalar(select(Season.id).where(Season.year == rec.season))
        if season_id is None:
            raise MissingReferenceError(f"season {rec.season} for meeting {rec.name!r}")
        values = {
            "season_id": season_id,
            "round": rec.round,
            "name": rec.name,
            "official_name": rec.official_name,
            "circuit_id": self._require(EntityType.CIRCUIT, rec.circuit),
            "format": rec.format,
            "start_date": rec.start_date,
            "end_date": rec.end_date,
            **self._provenance(rec),
        }

        def natural() -> Meeting | None:
            if rec.round is None:
                return None
            return self.db.scalars(
                select(Meeting).where(Meeting.season_id == season_id, Meeting.round == rec.round)
            ).first()

        return self._upsert_entity(
            Meeting,
            EntityType.MEETING,
            rec.source,
            values,
            slug_base=f"{rec.season}-{slugify(rec.name)}",
            natural=natural,
        )[1]

    def _session(self, rec: SessionRecord) -> Outcome:
        meeting_id = self._require(EntityType.MEETING, rec.meeting)
        values = {
            "meeting_id": meeting_id,
            "type": rec.type,
            "name": rec.name,
            "status": rec.status,
            "scheduled_start_at": rec.scheduled_start_at,
            "start_at": rec.start_at,
            "end_at": rec.end_at,
            **self._provenance(rec),
        }
        natural = lambda: self.db.scalars(  # noqa: E731
            select(F1Session).where(F1Session.meeting_id == meeting_id, F1Session.type == rec.type)
        ).first()
        return self._upsert_entity(
            F1Session, EntityType.SESSION, rec.source, values, natural=natural
        )[1]

    # ------------------------------------------------------------------ per-session data

    def _entries_for(self, session_id: int) -> dict[int, SessionEntry]:
        if session_id not in self._entries:
            rows = self.db.scalars(
                select(SessionEntry).where(SessionEntry.session_id == session_id)
            )
            self._entries[session_id] = {e.driver_id: e for e in rows}
        return self._entries[session_id]

    def _results_for(self, session_id: int) -> dict[int, SessionResult]:
        if session_id not in self._results:
            rows = self.db.scalars(
                select(SessionResult)
                .join(SessionEntry, SessionResult.entry_id == SessionEntry.id)
                .where(SessionEntry.session_id == session_id)
            )
            self._results[session_id] = {r.entry_id: r for r in rows}
        return self._results[session_id]

    def _entry(self, rec: SessionEntryRecord) -> Outcome:
        session_id = self._require(EntityType.SESSION, rec.session)
        driver_id = self._require(EntityType.DRIVER, rec.driver)
        values = {
            "session_id": session_id,
            "driver_id": driver_id,
            "constructor_id": self._require(EntityType.CONSTRUCTOR, rec.constructor),
            "car_number": rec.car_number,
            "team_display_name": rec.team_display_name,
            "team_colour": rec.team_colour,
            **self._provenance(rec),
        }
        entries = self._entries_for(session_id)
        if driver_id in entries:
            return self._apply(entries[driver_id], values)
        entries[driver_id] = self._create(SessionEntry, values, slug_base=None)  # type: ignore[assignment]
        return Outcome.CREATED

    def _result(self, rec: SessionResultRecord) -> Outcome:
        session_id = self._require(EntityType.SESSION, rec.session)
        driver_id = self._require(EntityType.DRIVER, rec.driver)
        entry = self._entries_for(session_id).get(driver_id)
        if entry is None:
            raise MissingReferenceError(
                f"no entry for {rec.driver.external_id} in session {rec.session.external_id}"
            )
        values = {
            "entry_id": entry.id,
            "position": rec.position,
            "position_text": rec.position_text,
            "classification": rec.classification,
            "status_detail": rec.status_detail,
            "grid_position": rec.grid_position,
            "laps_completed": rec.laps_completed,
            "total_time_ms": rec.total_time_ms,
            "gap_to_leader_ms": rec.gap_to_leader_ms,
            "points": rec.points,
            "q1_ms": rec.q1_ms,
            "q2_ms": rec.q2_ms,
            "q3_ms": rec.q3_ms,
            **self._provenance(rec),
        }
        self._sessions_with_results.add(session_id)
        results = self._results_for(session_id)
        if entry.id in results:
            return self._apply(results[entry.id], values)
        results[entry.id] = self._create(SessionResult, values, slug_base=None)  # type: ignore[assignment]
        return Outcome.CREATED

    # ------------------------------------------------------------------ coverage

    def _update_coverage(self, provider_id: int) -> None:
        """Record which sessions now have results (data-model.md, D7)."""
        if not self._sessions_with_results:
            return
        self.db.flush()
        counts = dict(
            self.db.execute(
                select(SessionEntry.session_id, func.count(SessionResult.id))
                .join(SessionResult, SessionResult.entry_id == SessionEntry.id)
                .where(SessionEntry.session_id.in_(self._sessions_with_results))
                .group_by(SessionEntry.session_id)
            ).all()
        )
        now = datetime.now(UTC)
        for session_id, count in counts.items():
            statement = insert(SessionDataCoverage).values(
                session_id=session_id,
                dataset=Dataset.RESULTS,
                status=CoverageStatus.AVAILABLE,
                provider_id=provider_id,
                record_count=count,
                checked_at=now,
            )
            self.db.execute(
                statement.on_conflict_do_update(
                    index_elements=["session_id", "dataset"],
                    set_={
                        "status": statement.excluded.status,
                        "provider_id": statement.excluded.provider_id,
                        "record_count": statement.excluded.record_count,
                        "checked_at": statement.excluded.checked_at,
                        "updated_at": now,
                    },
                )
            )
