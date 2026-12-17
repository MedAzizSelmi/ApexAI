"""Standings, weather and pit-stop tools (M1).

Same contract as the other tools: typed input, every number computed here from stored
data, caveats saying what the numbers can't tell.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import Dataset, QualityStatus
from apex_core.infrastructure.database.models import (
    Constructor,
    ConstructorStanding,
    Driver,
    DriverStanding,
    F1Session,
    Lap,
    Meeting,
    PitStop,
    Season,
    SessionEntry,
    SessionResult,
    Stint,
    WeatherSample,
)
from apex_core.intelligence.tools.base import Tool, ToolError, ToolInput, ToolResult, seconds
from apex_core.intelligence.tools.f1 import (
    StintSpan,
    _coverage,
    _label,
    _session,
    _sources,
    field_pass_laps,
    merge_stint_fragments,
)

# --------------------------------------------------------------------------- standings


class StandingsInput(ToolInput):
    year: int = Field(ge=1950, le=2100, description="Championship year")
    kind: Literal["drivers", "constructors"] = Field(
        default="drivers", description="Drivers' or constructors' championship"
    )
    after_round: int | None = Field(
        default=None, ge=1, description="Standings after this round; default: latest stored"
    )
    limit: int = Field(default=10, ge=1, le=30, description="How many positions")


def get_standings(db: Session, params: StandingsInput) -> ToolResult:
    model = DriverStanding if params.kind == "drivers" else ConstructorStanding
    rounds = db.execute(
        select(Meeting.round, Meeting.name, Meeting.id)
        .join(model, model.after_meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year == params.year)
        .group_by(Meeting.round, Meeting.name, Meeting.id)
        .order_by(Meeting.round)
    ).all()
    if not rounds:
        hint = (
            " The constructors' championship started in 1958."
            if params.kind == "constructors" and params.year < 1958
            else ""
        )
        raise ToolError(f"No {params.kind} standings stored for {params.year}.{hint}")
    if params.after_round is None:
        round_, meeting_name, meeting_id = rounds[-1]
    else:
        match = [r for r in rounds if r[0] == params.after_round]
        if not match:
            stored = ", ".join(str(r[0]) for r in rounds)
            raise ToolError(
                f"No standings stored after round {params.after_round} of {params.year}; "
                f"stored after round(s): {stored}."
            )
        round_, meeting_name, meeting_id = match[0]

    season_rounds = db.scalar(
        select(func.count(Meeting.id))
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year == params.year)
    )
    if params.kind == "drivers":
        rows = db.execute(
            select(DriverStanding, Driver)
            .join(Driver, DriverStanding.driver_id == Driver.id)
            .where(DriverStanding.after_meeting_id == meeting_id)
            .order_by(DriverStanding.position.is_(None), DriverStanding.position)
        ).all()
        teams = _teams_in_season(db, params.year)
        table = [
            {
                "position": standing.position,
                "driver": driver.full_name,
                "code": driver.code,
                "team": teams.get(driver.id),
                "points": float(standing.points),
                "wins": standing.wins,
            }
            for standing, driver in rows
        ]
    else:
        rows = db.execute(
            select(ConstructorStanding, Constructor)
            .join(Constructor, ConstructorStanding.constructor_id == Constructor.id)
            .where(ConstructorStanding.after_meeting_id == meeting_id)
            .order_by(ConstructorStanding.position.is_(None), ConstructorStanding.position)
        ).all()
        table = [
            {
                "position": standing.position,
                "team": constructor.name,
                "points": float(standing.points),
                "wins": standing.wins,
            }
            for standing, constructor in rows
        ]

    leader = next((row["points"] for row in table if row["position"] == 1), None)
    for row in table:
        row["points_behind_leader"] = (
            round(leader - row["points"], 2) if leader is not None else None
        )

    caveats = []
    final = round_ == season_rounds
    if not final:
        caveats.append(
            f"Standings after round {round_} of {season_rounds}: not the final championship."
        )
    if any(row["position"] is None for row in table):
        caveats.append(
            "An entry without a position was excluded from the classification (as Schumacher "
            "in 1997); its points are shown as published."
        )
    if params.year < 1991:
        caveats.append(
            "Before 1991 only a driver's best results counted, so these official totals can "
            "be lower than the sum of all points scored."
        )
    providers = {standing.source_provider_id for standing, _ in rows}
    return ToolResult(
        data={
            "season": params.year,
            "championship": params.kind,
            "after_round": round_,
            "after": f"{params.year} {meeting_name}",
            "final": final,
            "standings": table[: params.limit],
        },
        sources=_sources(db, providers),
        caveats=caveats,
    )


def _teams_in_season(db: Session, year: int) -> dict[int, str]:
    """Each driver's team at their latest entry of the season (drivers can change team)."""
    rows = db.execute(
        select(SessionEntry.driver_id, SessionEntry.team_display_name, Constructor.name)
        .join(Constructor, SessionEntry.constructor_id == Constructor.id)
        .join(F1Session, SessionEntry.session_id == F1Session.id)
        .join(Meeting, F1Session.meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year == year)
        .order_by(Meeting.round)
    ).all()
    return {driver_id: display or name for driver_id, display, name in rows}


# --------------------------------------------------------------------------- weather


class SessionInput(ToolInput):
    session_id: int = Field(description="From find_session")


WEATHER_CAVEAT = (
    "'rain' is the weather station's rainfall flag: whether rain was falling, not how hard. "
    "The track can stay wet after rain stops. Laps are the race leader's laps at that time."
)


def get_weather(db: Session, params: SessionInput) -> ToolResult:
    session, meeting, year = _session(db, params.session_id)
    samples = db.scalars(
        select(WeatherSample)
        .where(WeatherSample.session_id == params.session_id)
        .order_by(WeatherSample.sampled_at)
    ).all()
    if not samples:
        raise ToolError(
            f"No weather data stored for {_label(meeting, year, session)}. "
            "Weather samples exist from 2023 onwards."
        )
    lap_at = _leader_lap_clock(db, params.session_id)

    def summary(values: list[float | None]) -> dict[str, float] | None:
        present = [v for v in values if v is not None]
        if not present:
            return None
        return {
            "start": round(present[0], 1),
            "end": round(present[-1], 1),
            "min": round(min(present), 1),
            "max": round(max(present), 1),
        }

    rain_flags = [s.rainfall for s in samples if s.rainfall is not None]
    periods = _rain_periods(samples)
    data: dict[str, Any] = {
        "session": _label(meeting, year, session),
        "samples": len(samples),
        "air_temp_c": summary([s.air_temp_c for s in samples]),
        "track_temp_c": summary([s.track_temp_c for s in samples]),
        "humidity_pct": summary([s.humidity_pct for s in samples]),
        "max_wind_speed_ms": max(
            (s.wind_speed_ms for s in samples if s.wind_speed_ms), default=None
        ),
        "rain_in_share_of_samples": round(sum(rain_flags) / len(rain_flags), 2)
        if rain_flags
        else None,
        "rain_periods": [
            {
                "from_lap": lap_at(start),
                "to_lap": lap_at(end),
                "minutes": round((end - start).total_seconds() / 60, 1),
            }
            for start, end in periods
        ],
    }
    return ToolResult(
        data=data,
        sources=_sources(db, {s.source_provider_id for s in samples}),
        caveats=[WEATHER_CAVEAT],
    )


def _rain_periods(samples: list[WeatherSample]) -> list[tuple[datetime, datetime]]:
    periods: list[tuple[datetime, datetime]] = []
    start: datetime | None = None
    last: datetime | None = None
    for sample in samples:
        if sample.rainfall:
            start = start or sample.sampled_at
            last = sample.sampled_at
        elif start is not None:
            periods.append((start, last or start))
            start = None
    if start is not None:
        periods.append((start, last or start))
    return periods


def _leader_lap_clock(db: Session, session_id: int):
    """time -> lap number, using the winner's (else the longest-running car's) laps."""
    entry_id = db.scalar(
        select(SessionEntry.id)
        .join(SessionResult, SessionResult.entry_id == SessionEntry.id)
        .where(SessionEntry.session_id == session_id, SessionResult.position == 1)
    ) or db.scalar(
        select(Lap.entry_id)
        .join(SessionEntry, Lap.entry_id == SessionEntry.id)
        .where(SessionEntry.session_id == session_id)
        .group_by(Lap.entry_id)
        .order_by(func.count().desc())
        .limit(1)
    )
    starts = (
        db.execute(
            select(Lap.lap_number, Lap.started_at)
            .where(Lap.entry_id == entry_id, Lap.started_at.is_not(None))
            .order_by(Lap.started_at)
        ).all()
        if entry_id
        else []
    )

    def lap_at(moment: datetime) -> int | None:
        current = None
        for number, started in starts:
            if started <= moment:
                current = number
            else:
                break
        return current

    return lap_at


# --------------------------------------------------------------------------- pit stops


class PitStopsInput(ToolInput):
    session_id: int = Field(description="From find_session")
    drivers: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Driver codes or surnames; empty = every driver",
    )


PIT_CAVEAT = (
    "pit_lane_s is the whole time in the pit lane (entry to exit); stationary_s is the time "
    "the car stood still, not available for every stop. Compounds come from tyre stint data."
)


def get_pit_stops(db: Session, params: PitStopsInput) -> ToolResult:
    session, meeting, year = _session(db, params.session_id)
    coverage = _coverage(db, params.session_id)
    if coverage.get(Dataset.PIT_STOPS.value, {}).get("status") not in ("available", "partial"):
        raise ToolError(
            f"No pit-stop data stored for {_label(meeting, year, session)}. "
            "Pit-stop timing exists from 2023 onwards."
        )
    rows = db.execute(
        select(PitStop, SessionEntry, Driver)
        .join(SessionEntry, PitStop.entry_id == SessionEntry.id)
        .join(Driver, SessionEntry.driver_id == Driver.id)
        .where(SessionEntry.session_id == params.session_id)
        .order_by(PitStop.lap, PitStop.id)
    ).all()
    running = db.scalar(
        select(func.count(func.distinct(Lap.entry_id)))
        .join(SessionEntry, Lap.entry_id == SessionEntry.id)
        .where(SessionEntry.session_id == params.session_id)
    )
    passes = field_pass_laps(
        [(stop.entry_id, stop.lap, stop.stationary_duration_ms) for stop, _, _ in rows],
        running or 0,
    )
    wanted = {name.casefold() for name in params.drivers}

    def selected(driver: Driver) -> bool:
        return not wanted or bool(
            {(driver.code or "").casefold(), driver.family_name.casefold()} & wanted
        )

    compounds: dict[int, list[StintSpan]] = {}
    stops_out: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for stop, entry, driver in rows:
        if stop.lap in passes and not stop.stationary_duration_ms:
            continue  # the field drove through the pit lane: not a stop
        if not selected(driver):
            continue
        if entry.id not in compounds:
            compounds[entry.id] = _spans(db, entry.id, rows, passes)
        before, after = _compounds_around(compounds[entry.id], stop.lap)
        code = driver.code or driver.family_name
        counts[code] = counts.get(code, 0) + 1
        stops_out.append(
            {
                "driver": driver.full_name,
                "code": driver.code,
                "team": entry.team_display_name,
                "stop": counts[code],
                "lap": stop.lap,
                "pit_lane_s": seconds(stop.pit_lane_duration_ms),
                "stationary_s": seconds(stop.stationary_duration_ms),
                "from_compound": before,
                "to_compound": after,
            }
        )
    if wanted and not stops_out:
        raise ToolError(
            f"No pit stops for {', '.join(params.drivers)} in {_label(meeting, year, session)}."
        )

    caveats = [PIT_CAVEAT]
    if passes:
        laps_text = ", ".join(str(lap) for lap in sorted(passes))
        caveats.append(
            f"The field passed through the pit lane without stopping on lap(s) {laps_text} "
            "(consistent with a safety-car period); those aren't counted as stops."
        )
    timed = [s for s in stops_out if s["stationary_s"]]
    fastest = min(timed, key=lambda s: s["stationary_s"]) if timed else None
    return ToolResult(
        data={
            "session": _label(meeting, year, session),
            "stops": stops_out,
            "stops_per_driver": counts,
            "fastest_stationary": {
                "driver": fastest["driver"],
                "stationary_s": fastest["stationary_s"],
            }
            if fastest
            else None,
        },
        sources=_sources(db, {stop.source_provider_id for stop, _, _ in rows}),
        caveats=caveats,
    )


def _spans(db: Session, entry_id: int, rows, passes: set[int]) -> list[StintSpan]:
    stints = db.scalars(
        select(Stint).where(
            Stint.entry_id == entry_id, Stint.quality_status == QualityStatus.CONFIRMED
        )
    ).all()
    last_lap = db.scalar(select(func.max(Lap.lap_number)).where(Lap.entry_id == entry_id)) or 0
    pit_laps = {
        stop.lap
        for stop, entry, _ in rows
        if entry.id == entry_id and not (stop.lap in passes and not stop.stationary_duration_ms)
    }
    return merge_stint_fragments(
        [
            StintSpan(s.compound, s.lap_start, s.lap_end or last_lap, s.tyre_age_at_start)
            for s in stints
        ],
        pit_laps,
        has_pit_data=True,
    )


def _compounds_around(spans: list[StintSpan], lap: int) -> tuple[str | None, str | None]:
    """Compound before and after a stop. OpenF1 may record a stop on the old stint's last
    lap or the new stint's first lap, so look on both sides of the boundary."""
    for earlier, later in zip(spans, spans[1:], strict=False):
        if earlier.lap_end <= lap <= later.lap_start:
            return earlier.compound.value, later.compound.value
    return None, None


TOOLS: list[Tool] = [
    Tool(
        "get_standings",
        "Official drivers' or constructors' championship standings for a season (after the "
        "latest stored round, or a given one): position, points, wins, points behind leader.",
        StandingsInput,
        get_standings,
    ),
    Tool(
        "get_weather",
        "Weather during a session (2023 onwards): air/track temperature, humidity, wind, and "
        "when rain was falling, as lap ranges.",
        SessionInput,
        get_weather,
    ),
    Tool(
        "get_pit_stops",
        "Pit stops in a session (2023 onwards): lap, pit-lane and stationary time, tyre "
        "compound before and after, per driver or for everyone.",
        PitStopsInput,
        get_pit_stops,
    ),
]
