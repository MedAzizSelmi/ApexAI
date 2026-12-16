"""Map raw OpenF1 data to canonical records. Pure functions, fully unit-tested.

OpenF1 specifics handled here:
- Durations are seconds (floats) -> integer milliseconds.
- Meetings carry no round number -> computed from the date order of championship meetings
  (cancelled and testing meetings excluded), which matches how rounds are numbered.
- Drivers are identified by car number per session -> refs scoped to the season.
- Pit-in laps aren't flagged on laps -> derived from the pit-stop list.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from apex_core.domain.f1.enums import (
    Compound,
    Dataset,
    LicenseClass,
    MeetingFormat,
    MessageScope,
    QualityStatus,
    SessionStatus,
    SessionType,
)
from apex_core.domain.f1.schemas import (
    CircuitRecord,
    ConstructorRecord,
    DriverRecord,
    LapRecord,
    MeetingRecord,
    PitStopRecord,
    Provenance,
    ProvenancedRecord,
    RaceControlRecord,
    SeasonRecord,
    SessionEntryRecord,
    SessionRecord,
    SourceRef,
    StintRecord,
    WeatherRecord,
)
from apex_core.infrastructure.providers.base import CoverageObservation
from apex_core.infrastructure.providers.http import RawResponse
from apex_core.infrastructure.providers.openf1.schemas import (
    ODriver,
    OLap,
    OMeeting,
    OPit,
    ORaceControl,
    OSession,
    OStint,
    OWeather,
)

PROVIDER = "openf1"
LICENSE = LicenseClass.CC_BY_NC_SA_4_0

SESSION_TYPES = {
    "practice 1": SessionType.PRACTICE_1,
    "practice 2": SessionType.PRACTICE_2,
    "practice 3": SessionType.PRACTICE_3,
    "qualifying": SessionType.QUALIFYING,
    "sprint qualifying": SessionType.SPRINT_QUALIFYING,
    "sprint shootout": SessionType.SPRINT_QUALIFYING,
    "sprint": SessionType.SPRINT,
    "race": SessionType.RACE,
}

COMPOUNDS = {c.value.upper(): c for c in Compound}

SCOPES = {"track": MessageScope.TRACK, "sector": MessageScope.SECTOR, "driver": MessageScope.DRIVER}


@dataclass
class MappedRecords:
    records: list[ProvenancedRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    coverage: list[CoverageObservation] = field(default_factory=list)


@dataclass(frozen=True)
class CalendarSession:
    """A session selected from the calendar, with the round its meeting was given."""

    session: OSession
    session_type: SessionType
    round: int
    status: SessionStatus


@dataclass
class MappedCalendar(MappedRecords):
    sessions: list[CalendarSession] = field(default_factory=list)


# --------------------------------------------------------------------------- references


def season_ref(year: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=str(year))


def circuit_ref(circuit_key: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=str(circuit_key))


def meeting_ref(meeting_key: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=str(meeting_key))


def session_ref(session_key: int) -> SourceRef:
    return SourceRef(provider=PROVIDER, external_id=str(session_key))


def driver_ref(driver_number: int, year: int) -> SourceRef:
    # Car numbers are reused across eras (and #1 moves with the title): scope to the season.
    return SourceRef(provider=PROVIDER, external_id=str(driver_number), scope=f"season:{year}")


def team_ref(team_name: str, year: int) -> SourceRef:
    key = re.sub(r"[^a-z0-9]+", "-", team_name.lower()).strip("-")
    return SourceRef(provider=PROVIDER, external_id=key, scope=f"season:{year}")


def provenance_for(raw: RawResponse) -> Provenance:
    return Provenance(
        provider=PROVIDER,
        license_class=LICENSE,
        retrieved_at=raw.fetched_at,
        source_fingerprint=raw.request_fingerprint,
    )


# --------------------------------------------------------------------------- helpers


def to_ms(seconds: float | None) -> int | None:
    """Seconds (float) -> integer milliseconds. Non-positive values mean 'no time'."""
    if seconds is None or seconds <= 0:
        return None
    return round(seconds * 1000)


def parse_rows[T: BaseModel](
    model: type[T], raw: RawResponse, label: str, warnings: list[str]
) -> list[T]:
    """Validate rows one by one; report and skip any that don't fit the documented shape."""
    rows: list[T] = []
    for index, row in enumerate(raw.payload):
        try:
            rows.append(model.model_validate(row))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            warnings.append(f"{label} row {index} rejected ({where}: {first['msg']})")
    return rows


def build[R: ProvenancedRecord](
    out: MappedRecords, label: str, model: type[R], **fields: Any
) -> R | None:
    """Create one canonical record; a domain-rule violation becomes a warning, not a crash."""
    try:
        record = model(**fields)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "record"
        out.warnings.append(f"{label}: rejected by validation ({where}: {first['msg']})")
        return None
    out.records.append(record)
    return record


def _status(session: OSession, now: datetime) -> SessionStatus:
    if session.is_cancelled:
        return SessionStatus.CANCELLED
    ends = session.date_end or session.date_start
    return SessionStatus.COMPLETED if ends <= now else SessionStatus.SCHEDULED


# --------------------------------------------------------------------------- calendar


def map_calendar(
    meetings_raw: RawResponse, sessions_raw: RawResponse, now: datetime | None = None
) -> MappedCalendar:
    """Season, circuits, meetings (with computed rounds) and sessions."""
    now = now or datetime.now(UTC)
    out = MappedCalendar()
    meetings = parse_rows(OMeeting, meetings_raw, "openf1 meetings", out.warnings)
    sessions = parse_rows(OSession, sessions_raw, "openf1 sessions", out.warnings)
    m_prov, s_prov = provenance_for(meetings_raw), provenance_for(sessions_raw)

    championship = sorted(
        (m for m in meetings if not m.is_cancelled and not m.is_testing),
        key=lambda m: m.date_start,
    )
    rounds = {m.meeting_key: number for number, m in enumerate(championship, start=1)}
    skipped = [m for m in meetings if m.meeting_key not in rounds]
    for meeting in skipped:
        reason = "cancelled" if meeting.is_cancelled else "testing"
        out.warnings.append(f"openf1 meeting {meeting.meeting_name!r} skipped ({reason})")

    sessions_by_meeting: dict[int, list[OSession]] = defaultdict(list)
    for session in sessions:
        sessions_by_meeting[session.meeting_key].append(session)

    seen_years: set[int] = set()
    seen_circuits: set[int] = set()
    for meeting in championship:
        label = f"openf1 meeting {meeting.meeting_name!r}"
        if meeting.year not in seen_years:
            seen_years.add(meeting.year)
            build(
                out,
                label,
                SeasonRecord,
                provenance=m_prov,
                source=season_ref(meeting.year),
                year=meeting.year,
            )
        if meeting.circuit_key not in seen_circuits:
            seen_circuits.add(meeting.circuit_key)
            code = (
                meeting.country_code
                if meeting.country_code and re.fullmatch(r"[A-Z]{3}", meeting.country_code)
                else None
            )
            build(
                out,
                label,
                CircuitRecord,
                provenance=m_prov,
                source=circuit_ref(meeting.circuit_key),
                name=meeting.circuit_short_name or meeting.location or meeting.meeting_name,
                locality=meeting.location,
                country=meeting.country_name,
                country_code=code,
            )

        typed: list[tuple[OSession, SessionType]] = []
        for session in sessions_by_meeting.get(meeting.meeting_key, []):
            session_type = SESSION_TYPES.get(session.session_name.strip().lower())
            if session_type is None:
                out.warnings.append(
                    f"openf1 session {session.session_key} {session.session_name!r} skipped "
                    "(unknown session name)"
                )
                continue
            typed.append((session, session_type))

        is_sprint = any(t is SessionType.SPRINT for _, t in typed)
        build(
            out,
            label,
            MeetingRecord,
            provenance=m_prov,
            source=meeting_ref(meeting.meeting_key),
            season=meeting.year,
            round=rounds[meeting.meeting_key],
            name=meeting.meeting_name,
            official_name=meeting.meeting_official_name,
            circuit=circuit_ref(meeting.circuit_key),
            format=MeetingFormat.SPRINT if is_sprint else MeetingFormat.CONVENTIONAL,
            start_date=meeting.date_start.date(),
            end_date=(meeting.date_end or meeting.date_start).date(),
        )

        for session, session_type in typed:
            status = _status(session, now)
            completed = status is SessionStatus.COMPLETED
            record = build(
                out,
                f"openf1 session {session.session_key}",
                SessionRecord,
                provenance=s_prov,
                source=session_ref(session.session_key),
                meeting=meeting_ref(session.meeting_key),
                type=session_type,
                name=session.session_name,
                status=status,
                scheduled_start_at=session.date_start,
                start_at=session.date_start if completed else None,
                end_at=session.date_end if completed else None,
            )
            if record is not None:
                out.sessions.append(
                    CalendarSession(session, session_type, rounds[meeting.meeting_key], status)
                )
    return out


# --------------------------------------------------------------------------- one session


def map_session_data(session: OSession, payloads: dict[str, RawResponse]) -> MappedRecords:
    """Entries, laps, stints, pit stops, race control and weather for one session.

    `payloads` maps endpoint name ("drivers", "laps", ...) to its raw response.
    """
    out = MappedRecords()
    year = session.year
    sref = session_ref(session.session_key)
    session_type = SESSION_TYPES.get(session.session_name.strip().lower())
    tag = f"openf1 session {session.session_key}"

    # ---- drivers -> drivers, teams, entries
    if "drivers" in payloads:
        raw = payloads["drivers"]
        prov = provenance_for(raw)
        for d in parse_rows(ODriver, raw, f"{tag} drivers", out.warnings):
            label = f"{tag} driver #{d.driver_number}"
            given, family = _names(d)
            if not (given and family and d.team_name):
                out.warnings.append(f"{label}: missing name or team; entry skipped")
                continue
            code = (
                d.name_acronym
                if d.name_acronym and re.fullmatch(r"[A-Z]{3}", d.name_acronym)
                else None
            )
            colour = (
                d.team_colour
                if d.team_colour and re.fullmatch(r"[0-9A-Fa-f]{6}", d.team_colour)
                else None
            )
            build(
                out,
                label,
                DriverRecord,
                provenance=prov,
                source=driver_ref(d.driver_number, year),
                given_name=given,
                family_name=family,
                code=code,
            )
            build(
                out,
                label,
                ConstructorRecord,
                provenance=prov,
                source=team_ref(d.team_name, year),
                name=d.team_name,
            )
            build(
                out,
                label,
                SessionEntryRecord,
                provenance=prov,
                session=sref,
                driver=driver_ref(d.driver_number, year),
                constructor=team_ref(d.team_name, year),
                car_number=d.driver_number,
                team_display_name=d.team_name,
                team_colour=colour,
            )

    # ---- pit stops (also tell us which laps were in-laps)
    pit_in_laps: set[tuple[int, int]] = set()
    if "pit" in payloads:
        raw = payloads["pit"]
        prov = provenance_for(raw)
        stops = parse_rows(OPit, raw, f"{tag} pit", out.warnings)
        count = 0
        by_driver: dict[int, list[OPit]] = defaultdict(list)
        for stop in stops:
            by_driver[stop.driver_number].append(stop)
        for number, driver_stops in by_driver.items():
            driver_stops.sort(
                key=lambda p: (p.lap_number, p.date or datetime.min.replace(tzinfo=UTC))
            )
            for stop_number, p in enumerate(driver_stops, start=1):
                pit_in_laps.add((number, p.lap_number))
                if build(
                    out,
                    f"{tag} pit #{number} lap {p.lap_number}",
                    PitStopRecord,
                    provenance=prov,
                    session=sref,
                    driver=driver_ref(p.driver_number, year),
                    stop_number=stop_number,
                    lap=p.lap_number,
                    started_at=p.date,
                    pit_lane_duration_ms=to_ms(
                        p.lane_duration if p.lane_duration is not None else p.pit_duration
                    ),
                    stationary_duration_ms=to_ms(p.stop_duration),
                ):
                    count += 1
        out.coverage.append(
            CoverageObservation(
                PROVIDER,
                sref,
                Dataset.PIT_STOPS,
                count,
                issues=len(raw.payload) - count,
                # Pit stops are a race concept; OpenF1 rarely records them elsewhere.
                applicable=count > 0 or session_type in (SessionType.RACE, SessionType.SPRINT),
            )
        )

    # ---- laps
    if "laps" in payloads:
        raw = payloads["laps"]
        prov = provenance_for(raw)
        count = 0
        for lap in parse_rows(OLap, raw, f"{tag} laps", out.warnings):
            if build(
                out,
                f"{tag} lap #{lap.driver_number}/{lap.lap_number}",
                LapRecord,
                provenance=prov,
                session=sref,
                driver=driver_ref(lap.driver_number, year),
                lap_number=lap.lap_number,
                lap_time_ms=to_ms(lap.lap_duration),
                sector_1_ms=to_ms(lap.duration_sector_1),
                sector_2_ms=to_ms(lap.duration_sector_2),
                sector_3_ms=to_ms(lap.duration_sector_3),
                started_at=lap.date_start,
                is_pit_out_lap=bool(lap.is_pit_out_lap),
                is_pit_in_lap=(lap.driver_number, lap.lap_number) in pit_in_laps,
                speed_i1_kph=lap.i1_speed,
                speed_i2_kph=lap.i2_speed,
                speed_trap_kph=lap.st_speed,
            ):
                count += 1
        out.coverage.append(
            CoverageObservation(
                PROVIDER, sref, Dataset.LAPS, count, issues=len(raw.payload) - count
            )
        )

    # ---- stints
    if "stints" in payloads:
        raw = payloads["stints"]
        prov = provenance_for(raw)
        stints: list[StintRecord] = []
        for stint in parse_rows(OStint, raw, f"{tag} stints", out.warnings):
            label = f"{tag} stint #{stint.driver_number}/{stint.stint_number}"
            if stint.lap_start is None:
                out.warnings.append(f"{label}: no start lap; skipped")
                continue
            compound = COMPOUNDS.get((stint.compound or "").strip().upper(), Compound.UNKNOWN)
            if stint.compound and compound is Compound.UNKNOWN:
                out.warnings.append(f"{label}: unrecognised compound {stint.compound!r}")
            record = build(
                out,
                label,
                StintRecord,
                provenance=prov,
                session=sref,
                driver=driver_ref(stint.driver_number, year),
                stint_number=stint.stint_number,
                compound=compound,
                lap_start=stint.lap_start,
                lap_end=stint.lap_end,
                tyre_age_at_start=stint.tyre_age_at_start,
            )
            if record is not None:
                stints.append(record)

        flagged = flag_overlapping_stints(stints, out, tag)
        out.coverage.append(
            CoverageObservation(
                PROVIDER,
                sref,
                Dataset.STINTS,
                len(stints),
                issues=(len(raw.payload) - len(stints)) + flagged,
            )
        )

    # ---- race control
    if "race_control" in payloads:
        raw = payloads["race_control"]
        prov = provenance_for(raw)
        count = 0
        for msg in parse_rows(ORaceControl, raw, f"{tag} race_control", out.warnings):
            if build(
                out,
                f"{tag} race control {msg.date.isoformat()}",
                RaceControlRecord,
                provenance=prov,
                session=sref,
                occurred_at=msg.date,
                message=msg.message,
                category=msg.category,
                flag=msg.flag,
                scope=SCOPES.get((msg.scope or "").lower()),
                sector=msg.sector,
                lap=msg.lap_number,
                driver=driver_ref(msg.driver_number, year) if msg.driver_number else None,
            ):
                count += 1
        out.coverage.append(
            CoverageObservation(
                PROVIDER, sref, Dataset.RACE_CONTROL, count, issues=len(raw.payload) - count
            )
        )

    # ---- weather
    if "weather" in payloads:
        raw = payloads["weather"]
        prov = provenance_for(raw)
        count = 0
        for w in parse_rows(OWeather, raw, f"{tag} weather", out.warnings):
            if build(
                out,
                f"{tag} weather {w.date.isoformat()}",
                WeatherRecord,
                provenance=prov,
                session=sref,
                sampled_at=w.date,
                air_temp_c=w.air_temperature,
                track_temp_c=w.track_temperature,
                humidity_pct=w.humidity,
                pressure_mbar=w.pressure,
                rainfall=bool(w.rainfall) if w.rainfall is not None else None,
                wind_speed_ms=w.wind_speed,
                wind_direction_deg=w.wind_direction % 360 if w.wind_direction is not None else None,
            ):
                count += 1
        out.coverage.append(
            CoverageObservation(
                PROVIDER, sref, Dataset.WEATHER, count, issues=len(raw.payload) - count
            )
        )

    return out


def overlapping_stints(stints: list[StintRecord]) -> set[int]:
    """Indices of stints whose lap range overlaps another stint of the same driver.

    One car can't be on two tyre sets during the same lap, so an overlap means the feed
    contradicts itself (seen in live data at the wet 2025 Australian GP start).
    """
    flagged: set[int] = set()
    by_driver: dict[str, list[int]] = defaultdict(list)
    for index, stint in enumerate(stints):
        by_driver[stint.driver.external_id].append(index)
    for indices in by_driver.values():
        for pos, i in enumerate(indices):
            a = stints[i]
            a_end = a.lap_end if a.lap_end is not None else 10**6
            for j in indices[pos + 1 :]:
                b = stints[j]
                b_end = b.lap_end if b.lap_end is not None else 10**6
                if a.lap_start <= b_end and b.lap_start <= a_end:
                    flagged.update((i, j))
    return flagged


def flag_overlapping_stints(stints: list[StintRecord], out: MappedRecords, tag: str) -> int:
    """Keep overlapping stints as evidence, but mark them `conflicting`. Returns how many."""
    flagged = overlapping_stints(stints)
    if not flagged:
        return 0
    replacements = {}
    per_driver: dict[str, list[StintRecord]] = defaultdict(list)
    for index in sorted(flagged):
        stint = stints[index]
        per_driver[stint.driver.external_id].append(stint)
        replacements[id(stint)] = stint.model_copy(
            update={
                "provenance": stint.provenance.model_copy(
                    update={"quality_status": QualityStatus.CONFLICTING}
                )
            }
        )
    out.records = [replacements.get(id(r), r) for r in out.records]
    for driver, conflicting in per_driver.items():
        described = ", ".join(
            f"#{s.stint_number} (laps {s.lap_start}-{s.lap_end})" for s in conflicting
        )
        out.warnings.append(
            f"{tag} stints for car #{driver}: {described} overlap; flagged as conflicting"
        )
    return len(flagged)


def _names(driver: ODriver) -> tuple[str | None, str | None]:
    """Prefer first/last name; fall back to splitting 'Max VERSTAPPEN'."""
    if driver.first_name and driver.last_name:
        return driver.first_name.strip(), driver.last_name.strip()
    if driver.full_name and " " in driver.full_name.strip():
        given, family = driver.full_name.strip().split(" ", 1)
        return given, family.title()
    return None, None
