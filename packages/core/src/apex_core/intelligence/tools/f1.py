"""F1 data tools for the agent. Every number an answer may contain comes from here."""

from __future__ import annotations

import statistics
from typing import Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import CoverageStatus, Dataset, QualityStatus, SessionType
from apex_core.infrastructure.database.models import (
    Circuit,
    Constructor,
    Driver,
    F1Session,
    Lap,
    Meeting,
    Provider,
    Season,
    SessionDataCoverage,
    SessionEntry,
    SessionResult,
    Stint,
)
from apex_core.ingestion.slugs import slugify
from apex_core.intelligence.tools.base import Tool, ToolError, ToolInput, ToolResult, seconds

CLEAN_LAP_THRESHOLD = 1.07  # laps >7% slower than the stint's fastest lap are not representative
MIN_LAPS_FOR_TREND = 4
MIN_REPRESENTATIVE_LAPS = 5  # fewer clean laps than this: figures are indicative only

PACE_METHOD = (
    "Clean laps exclude in-laps, out-laps, deleted laps and laps more than 7% slower than "
    "the stint's fastest lap. Safety-car and VSC periods are not identified directly: their "
    "laps are excluded only because they are slow. The trend is a least-squares slope "
    "of lap time against tyre age. It is NOT fuel-corrected: cars get lighter as fuel burns, "
    "which makes them faster, so the trend understates pure tyre degradation. A stint marked "
    "representative=false has too few clean laps for its averages or trend to be reliable."
)


def clean_laps_of(usable: list[Lap]) -> list[Lap]:
    """Laps within 7% of the stint's fastest lap.

    The fastest lap is the reference, not the median: when most of a stint is run behind
    the safety car or on a drying track, the median is itself a slow lap and would let
    every slow lap through (live case: Australia 2025, a 134 s median next to an 82 s best).
    """
    timed = [lap for lap in usable if lap.lap_time_ms]
    if not timed:
        return []
    limit = min(lap.lap_time_ms for lap in timed) * CLEAN_LAP_THRESHOLD
    return [lap for lap in timed if lap.lap_time_ms <= limit]


# --------------------------------------------------------------------------- helpers


def _session(db: Session, session_id: int) -> tuple[F1Session, Meeting, int]:
    row = db.execute(
        select(F1Session, Meeting, Season.year)
        .join(Meeting, F1Session.meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(F1Session.id == session_id)
    ).first()
    if row is None:
        raise ToolError(f"No session with id {session_id}. Use find_session first.")
    return row[0], row[1], row[2]


def _coverage(db: Session, session_id: int) -> dict[str, dict[str, Any]]:
    rows = db.execute(
        select(SessionDataCoverage, Provider.slug)
        .outerjoin(Provider, SessionDataCoverage.provider_id == Provider.id)
        .where(SessionDataCoverage.session_id == session_id)
    ).all()
    return {
        c.dataset.value: {"status": c.status.value, "records": c.record_count, "provider": slug}
        for c, slug in rows
    }


def _sources(db: Session, provider_ids: set[int]) -> list[str]:
    if not provider_ids:
        return []
    rows = db.execute(
        select(Provider.slug, Provider.license_class).where(Provider.id.in_(provider_ids))
    ).all()
    return sorted(f"{slug} ({license_class.value})" for slug, license_class in rows)


def _label(meeting: Meeting, year: int, session: F1Session) -> str:
    return f"{year} {meeting.name}, {session.type.value.replace('_', ' ')}"


# --------------------------------------------------------------------------- find_session


class FindSessionInput(ToolInput):
    year: int = Field(ge=1950, le=2100, description="Championship year, e.g. 2025")
    grand_prix: str = Field(
        min_length=1,
        max_length=60,
        description="Grand Prix name, country, city, circuit or round, e.g. 'Australia', 'Monza'",
    )
    session: SessionType = Field(default=SessionType.RACE, description="Which session")


_FILLER = {"grand", "prix", "gp", "the", "of"}


def _venue(circuit: Circuit) -> list[str]:
    return [circuit.name, circuit.locality or "", circuit.country or ""]


def find_session(db: Session, params: FindSessionInput) -> ToolResult:
    meetings = db.execute(
        select(Meeting, Circuit)
        .join(Season, Meeting.season_id == Season.id)
        .join(Circuit, Meeting.circuit_id == Circuit.id)
        .where(Season.year == params.year)
        .order_by(Meeting.round)
    ).all()
    if not meetings:
        years = db.scalars(select(Season.year).order_by(Season.year)).all()
        span = f"{years[0]}-{years[-1]}" if years else "none yet"
        raise ToolError(f"No data stored for {params.year}. Seasons available: {span}.")

    words = [w for w in slugify(params.grand_prix).split("-") if w not in _FILLER]
    query = "-".join(words)
    if not query:
        raise ToolError("Give a Grand Prix name, country, city or circuit.")

    def hit(text: str) -> bool:
        # Every query word must *start* a word of the text ("austria" -> "Austrian"),
        # so "USA" doesn't match "Lusail" the way a substring search would.
        return all(any(w.startswith(q) for w in slugify(text).split("-")) for q in words)

    if query.isdigit():
        found = [(m, c) for m, c in meetings if m.round == int(query)]
    else:
        # The meeting's own name beats its circuit, town or country. Several meetings can
        # share a venue (2020: Bahrain and Sakhir GPs both in Sakhir; Austrian and Styrian
        # GPs both in Austria), and asking again by name would otherwise stay ambiguous.
        found = [(m, c) for m, c in meetings if hit(m.name)] or [
            (m, c) for m, c in meetings if any(hit(text) for text in _venue(c))
        ]
    if not found:
        names = ", ".join(m.name for m, _ in meetings)
        raise ToolError(
            f"No {params.year} meeting matches '{params.grand_prix}'. Meetings: {names}."
        )
    if len(found) > 1:
        return ToolResult(
            data={
                "ambiguous": True,
                "candidates": [
                    {
                        "round": m.round,
                        "grand_prix": m.name,
                        "circuit": c.name,
                        "country": c.country,
                    }
                    for m, c in found
                ],
            },
            caveats=[
                "Several meetings match. Call find_session again with the exact grand_prix "
                "name of one candidate, or its round number as grand_prix (e.g. '16')."
            ],
        )

    meeting, circuit = found[0]
    session = db.scalars(
        select(F1Session).where(
            F1Session.meeting_id == meeting.id, F1Session.type == params.session
        )
    ).first()
    if session is None:
        available = db.scalars(
            select(F1Session.type).where(F1Session.meeting_id == meeting.id)
        ).all()
        raise ToolError(
            f"The {params.year} {meeting.name} has no {params.session.value} session. "
            f"Sessions: {', '.join(t.value for t in available)}."
        )
    start = session.start_at or session.scheduled_start_at
    return ToolResult(
        data={
            "session_id": session.id,
            "label": _label(meeting, params.year, session),
            "round": meeting.round,
            "circuit": circuit.name,
            "country": circuit.country,
            "date": start.date().isoformat()
            if start
            else meeting.end_date and meeting.end_date.isoformat(),
            "status": session.status.value,
            "data_coverage": _coverage(db, session.id),
        }
    )


# --------------------------------------------------------------------------- results


class SessionResultsInput(ToolInput):
    session_id: int = Field(description="From find_session")
    limit: int = Field(default=20, ge=1, le=30, description="How many positions")


def get_session_results(db: Session, params: SessionResultsInput) -> ToolResult:
    session, meeting, year = _session(db, params.session_id)
    rows = db.execute(
        select(SessionResult, Driver, SessionEntry, Constructor.name)
        .join(SessionEntry, SessionResult.entry_id == SessionEntry.id)
        .join(Driver, SessionEntry.driver_id == Driver.id)
        .join(Constructor, SessionEntry.constructor_id == Constructor.id)
        .where(SessionEntry.session_id == params.session_id)
        .order_by(SessionResult.position.is_(None), SessionResult.position, SessionResult.id)
        .limit(params.limit)
    ).all()
    if not rows:
        raise ToolError(f"No results stored for {_label(meeting, year, session)}.")

    qualifying = session.type in (SessionType.QUALIFYING, SessionType.SPRINT_QUALIFYING)
    out, providers = [], set()
    for result, driver, entry, team in rows:
        providers.add(result.source_provider_id)
        row: dict[str, Any] = {
            "position": result.position,
            "driver": driver.full_name,
            "code": driver.code,
            "team": entry.team_display_name or team,
            "classification": result.classification.value,
        }
        if qualifying:
            row |= {
                "q1_s": seconds(result.q1_ms),
                "q2_s": seconds(result.q2_ms),
                "q3_s": seconds(result.q3_ms),
            }
        else:
            row |= {
                "grid": result.grid_position,
                "laps": result.laps_completed,
                "status": result.status_detail,
                "gap_to_winner_s": seconds(result.gap_to_leader_ms),
                "points": float(result.points) if result.points is not None else None,
            }
        out.append(row)
    caveats = []
    if not qualifying:
        caveats.append("gap_to_winner_s is only given for finishers on the lead lap.")
    return ToolResult(
        data={"session": _label(meeting, year, session), "results": out},
        sources=_sources(db, providers),
        caveats=caveats,
    )


# --------------------------------------------------------------------------- stint pace


class StintPaceInput(ToolInput):
    session_id: int = Field(description="From find_session")
    drivers: list[str] = Field(
        min_length=1,
        max_length=5,
        description="Driver codes or family names, e.g. ['NOR', 'Verstappen']",
    )


def _trend(points: list[tuple[int, int]]) -> float | None:
    """Least-squares slope of lap time (ms) vs tyre age, in seconds per lap."""
    if len(points) < MIN_LAPS_FOR_TREND:
        return None
    xs, ys = zip(*points, strict=True)
    mean_x, mean_y = statistics.fmean(xs), statistics.fmean(ys)
    var = sum((x - mean_x) ** 2 for x in xs)
    if var == 0:
        return None
    slope_ms = sum((x - mean_x) * (y - mean_y) for x, y in points) / var
    return round(slope_ms / 1000, 3)


def compare_stint_pace(db: Session, params: StintPaceInput) -> ToolResult:
    session, meeting, year = _session(db, params.session_id)
    coverage = _coverage(db, params.session_id)
    if coverage.get(Dataset.LAPS.value, {}).get("status") not in ("available", "partial"):
        raise ToolError(
            f"No lap timing stored for {_label(meeting, year, session)}. "
            "Lap-by-lap data exists from 2023 onwards."
        )

    entries = db.execute(
        select(SessionEntry, Driver)
        .join(Driver, SessionEntry.driver_id == Driver.id)
        .where(SessionEntry.session_id == params.session_id)
    ).all()

    def find(name: str) -> tuple[SessionEntry, Driver] | None:
        key = slugify(name)
        for entry, driver in entries:
            if (driver.code and driver.code.lower() == key) or key in (
                slugify(driver.family_name),
                slugify(driver.full_name),
            ):
                return entry, driver
        return None

    caveats = [PACE_METHOD]
    if coverage.get(Dataset.STINTS.value, {}).get("status") == CoverageStatus.PARTIAL.value:
        caveats.append(
            "Some provider stint records for this session were contradictory and are excluded."
        )
    providers: set[int] = set()
    results = []
    for name in params.drivers:
        found = find(name)
        if found is None:
            codes = ", ".join(sorted(d.code or d.family_name for _, d in entries))
            caveats.append(f"No driver '{name}' in this session. Entries: {codes}.")
            continue
        entry, driver = found
        stints = db.scalars(
            select(Stint).where(Stint.entry_id == entry.id).order_by(Stint.stint_number)
        ).all()
        laps = db.scalars(select(Lap).where(Lap.entry_id == entry.id)).all()
        providers |= {s.source_provider_id for s in stints} | {
            lap.source_provider_id for lap in laps
        }
        trusted = [s for s in stints if s.quality_status is QualityStatus.CONFIRMED]
        last_lap = max((lap.lap_number for lap in laps), default=0)

        stint_rows = []
        for stint in trusted:
            end = stint.lap_end or last_lap
            in_stint = [lap for lap in laps if stint.lap_start <= lap.lap_number <= end]
            usable = [
                lap
                for lap in in_stint
                if lap.lap_time_ms
                and not (lap.is_pit_in_lap or lap.is_pit_out_lap or lap.is_deleted)
            ]
            clean = clean_laps_of(usable)
            representative = len(clean) >= MIN_REPRESENTATIVE_LAPS
            times = [lap.lap_time_ms for lap in clean]
            age0 = stint.tyre_age_at_start or 0
            stint_rows.append(
                {
                    "stint": stint.stint_number,
                    "compound": stint.compound.value,
                    "laps": f"{stint.lap_start}-{end}",
                    "tyre_age_at_start": age0,
                    "clean_laps": len(clean),
                    "representative": representative,
                    "excluded_laps": len(in_stint) - len(clean),
                    "mean_s": seconds(round(statistics.fmean(times))) if times else None,
                    "median_s": seconds(round(statistics.median(times))) if times else None,
                    "best_s": seconds(min(times)) if times else None,
                    "trend_s_per_lap": _trend(
                        [
                            (age0 + lap.lap_number - stint.lap_start, lap.lap_time_ms)
                            for lap in clean
                        ]
                    )
                    if representative
                    else None,
                }
            )
        if len(trusted) < len(stints):
            caveats.append(
                f"{driver.full_name}: {len(stints) - len(trusted)} contradictory "
                "stint record(s) excluded."
            )
        results.append(
            {
                "driver": driver.full_name,
                "code": driver.code,
                "team": entry.team_display_name,
                "stints": stint_rows,
            }
        )

    if not results:
        raise ToolError("None of the requested drivers took part in this session. " + caveats[-1])
    return ToolResult(
        data={"session": _label(meeting, year, session), "drivers": results},
        sources=_sources(db, providers),
        caveats=caveats,
    )


# --------------------------------------------------------------------------- coverage


class CoverageInput(ToolInput):
    session_id: int = Field(description="From find_session")


COVERAGE_MEANING = {
    "available": "stored and consistent",
    "partial": "stored, but some provider rows were unusable or contradictory",
    "unavailable": "requested from the provider, none exists",
    "not_applicable": "does not exist for this kind of session",
}


def get_data_coverage(db: Session, params: CoverageInput) -> ToolResult:
    session, meeting, year = _session(db, params.session_id)
    coverage = _coverage(db, params.session_id)
    missing = [
        d.value
        for d in (Dataset.RESULTS, Dataset.LAPS, Dataset.STINTS, Dataset.PIT_STOPS)
        if d.value not in coverage
    ]
    return ToolResult(
        data={
            "session": _label(meeting, year, session),
            "datasets": coverage,
            "never_requested": missing,
            "meaning": COVERAGE_MEANING,
        },
        caveats=["'never_requested' datasets were not imported, so nothing can be said about them."]
        if missing
        else [],
    )


# --------------------------------------------------------------------------- registry

TOOLS: list[Tool] = [
    Tool(
        "find_session",
        "Find a session (race, qualifying, sprint, ...) by year and Grand Prix name, country, "
        "city or circuit. Returns its session_id and which datasets exist. Call this first.",
        FindSessionInput,
        find_session,
    ),
    Tool(
        "get_session_results",
        "Classification of a session: positions, drivers, teams, gaps, points, status; "
        "Q1/Q2/Q3 times for qualifying.",
        SessionResultsInput,
        get_session_results,
    ),
    Tool(
        "compare_stint_pace",
        "Per tyre stint: compound, clean-lap mean/median/best lap time and the lap-time trend "
        "per lap of tyre age, for 1-5 drivers in one session (2023 onwards).",
        StintPaceInput,
        compare_stint_pace,
    ),
    Tool(
        "get_data_coverage",
        "Which datasets exist for a session and how reliable they are. Use it to explain "
        "missing or partial data.",
        CoverageInput,
        get_data_coverage,
    ),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}

__all__ = ["TOOLS", "TOOLS_BY_NAME"]
