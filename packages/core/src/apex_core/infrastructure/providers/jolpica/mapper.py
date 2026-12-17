"""Map raw Jolpica data to canonical records ("normalize" step).

Pure functions: no I/O, fully deterministic, so every rule here is unit-tested.
Anything that has to be *interpreted* produces a warning instead of passing silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import ROUND_HALF_UP, Decimal

import pycountry
from pydantic import ValidationError

from apex_core.domain.f1.enums import (
    Classification,
    LicenseClass,
    MeetingFormat,
    QualityStatus,
    SessionStatus,
    SessionType,
)
from apex_core.domain.f1.schemas import (
    CircuitRecord,
    ConstructorRecord,
    ConstructorStandingRecord,
    DriverRecord,
    DriverStandingRecord,
    MeetingRecord,
    Provenance,
    ProvenancedRecord,
    SeasonRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
    SourceRef,
)
from apex_core.infrastructure.providers.http import RawResponse
from apex_core.infrastructure.providers.jolpica.schemas import (
    JCircuit,
    JConstructor,
    JDriver,
    JQualifyingResult,
    JRace,
    JResult,
    JSessionTime,
    JStandingsList,
)

PROVIDER = "jolpica"
LICENSE = LicenseClass.NON_COMMERCIAL_TERMS


@dataclass
class MappedRecords:
    records: list[ProvenancedRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- references
# Jolpica identifiers, namespaced so they can never collide with another provider's.


def season_ref(year: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=str(year))


def circuit_ref(circuit_id: str) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=circuit_id)


def meeting_ref(season: int, round_: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=f"{season}/{round_}")


def session_ref(season: int, round_: int, session_type: SessionType) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=f"{season}/{round_}/{session_type.value}")


def driver_ref(driver_id: str) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=driver_id)


def constructor_ref(constructor_id: str) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=constructor_id)


def provenance_for(raw: RawResponse) -> Provenance:
    return Provenance(
        provider=PROVIDER,
        license_class=LICENSE,
        retrieved_at=raw.fetched_at,
        source_fingerprint=raw.request_fingerprint,
    )


# --------------------------------------------------------------------------- small parsers

_LAP_TIME = re.compile(r"^(?:(?:(\d+):)?(\d{1,2}):)?(\d{1,2})(?:\.(\d{1,3}))?$")


def parse_lap_time(text: str | None) -> int | None:
    """'1:20.965' -> 80965 ms. Also accepts '59.123' and '1:23:54.543'."""
    if not text:
        return None
    match = _LAP_TIME.match(text.strip())
    if not match:
        return None
    hours, minutes, seconds, fraction = match.groups()
    millis = int((fraction or "0").ljust(3, "0"))
    total = (int(hours or 0) * 3600 + int(minutes or 0) * 60 + int(seconds)) * 1000 + millis
    return total or None


def parse_session_start(session: JSessionTime | None) -> datetime | None:
    """Combine date + 'HH:MM:SSZ' into an aware UTC datetime. None if the time is unknown."""
    if session is None or not session.time:
        return None
    clock = time.fromisoformat(session.time.replace("Z", "+00:00"))
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=UTC)
    return datetime.combine(session.date, clock).astimezone(UTC)


# Country names as Jolpica writes them -> ISO 3166-1 alpha-3, where pycountry can't guess.
_COUNTRY_ALIASES = {
    "UK": "GBR",
    "USA": "USA",
    "UAE": "ARE",
    "Korea": "KOR",
    "Russia": "RUS",
    "Turkey": "TUR",
    "Vietnam": "VNM",
}


def country_code_for(country: str | None) -> str | None:
    if not country:
        return None
    if country in _COUNTRY_ALIASES:
        return _COUNTRY_ALIASES[country]
    try:
        return pycountry.countries.lookup(country).alpha_3
    except LookupError:
        return None


_ERGAST_CODES = {
    "R": Classification.RETIRED,
    "D": Classification.DISQUALIFIED,
    "E": Classification.EXCLUDED,
    "W": Classification.DID_NOT_START,
    "F": Classification.DID_NOT_QUALIFY,
    "N": Classification.NOT_CLASSIFIED,
}


def classify(position_text: str, status: str | None) -> Classification | None:
    """Ergast positionText + status -> canonical classification. None = unknown code."""
    if position_text.isdigit():
        normalized = (status or "").strip().lower()
        if normalized == "finished":
            return Classification.FINISHED
        if normalized == "lapped" or (normalized.startswith("+") and "lap" in normalized):
            return Classification.LAPPED
        # Classified (covered enough distance) but didn't take the flag, e.g. "Engine".
        return Classification.RETIRED
    return _ERGAST_CODES.get(position_text)


# --------------------------------------------------------------------------- schedule

_SESSION_NAMES = {
    SessionType.PRACTICE_1: "Practice 1",
    SessionType.PRACTICE_2: "Practice 2",
    SessionType.PRACTICE_3: "Practice 3",
    SessionType.QUALIFYING: "Qualifying",
    SessionType.SPRINT: "Sprint",
    SessionType.RACE: "Race",
}


def _session_slots(race: JRace, warnings: list[str]) -> list[tuple[SessionType, str, JSessionTime]]:
    slots: list[tuple[SessionType, str, JSessionTime]] = []
    sprint_quali = race.sprint_shootout or race.sprint_qualifying
    sprint_quali_name = "Sprint Shootout" if race.sprint_shootout else "Sprint Qualifying"
    second_practice_type = SessionType.PRACTICE_2

    # Legacy Ergast data labels the 2023+ sprint qualifying session "SecondPractice".
    # From 2023, a sprint weekend has only one practice session, so a SecondPractice on
    # the sprint's own day is the sprint qualifying, not FP2. (2021-22 sprint weekends
    # really did have FP2 on Saturday, so the rule is limited to 2023 onwards.)
    if (
        sprint_quali is None
        and race.sprint is not None
        and race.second_practice is not None
        and race.season >= 2023
        and race.second_practice.date == race.sprint.date
    ):
        sprint_quali = race.second_practice
        sprint_quali_name = "Sprint Shootout" if race.season == 2023 else "Sprint Qualifying"
        second_practice_type = None
        warnings.append(
            f"{race.season} round {race.round}: legacy 'SecondPractice' label interpreted "
            f"as {sprint_quali_name}"
        )

    for session_type, session_time in (
        (SessionType.PRACTICE_1, race.first_practice),
        (second_practice_type, race.second_practice),
        (SessionType.PRACTICE_3, race.third_practice),
        (SessionType.SPRINT_QUALIFYING, sprint_quali),
        (SessionType.SPRINT, race.sprint),
        (SessionType.QUALIFYING, race.qualifying),
        (SessionType.RACE, JSessionTime(date=race.date, time=race.time)),
    ):
        if session_type is None or session_time is None:
            continue
        name = (
            sprint_quali_name
            if session_type is SessionType.SPRINT_QUALIFYING
            else _SESSION_NAMES[session_type]
        )
        slots.append((session_type, name, session_time))

    slots.sort(key=lambda s: (s[2].date, s[2].time or ""))
    return slots


def _status_for(start: datetime | None, day: date, now: datetime) -> SessionStatus:
    if start is not None:
        return SessionStatus.COMPLETED if start <= now else SessionStatus.SCHEDULED
    return SessionStatus.COMPLETED if day < now.date() else SessionStatus.SCHEDULED


def map_circuit(circuit: JCircuit, prov: Provenance) -> CircuitRecord:
    location = circuit.location
    return CircuitRecord(
        provenance=prov,
        source=circuit_ref(circuit.circuit_id),
        name=circuit.name,
        locality=location.locality if location else None,
        country=location.country if location else None,
        country_code=country_code_for(location.country if location else None),
        latitude=location.lat if location else None,
        longitude=location.long if location else None,
    )


def map_schedule(
    races: list[tuple[JRace, RawResponse]], now: datetime | None = None
) -> MappedRecords:
    """Seasons, circuits, meetings and sessions from a /races response."""
    now = now or datetime.now(UTC)
    out = MappedRecords()
    seen_seasons: set[int] = set()
    seen_circuits: set[str] = set()

    for race, raw in races:
        prov = provenance_for(raw)
        if race.season not in seen_seasons:
            seen_seasons.add(race.season)
            out.records.append(
                SeasonRecord(provenance=prov, source=season_ref(race.season), year=race.season)
            )
        if race.circuit.circuit_id not in seen_circuits:
            seen_circuits.add(race.circuit.circuit_id)
            out.records.append(map_circuit(race.circuit, prov))

        slots = _session_slots(race, out.warnings)
        out.records.append(
            MeetingRecord(
                provenance=prov,
                source=meeting_ref(race.season, race.round),
                season=race.season,
                round=race.round,
                name=race.name,
                circuit=circuit_ref(race.circuit.circuit_id),
                format=MeetingFormat.SPRINT if race.sprint else MeetingFormat.CONVENTIONAL,
                start_date=min(s[2].date for s in slots),
                end_date=race.date,
            )
        )
        for session_type, name, session_time in slots:
            start = parse_session_start(session_time)
            out.records.append(
                SessionRecord(
                    provenance=prov,
                    source=session_ref(race.season, race.round, session_type),
                    meeting=meeting_ref(race.season, race.round),
                    type=session_type,
                    name=name,
                    status=_status_for(start, session_time.date, now),
                    scheduled_start_at=start,
                )
            )
    return out


# --------------------------------------------------------------------------- results


def map_driver(driver: JDriver, prov: Provenance, warnings: list[str]) -> DriverRecord:
    code = driver.code
    if code is not None and not re.fullmatch(r"[A-Z]{3}", code):
        warnings.append(f"driver {driver.driver_id}: ignored malformed code {code!r}")
        code = None
    return DriverRecord(
        provenance=prov,
        source=driver_ref(driver.driver_id),
        given_name=driver.given_name,
        family_name=driver.family_name,
        code=code,
        date_of_birth=driver.date_of_birth,
        nationality=driver.nationality,
        permanent_number=driver.permanent_number,
    )


def map_constructor(constructor: JConstructor, prov: Provenance) -> ConstructorRecord:
    return ConstructorRecord(
        provenance=prov,
        source=constructor_ref(constructor.constructor_id),
        name=constructor.name,
        nationality=constructor.nationality,
    )


def _entry(
    session: SourceRef,
    row: JResult | JQualifyingResult,
    prov: Provenance,
) -> SessionEntryRecord:
    assert row.constructor is not None
    return SessionEntryRecord(
        provenance=prov,
        session=session,
        driver=driver_ref(row.driver.driver_id),
        constructor=constructor_ref(row.constructor.constructor_id),
        car_number=row.number,
        team_display_name=row.constructor.name,
    )


def _result(
    session: SourceRef,
    row: JResult | JQualifyingResult,
    prov: Provenance,
    winner_ms: int | None,
    where: str,
    warnings: list[str],
) -> SessionResultRecord:
    if isinstance(row, JQualifyingResult):
        return SessionResultRecord(
            provenance=prov,
            session=session,
            driver=driver_ref(row.driver.driver_id),
            position=row.position,
            position_text=str(row.position) if row.position else None,
            classification=Classification.FINISHED
            if row.position
            else Classification.NOT_CLASSIFIED,
            q1_ms=parse_lap_time(row.q1),
            q2_ms=parse_lap_time(row.q2),
            q3_ms=parse_lap_time(row.q3),
        )

    classification = classify(row.position_text, row.status)
    if classification is None:
        warnings.append(
            f"{where}: unknown positionText {row.position_text!r}; recorded as not_classified"
        )
        classification = Classification.NOT_CLASSIFIED

    # Jolpica's Time.millis means different things depending on the outcome:
    # for drivers who took the flag it is their race time; for retirements it is the
    # elapsed time when they stopped. Only the former is a total race time.
    took_flag = classification in {Classification.FINISHED, Classification.LAPPED}
    total_ms = row.time.millis if row.time and took_flag else None

    # A gap in milliseconds only exists on the lead lap; a lapped car is "+N laps".
    gap_ms = None
    if classification is Classification.FINISHED and total_ms is not None and winner_ms:
        if total_ms >= winner_ms:
            gap_ms = total_ms - winner_ms
        else:
            # Genuinely impossible: a lead-lap finisher faster than the winner.
            # Keep the provider's value, don't invent a gap, and flag the record.
            warnings.append(
                f"{where}: total time {total_ms} ms is shorter than the winner's "
                f"{winner_ms} ms; gap not computed, result flagged as conflicting"
            )
            prov = prov.model_copy(update={"quality_status": QualityStatus.CONFLICTING})

    return SessionResultRecord(
        provenance=prov,
        session=session,
        driver=driver_ref(row.driver.driver_id),
        position=row.position,
        position_text=row.position_text,
        classification=classification,
        status_detail=row.status,
        grid_position=row.grid,
        laps_completed=row.laps,
        total_time_ms=total_ms,
        gap_to_leader_ms=gap_ms,
        points=points(row.points),
    )


def map_results(races: list[tuple[JRace, RawResponse]], session_type: SessionType) -> MappedRecords:
    """Drivers, constructors, entries and results for race, sprint or qualifying sessions."""
    if session_type not in {SessionType.RACE, SessionType.SPRINT, SessionType.QUALIFYING}:
        raise ValueError(f"Jolpica has no results for {session_type}")

    out = MappedRecords()
    for race, raw in races:
        prov = provenance_for(raw)
        session = session_ref(race.season, race.round, session_type)
        rows: list[JResult] | list[JQualifyingResult] = {
            SessionType.RACE: race.results,
            SessionType.SPRINT: race.sprint_results,
            SessionType.QUALIFYING: race.qualifying_results,
        }[session_type]

        if rows:
            # Older schedules (before 2006) list only the race, yet qualifying results
            # exist from 1994. Results prove the session happened, so emit it here too.
            # When the schedule also lists it, deduplicate() keeps the schedule's
            # version (it comes first and carries the start time).
            out.records.append(
                SessionRecord(
                    provenance=prov,
                    source=session,
                    meeting=meeting_ref(race.season, race.round),
                    type=session_type,
                    name=_SESSION_NAMES[session_type],
                    status=SessionStatus.COMPLETED,
                )
            )

        winner_ms = next(
            (
                r.time.millis
                for r in rows
                if isinstance(r, JResult) and r.position == 1 and r.time and r.time.millis
            ),
            None,
        )

        for row in rows:
            where = f"{race.season} round {race.round} {session_type.value}, {row.driver.driver_id}"
            if row.constructor is None:
                out.warnings.append(f"{where}: no constructor; entry and result skipped")
                continue
            try:
                row_records = [
                    map_driver(row.driver, prov, out.warnings),
                    map_constructor(row.constructor, prov),
                    _entry(session, row, prov),
                    _result(session, row, prov, winner_ms, where, out.warnings),
                ]
            except ValidationError as exc:
                # One bad row must never sink a whole season: skip it, say exactly why.
                first = exc.errors()[0]
                field_name = ".".join(str(part) for part in first["loc"])
                out.warnings.append(
                    f"{where}: row rejected by validation ({field_name}: {first['msg']})"
                )
                continue
            out.records.extend(row_records)
    return out


# --------------------------------------------------------------------------- de-duplication


# --------------------------------------------------------------------------- standings


_POINTS_PLACES = Decimal("0.0001")


def points(value: Decimal | None) -> Decimal | None:
    """Points at 4 decimal places.

    1950s points could be fractions with no exact decimal: a fastest lap shared by seven
    drivers (1954 British GP) gave each 1/7 point, published as 0.142857; drivers sharing
    a car split its points (8 / 3 = 2.666...). 4 places keeps them all; rejecting them
    (the old 2-place limit) silently dropped whole result rows.
    """
    return None if value is None else value.quantize(_POINTS_PLACES, rounding=ROUND_HALF_UP)


def map_standings(lists: list[tuple[JStandingsList, RawResponse]]) -> MappedRecords:
    """Official championship standings after a round, drivers and/or constructors.

    These are the published totals, so they include historical scoring rules (dropped
    results before 1991, shared drives) that summing race points would get wrong.
    """
    out = MappedRecords()
    for table, raw in lists:
        prov = provenance_for(raw)
        after = meeting_ref(table.season, table.round)
        for row in table.driver_standings:
            out.records.append(map_driver(row.driver, prov, out.warnings))
            out.records.append(
                DriverStandingRecord(
                    provenance=prov,
                    after_meeting=after,
                    driver=driver_ref(row.driver.driver_id),
                    position=row.position,
                    points=points(row.points),
                    wins=row.wins or 0,
                )
            )
        for row in table.constructor_standings:
            out.records.append(map_constructor(row.constructor, prov))
            out.records.append(
                ConstructorStandingRecord(
                    provenance=prov,
                    after_meeting=after,
                    constructor=constructor_ref(row.constructor.constructor_id),
                    position=row.position,
                    points=points(row.points),
                    wins=row.wins or 0,
                )
            )
    return out


def _identity(record: ProvenancedRecord) -> tuple:
    if hasattr(record, "source"):
        return (type(record).__name__, record.source)  # type: ignore[attr-defined]
    if isinstance(record, SessionEntryRecord | SessionResultRecord):
        return (type(record).__name__, record.session, record.driver)
    if isinstance(record, DriverStandingRecord):
        return (type(record).__name__, record.after_meeting, record.driver)
    if isinstance(record, ConstructorStandingRecord):
        return (type(record).__name__, record.after_meeting, record.constructor)
    return (type(record).__name__, id(record))


def deduplicate(records: list[ProvenancedRecord]) -> list[ProvenancedRecord]:
    """Drop repeats of the same entity (e.g. a driver appearing in 22 races). First wins."""
    seen: set[tuple] = set()
    unique: list[ProvenancedRecord] = []
    for record in records:
        key = _identity(record)
        if key not in seen:
            seen.add(key)
            unique.append(record)
    return unique
