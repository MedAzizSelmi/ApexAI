"""Persist an AdapterBatch: raw sources, identities, canonical rows, coverage.

Guarantees:
- **Idempotent (APEX-017):** ingesting the same batch twice creates and changes nothing.
- **Traceable (APEX-016):** every row points at its provider and its exact source record.
- **Honest updates:** a row counts as *updated* only if its data actually changed.
- **Cross-provider identity (APEX-012):** before writing, provider identifiers are linked
  to existing entities using explicit rules (`identity_rules.py`); ambiguity is *held*.
- **Enrich, never overwrite:** a row owned by another provider only has its *empty* fields
  filled (e.g. OpenF1 adds team colours to Jolpica entries). Disagreements between
  providers are detected separately (APEX-019).

The pipeline never commits; the caller owns the transaction (see `jobs.py`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, literal_column, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import CoverageStatus, Dataset, EntityType
from apex_core.domain.f1.schemas import (
    CircuitRecord,
    ConstructorRecord,
    ConstructorStandingRecord,
    DriverRecord,
    DriverStandingRecord,
    LapRecord,
    MeetingRecord,
    PitStopRecord,
    ProvenancedRecord,
    RaceControlRecord,
    SeasonRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
    SourceRef,
    StintRecord,
    WeatherRecord,
)
from apex_core.infrastructure.database.base import Base
from apex_core.infrastructure.database.models import (
    Circuit,
    Constructor,
    ConstructorStanding,
    Driver,
    DriverStanding,
    ExternalId,
    F1Session,
    Lap,
    Meeting,
    PitStop,
    RaceControlMessage,
    Season,
    SessionDataCoverage,
    SessionEntry,
    SessionResult,
    SourceRecord,
    Stint,
    WeatherSample,
)
from apex_core.infrastructure.providers.base import AdapterBatch, CoverageObservation
from apex_core.ingestion.identity import IdentityResolver
from apex_core.ingestion.identity_rules import (
    Decision,
    DriverCandidate,
    Match,
    dates_agree,
    match_constructor,
    match_driver_by_name,
    match_driver_by_number,
    same_name,
)
from apex_core.ingestion.report import IngestionReport, Outcome
from apex_core.ingestion.slugs import slugify, unique_slug

_PROVENANCE_KEYS = {"source_provider_id", "source_record_id", "license_class", "quality_status"}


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
        self._held: set[tuple[EntityType, SourceRef]] = set()
        self._unidentified: dict[tuple[str, int], list] = {}

        self._handlers: list[tuple[type[ProvenancedRecord], str, Callable[[Any], Outcome]]] = [
            (SeasonRecord, "season", self._season),
            (CircuitRecord, "circuit", self._circuit),
            (DriverRecord, "driver", self._driver),
            (ConstructorRecord, "constructor", self._constructor),
            (MeetingRecord, "meeting", self._meeting),
            (SessionRecord, "session", self._session),
            (SessionEntryRecord, "session_entry", self._entry),
            (SessionResultRecord, "session_result", self._result),
            (DriverStandingRecord, "driver_standing", self._driver_standing),
            (ConstructorStandingRecord, "constructor_standing", self._constructor_standing),
        ]

    # ------------------------------------------------------------------ entry point

    def ingest(self, batch: AdapterBatch) -> IngestionReport:
        report = IngestionReport(warnings=list(batch.warnings))
        provider_id = self.ids.provider_id(batch.provider)
        self._store_sources(batch, provider_id, report)
        self._prelink(batch.records, provider_id, report)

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

        self._timing(by_type, report)

        for record_type, records in by_type.items():
            report.warnings.append(
                f"{len(records)} {record_type.__name__} not persisted: no handler yet"
            )

        self._update_coverage(provider_id)
        self._observe_coverage(batch.coverage, report)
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
        """Update `obj` only if its data changed. Returns the outcome.

        A row owned by another provider is only *enriched*: empty fields get filled,
        existing values are never overwritten.
        """
        if obj.source_provider_id != values["source_provider_id"]:  # type: ignore[attr-defined]
            filled = False
            for key, value in values.items():
                if key in _PROVENANCE_KEYS or value is None:
                    continue
                if getattr(obj, key) is None:
                    setattr(obj, key, value)
                    filled = True
            return Outcome.UPDATED if filled else Outcome.UNCHANGED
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
        if (entity_type, ref) in self._held:
            raise MissingReferenceError(
                f"{entity_type} {ref.provider}:{ref.external_id} is held for review"
            )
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
        if (entity_type, ref) in self._held:
            raise MissingReferenceError(
                f"{entity_type} {ref.provider}:{ref.external_id} is held for review"
            )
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

    # ------------------------------------------------------------------ standings

    def _standing(
        self,
        model: type[DriverStanding] | type[ConstructorStanding],
        column: str,
        rec: DriverStandingRecord | ConstructorStandingRecord,
        subject_id: int,
    ) -> Outcome:
        meeting_id = self._require(EntityType.MEETING, rec.after_meeting)
        season_id = self.db.scalar(select(Meeting.season_id).where(Meeting.id == meeting_id))
        values = {
            "season_id": season_id,
            "after_meeting_id": meeting_id,
            column: subject_id,
            "position": rec.position,
            "points": rec.points,
            "wins": rec.wins,
            **self._provenance(rec),
        }
        existing = self.db.scalar(
            select(model).where(
                model.after_meeting_id == meeting_id, getattr(model, column) == subject_id
            )
        )
        if existing is not None:
            return self._apply(existing, values)
        self._create(model, values, slug_base=None)
        return Outcome.CREATED

    def _driver_standing(self, rec: DriverStandingRecord) -> Outcome:
        driver_id = self._require(EntityType.DRIVER, rec.driver)
        return self._standing(DriverStanding, "driver_id", rec, driver_id)

    def _constructor_standing(self, rec: ConstructorStandingRecord) -> Outcome:
        constructor_id = self._require(EntityType.CONSTRUCTOR, rec.constructor)
        return self._standing(ConstructorStanding, "constructor_id", rec, constructor_id)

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

    # ------------------------------------------------------------------ identity stage

    def _hold(
        self, entity_type: EntityType, ref: SourceRef, reason: str, report: IngestionReport
    ) -> None:
        self._held.add((entity_type, ref))
        report.identity[f"{entity_type}:held"] += 1
        report.warnings.append(f"identity held for review: {reason}")

    def _linked(
        self, entity_type: EntityType, ref: SourceRef, entity_id: int, report: IngestionReport
    ) -> None:
        self.ids.link(entity_type, ref, entity_id)
        report.identity[f"{entity_type}:linked"] += 1

    def _prelink(
        self, records: list[ProvenancedRecord], provider_id: int, report: IngestionReport
    ) -> None:
        """Link this provider's identifiers to entities other providers already created.

        Order matters: meetings -> sessions -> drivers -> constructors, because each
        step uses the links made by the previous one.
        """
        for rec in records:
            if isinstance(rec, MeetingRecord):
                self._prelink_meeting(rec, report)
        for rec in records:
            if isinstance(rec, SessionRecord):
                self._prelink_session(rec, report)
        for rec in records:
            if isinstance(rec, DriverRecord):
                self._prelink_driver(rec, provider_id, report)
        entries = [r for r in records if isinstance(r, SessionEntryRecord)]
        for rec in records:
            if isinstance(rec, ConstructorRecord):
                self._prelink_constructor(rec, entries, provider_id, report)

    def _prelink_meeting(self, rec: MeetingRecord, report: IngestionReport) -> None:
        if rec.round is None or self.ids.resolve(EntityType.MEETING, rec.source) is not None:
            return
        existing = self.db.scalars(
            select(Meeting)
            .join(Season, Meeting.season_id == Season.id)
            .where(Season.year == rec.season, Meeting.round == rec.round)
        ).first()
        if existing is None:
            return
        if not dates_agree(existing.start_date, existing.end_date, rec.start_date, rec.end_date):
            self._hold(
                EntityType.MEETING,
                rec.source,
                f"{rec.provenance.provider} meeting {rec.name!r} (round {rec.round}, "
                f"ends {rec.end_date}) vs existing {existing.name!r} (ends {existing.end_date}): "
                "dates disagree",
                report,
            )
            if self.ids.resolve(EntityType.CIRCUIT, rec.circuit) is None:
                self._held.add((EntityType.CIRCUIT, rec.circuit))
            return
        self._linked(EntityType.MEETING, rec.source, existing.id, report)
        if self.ids.resolve(EntityType.CIRCUIT, rec.circuit) is None:
            self._linked(EntityType.CIRCUIT, rec.circuit, existing.circuit_id, report)

    def _prelink_session(self, rec: SessionRecord, report: IngestionReport) -> None:
        if self.ids.resolve(EntityType.SESSION, rec.source) is not None:
            return
        meeting_id = self.ids.resolve(EntityType.MEETING, rec.meeting)
        if meeting_id is None:
            return
        existing_id = self.db.scalar(
            select(F1Session.id).where(
                F1Session.meeting_id == meeting_id, F1Session.type == rec.type
            )
        )
        if existing_id is not None:
            self._linked(EntityType.SESSION, rec.source, existing_id, report)

    def _season_scope(self, ref: SourceRef) -> int | None:
        if ref.scope.startswith("season:"):
            try:
                return int(ref.scope.split(":", 1)[1])
            except ValueError:
                return None
        return None

    def _unidentified_drivers(self, provider_id: int) -> list[DriverCandidate]:
        """Drivers this provider has never identified (candidates for a name match)."""
        key = ("driver", provider_id)
        if key not in self._unidentified:
            known = select(ExternalId.entity_id).where(
                ExternalId.provider_id == provider_id,
                ExternalId.entity_type == EntityType.DRIVER,
            )
            rows = self.db.execute(
                select(Driver.id, Driver.code, Driver.given_name, Driver.family_name).where(
                    Driver.id.not_in(known)
                )
            )
            self._unidentified[key] = [DriverCandidate(*row) for row in rows]
        return self._unidentified[key]

    def _prelink_driver(self, rec: DriverRecord, provider_id: int, report: IngestionReport) -> None:
        if self.ids.resolve(EntityType.DRIVER, rec.source) is not None:
            return
        year = self._season_scope(rec.source)
        match = Match(Decision.NEW)
        if year is not None and rec.source.external_id.isdigit():
            rows = self.db.execute(
                select(Driver.id, Driver.code, Driver.given_name, Driver.family_name)
                .join(SessionEntry, SessionEntry.driver_id == Driver.id)
                .join(F1Session, SessionEntry.session_id == F1Session.id)
                .join(Meeting, F1Session.meeting_id == Meeting.id)
                .join(Season, Meeting.season_id == Season.id)
                .where(
                    Season.year == year,
                    SessionEntry.car_number == int(rec.source.external_id),
                    SessionEntry.source_provider_id != provider_id,
                )
                .distinct()
            )
            candidates = [DriverCandidate(*row) for row in rows]
            match = match_driver_by_number(candidates, code=rec.code, family_name=rec.family_name)
        if match.decision is Decision.NEW:
            match = match_driver_by_name(
                self._unidentified_drivers(provider_id),
                given_name=rec.given_name,
                family_name=rec.family_name,
            )

        label = f"{rec.provenance.provider} driver {rec.source.external_id} ({rec.full_name})"
        if match.decision is Decision.LINK:
            self._linked(EntityType.DRIVER, rec.source, match.entity_id, report)
        elif match.decision is Decision.HOLD:
            self._hold(EntityType.DRIVER, rec.source, f"{label}: {match.reason}", report)
        else:
            report.identity["driver:new"] += 1

    def _prelink_constructor(
        self,
        rec: ConstructorRecord,
        entries: list[SessionEntryRecord],
        provider_id: int,
        report: IngestionReport,
    ) -> None:
        if self.ids.resolve(EntityType.CONSTRUCTOR, rec.source) is not None:
            return
        label = f"{rec.provenance.provider} team {rec.name!r}"
        team_entries = [e for e in entries if e.constructor == rec.source]

        # (driver, session) pairs this provider lists under this team, resolved.
        pairs: set[tuple[int, int]] = set()
        for entry in team_entries:
            driver_id = self.ids.resolve(EntityType.DRIVER, entry.driver)
            session_id = self.ids.resolve(EntityType.SESSION, entry.session)
            if driver_id is not None and session_id is not None:
                pairs.add((driver_id, session_id))

        # 1) Per (driver, meeting): which team did *this* driver race for at *this* weekend?
        if pairs:
            meeting_of = dict(
                self.db.execute(
                    select(F1Session.id, F1Session.meeting_id).where(
                        F1Session.id.in_({s for _, s in pairs})
                    )
                ).all()
            )
            driver_meetings = {(d, meeting_of[s]) for d, s in pairs if s in meeting_of}
            votes = [
                constructor_id
                for meeting_id, driver_id, constructor_id in self.db.execute(
                    select(
                        F1Session.meeting_id, SessionEntry.driver_id, SessionEntry.constructor_id
                    )
                    .join(F1Session, SessionEntry.session_id == F1Session.id)
                    .where(
                        tuple_(SessionEntry.driver_id, F1Session.meeting_id).in_(driver_meetings),
                        SessionEntry.source_provider_id != provider_id,
                    )
                    .distinct()
                )
            ]
            match = match_constructor(votes)
            if match.decision is Decision.LINK:
                self._linked(EntityType.CONSTRUCTOR, rec.source, match.entity_id, report)
                return
            if match.decision is Decision.HOLD:
                self._hold(EntityType.CONSTRUCTOR, rec.source, f"{label}: {match.reason}", report)
                return

        # 2) No meeting-level evidence (e.g. a practice-only weekend): the season, but only
        #    if it's unambiguous. Swapped drivers make it ambiguous: then fall through.
        year = self._season_scope(rec.source)
        driver_ids = {d for d, _ in pairs}
        if year is not None and driver_ids:
            season_teams = set(
                self.db.scalars(
                    select(SessionEntry.constructor_id)
                    .join(F1Session, SessionEntry.session_id == F1Session.id)
                    .join(Meeting, F1Session.meeting_id == Meeting.id)
                    .join(Season, Meeting.season_id == Season.id)
                    .where(
                        Season.year == year,
                        SessionEntry.driver_id.in_(driver_ids),
                        SessionEntry.source_provider_id != provider_id,
                    )
                    .distinct()
                )
            )
            if len(season_teams) == 1:
                self._linked(EntityType.CONSTRUCTOR, rec.source, season_teams.pop(), report)
                return

        # 3) Same name, as a last resort.
        named = [
            c_id
            for c_id, name in self.db.execute(select(Constructor.id, Constructor.name))
            if same_name(name, rec.name)
        ]
        if len(named) == 1:
            self._linked(EntityType.CONSTRUCTOR, rec.source, named[0], report)
        else:
            report.identity["constructor:new"] += 1

    # ------------------------------------------------------------------ timing data

    def _entry_id(self, session: SourceRef, driver: SourceRef) -> int:
        session_id = self._require(EntityType.SESSION, session)
        driver_id = self._require(EntityType.DRIVER, driver)
        entry = self._entries_for(session_id).get(driver_id)
        if entry is None:
            raise MissingReferenceError(
                f"no entry for driver {driver.external_id} in session {session.external_id}"
            )
        return entry.id

    def _lap_row(self, rec: LapRecord) -> dict[str, Any]:
        return {
            "entry_id": self._entry_id(rec.session, rec.driver),
            "lap_number": rec.lap_number,
            "lap_time_ms": rec.lap_time_ms,
            "sector_1_ms": rec.sector_1_ms,
            "sector_2_ms": rec.sector_2_ms,
            "sector_3_ms": rec.sector_3_ms,
            "started_at": rec.started_at,
            "is_pit_in_lap": rec.is_pit_in_lap,
            "is_pit_out_lap": rec.is_pit_out_lap,
            "is_deleted": rec.is_deleted,
            "speed_i1_kph": rec.speed_i1_kph,
            "speed_i2_kph": rec.speed_i2_kph,
            "speed_trap_kph": rec.speed_trap_kph,
            **self._provenance(rec),
        }

    def _stint_row(self, rec: StintRecord) -> dict[str, Any]:
        return {
            "entry_id": self._entry_id(rec.session, rec.driver),
            "stint_number": rec.stint_number,
            "compound": rec.compound,
            "lap_start": rec.lap_start,
            "lap_end": rec.lap_end,
            "tyre_age_at_start": rec.tyre_age_at_start,
            **self._provenance(rec),
        }

    def _pit_row(self, rec: PitStopRecord) -> dict[str, Any]:
        return {
            "entry_id": self._entry_id(rec.session, rec.driver),
            "stop_number": rec.stop_number,
            "lap": rec.lap,
            "started_at": rec.started_at,
            "pit_lane_duration_ms": rec.pit_lane_duration_ms,
            "stationary_duration_ms": rec.stationary_duration_ms,
            **self._provenance(rec),
        }

    def _race_control_row(self, rec: RaceControlRecord) -> dict[str, Any]:
        entry_id = None
        if rec.driver is not None:
            try:
                entry_id = self._entry_id(rec.session, rec.driver)
            except MissingReferenceError:
                entry_id = None  # the message still matters without the link
        return {
            "session_id": self._require(EntityType.SESSION, rec.session),
            "occurred_at": rec.occurred_at,
            "message": rec.message,
            "lap": rec.lap,
            "category": rec.category,
            "flag": rec.flag,
            "scope": rec.scope,
            "sector": rec.sector,
            "entry_id": entry_id,
            **self._provenance(rec),
        }

    def _weather_row(self, rec: WeatherRecord) -> dict[str, Any]:
        return {
            "session_id": self._require(EntityType.SESSION, rec.session),
            "sampled_at": rec.sampled_at,
            "air_temp_c": rec.air_temp_c,
            "track_temp_c": rec.track_temp_c,
            "humidity_pct": rec.humidity_pct,
            "pressure_mbar": rec.pressure_mbar,
            "rainfall": rec.rainfall,
            "wind_speed_ms": rec.wind_speed_ms,
            "wind_direction_deg": rec.wind_direction_deg,
            **self._provenance(rec),
        }

    def _timing(
        self, by_type: dict[type, list[ProvenancedRecord]], report: IngestionReport
    ) -> None:
        """High-volume tables: one set-based upsert per table instead of one query per row."""
        plan = [
            (LapRecord, "lap", Lap, ["entry_id", "lap_number"], self._lap_row),
            (StintRecord, "stint", Stint, ["entry_id", "stint_number"], self._stint_row),
            (PitStopRecord, "pit_stop", PitStop, ["entry_id", "stop_number"], self._pit_row),
            (
                RaceControlRecord,
                "race_control_message",
                RaceControlMessage,
                ["session_id", "occurred_at", "message"],
                self._race_control_row,
            ),
            (
                WeatherRecord,
                "weather_sample",
                WeatherSample,
                ["session_id", "sampled_at"],
                self._weather_row,
            ),
        ]
        for record_type, name, model, keys, to_row in plan:
            rows: list[dict[str, Any]] = []
            reasons: dict[str, int] = defaultdict(int)
            for rec in by_type.pop(record_type, []):
                try:
                    rows.append(to_row(rec))
                except MissingReferenceError as exc:
                    report.count(name, Outcome.SKIPPED)
                    reasons[str(exc)] += 1
            for reason, n in reasons.items():  # one warning per cause, not per row
                report.warnings.append(f"{n} {name} skipped: {reason}")
            self._bulk_upsert(model, rows, keys, name, report)

    def _bulk_upsert(
        self,
        model: type[Base],
        rows: list[dict[str, Any]],
        keys: list[str],
        name: str,
        report: IngestionReport,
    ) -> None:
        if not rows:
            return
        unique = {tuple(row[k] for k in keys): row for row in rows}
        if len(unique) < len(rows):
            report.warnings.append(f"{len(rows) - len(unique)} duplicate {name} rows; last kept")
        rows = list(unique.values())
        table = model.__table__
        columns = [c for c in rows[0] if c not in keys]
        data_columns = [c for c in columns if c != "source_record_id"]

        created = updated = 0
        for start in range(0, len(rows), 1000):
            statement = insert(table).values(rows[start : start + 1000])
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                index_elements=keys,
                set_={c: excluded[c] for c in columns} | {"updated_at": func.now()},
                # Only same-provider rows, and only when something actually changed.
                where=and_(
                    table.c.source_provider_id == excluded.source_provider_id,
                    or_(*[table.c[c].is_distinct_from(excluded[c]) for c in data_columns]),
                ),
            ).returning(literal_column("(xmax = 0)"))
            flags = self.db.execute(statement).scalars().all()
            created += sum(1 for inserted in flags if inserted)
            updated += sum(1 for inserted in flags if not inserted)

        report.counts[name][Outcome.CREATED.value] += created
        report.counts[name][Outcome.UPDATED.value] += updated
        report.counts[name][Outcome.UNCHANGED.value] += len(rows) - created - updated

    # ------------------------------------------------------------------ coverage observations

    _COVERAGE_COUNTS = {
        Dataset.LAPS: (Lap, "entry"),
        Dataset.STINTS: (Stint, "entry"),
        Dataset.PIT_STOPS: (PitStop, "entry"),
        Dataset.RACE_CONTROL: (RaceControlMessage, "session"),
        Dataset.WEATHER: (WeatherSample, "session"),
    }

    def _stored_count(self, dataset: Dataset, session_id: int) -> int | None:
        if dataset not in self._COVERAGE_COUNTS:
            return None
        model, via = self._COVERAGE_COUNTS[dataset]
        query = select(func.count()).select_from(model)
        if via == "entry":
            query = query.join(SessionEntry, model.entry_id == SessionEntry.id).where(  # type: ignore[attr-defined]
                SessionEntry.session_id == session_id
            )
        else:
            query = query.where(model.session_id == session_id)  # type: ignore[attr-defined]
        return self.db.scalar(query)

    def _observe_coverage(
        self, observations: list[CoverageObservation], report: IngestionReport
    ) -> None:
        """Record what the adapter asked for and what is now stored, including 'none'."""
        if not observations:
            return
        self.db.flush()
        now = datetime.now(UTC)
        for obs in observations:
            if (EntityType.SESSION, obs.session) in self._held:
                continue
            session_id = self.ids.resolve(EntityType.SESSION, obs.session)
            if session_id is None:
                continue
            stored = self._stored_count(obs.dataset, session_id)
            count = obs.record_count if stored is None else stored
            if count == 0 and not obs.applicable:
                status = CoverageStatus.NOT_APPLICABLE
            elif count == 0:
                status = CoverageStatus.UNAVAILABLE
            elif obs.issues > 0:
                status = CoverageStatus.PARTIAL  # some provider rows were unusable or conflicting
            else:
                status = CoverageStatus.AVAILABLE
            statement = insert(SessionDataCoverage).values(
                session_id=session_id,
                dataset=obs.dataset,
                status=status,
                provider_id=self.ids.provider_id(obs.provider),
                record_count=count,
                checked_at=now,
            )
            existing = SessionDataCoverage.__table__.c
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
                    # Never let "provider B has none" erase "provider A has it".
                    where=~and_(
                        existing.status == CoverageStatus.AVAILABLE.value,
                        statement.excluded.status == CoverageStatus.UNAVAILABLE.value,
                        existing.provider_id.is_distinct_from(statement.excluded.provider_id),
                    ),
                )
            )
