"""Historical importer (APEX-020): fill the database season by season, resumably.

    uv run python -m apex_core.ingestion.backfill plan
    uv run python -m apex_core.ingestion.backfill run            # in this terminal
    uv run python -m apex_core.ingestion.backfill run --celery   # in the background worker
    uv run python -m apex_core.ingestion.backfill status
    uv run python -m apex_core.ingestion.backfill report

Design:
- A *unit* is one provider-season. Units run newest season first (recent data is the most
  useful soonest), and for each season Jolpica always runs before OpenF1, because OpenF1's
  identity resolution links to what Jolpica created.
- Progress lives in `ingestion_runs`. A completed past season with a succeeded run is
  skipped on restart, so an interruption loses at most the unit in progress. The current
  season is always re-run (its data still changes); ingestion is idempotent, so that's safe.
- A failed unit doesn't stop the import: it's recorded, the same season's OpenF1 unit is
  skipped (its Jolpica foundation is missing), and the next season starts.
"""

from __future__ import annotations

import argparse
import logging
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import CoverageStatus, Dataset, RunStatus, SessionType
from apex_core.infrastructure.database.models import (
    F1Session,
    IngestionRun,
    Lap,
    Meeting,
    Season,
    SessionDataCoverage,
    SessionEntry,
)
from apex_core.infrastructure.database.session import SessionLocal
from apex_core.infrastructure.providers.jolpica import JolpicaClient
from apex_core.infrastructure.providers.openf1 import OpenF1Client
from apex_core.ingestion.jobs import JobResult, ingest_jolpica, ingest_openf1

logger = logging.getLogger(__name__)

JOLPICA, OPENF1 = "jolpica", "openf1"
DEFAULT_OPENF1_SESSIONS = (SessionType.QUALIFYING, SessionType.SPRINT, SessionType.RACE)

# Sustained throughput our limiters allow (see each client).
REQUESTS_PER_HOUR = {JOLPICA: 480, OPENF1: 28 * 60}


@dataclass(frozen=True, order=True)
class Unit:
    provider: str
    year: int

    @property
    def job(self) -> str:
        return f"{self.provider}.season"

    def __str__(self) -> str:
        return f"{self.provider} {self.year}"


@dataclass(frozen=True)
class BackfillConfig:
    jolpica_from: int = 1950
    jolpica_to: int | None = None  # None = current year
    openf1_from: int = 2023
    openf1_to: int | None = None
    openf1_sessions: tuple[SessionType, ...] = DEFAULT_OPENF1_SESSIONS
    force: bool = False  # re-run units that already succeeded

    def to_dict(self) -> dict:
        return {
            "jolpica_from": self.jolpica_from,
            "jolpica_to": self.jolpica_to,
            "openf1_from": self.openf1_from,
            "openf1_to": self.openf1_to,
            "openf1_sessions": [s.value for s in self.openf1_sessions],
            "force": self.force,
        }

    @classmethod
    def from_dict(cls, data: dict) -> BackfillConfig:
        data = dict(data)
        data["openf1_sessions"] = tuple(SessionType(s) for s in data.get("openf1_sessions", []))
        return cls(**data)


# --------------------------------------------------------------------------- planning


def plan_units(config: BackfillConfig, current_year: int) -> list[Unit]:
    """Newest season first; within a season, Jolpica before OpenF1."""
    jolpica_to = config.jolpica_to or current_year
    openf1_to = config.openf1_to or current_year
    units: list[Unit] = []
    for year in range(
        max(jolpica_to, openf1_to), min(config.jolpica_from, config.openf1_from) - 1, -1
    ):
        if config.jolpica_from <= year <= jolpica_to:
            units.append(Unit(JOLPICA, year))
        if config.openf1_from <= year <= openf1_to and year >= 2023:
            units.append(Unit(OPENF1, year))
    return units


def races_in(year: int) -> int:
    """Rough championship size by era, for request estimates only."""
    if year < 1960:
        return 8
    if year < 1980:
        return 13
    if year < 2004:
        return 16
    if year < 2016:
        return 19
    return 23


def estimate_requests(unit: Unit, sessions: Iterable[SessionType] = DEFAULT_OPENF1_SESSIONS) -> int:
    races = races_in(unit.year)
    if unit.provider == JOLPICA:

        def pages(rows: int) -> int:
            return max(1, math.ceil(rows / 100))

        results = pages(races * 24)
        qualifying = pages(races * 22 if unit.year >= 1994 else 0)
        sprints = pages(6 * 20 if unit.year >= 2021 else 0)
        return 1 + results + qualifying + sprints
    per_type = {SessionType.SPRINT: 6 if unit.year >= 2021 else 0}
    session_count = sum(per_type.get(t, races) for t in sessions)
    return 2 + 6 * session_count


def estimate_hours(units: Iterable[Unit], sessions: Iterable[SessionType]) -> dict[str, float]:
    sessions = tuple(sessions)
    totals: dict[str, int] = {JOLPICA: 0, OPENF1: 0}
    for unit in units:
        totals[unit.provider] += estimate_requests(unit, sessions)
    return {p: totals[p] / REQUESTS_PER_HOUR[p] for p in totals} | {
        f"{p}_requests": totals[p] for p in totals
    }


def latest_runs(db: Session) -> dict[Unit, IngestionRun]:
    """The most recent full-season run per unit (runs for a single round don't count)."""
    runs = db.scalars(
        select(IngestionRun)
        .where(IngestionRun.job.in_([f"{JOLPICA}.season", f"{OPENF1}.season"]))
        .order_by(IngestionRun.id)
    )
    latest: dict[Unit, IngestionRun] = {}
    for run in runs:
        params = run.params or {}
        if params.get("round") is not None or "year" not in params:
            continue
        latest[Unit(run.job.split(".")[0], int(params["year"]))] = run
    return latest


def is_done(unit: Unit, run: IngestionRun | None, current_year: int) -> bool:
    """A past season with a succeeded full-season run never needs re-importing."""
    return run is not None and run.status is RunStatus.SUCCEEDED and unit.year < current_year


def pending_units(
    units: list[Unit],
    runs: dict[Unit, IngestionRun],
    current_year: int,
    failed: set[Unit],
    force: bool = False,
) -> list[Unit]:
    pending = []
    for unit in units:
        if unit in failed:
            continue
        if unit.provider == OPENF1 and Unit(JOLPICA, unit.year) in failed:
            continue  # its foundation is missing this time round
        if not force and is_done(unit, runs.get(unit), current_year):
            continue
        pending.append(unit)
    return pending


# --------------------------------------------------------------------------- running


@dataclass
class BackfillSummary:
    completed: list[tuple[Unit, JobResult]] = field(default_factory=list)
    failed: list[tuple[Unit, str]] = field(default_factory=list)
    skipped_dependents: list[Unit] = field(default_factory=list)


class Backfill:
    def __init__(
        self,
        config: BackfillConfig | None = None,
        *,
        session_factory: Callable[[], Session] = SessionLocal,
        jolpica_factory: Callable[[], JolpicaClient] = JolpicaClient.create,
        openf1_factory: Callable[[], OpenF1Client] = OpenF1Client.create,
        current_year: int | None = None,
    ) -> None:
        self.config = config or BackfillConfig()
        self.session_factory = session_factory
        self.jolpica_factory = jolpica_factory
        self.openf1_factory = openf1_factory
        self.current_year = current_year or datetime.now(UTC).year

    def units(self) -> list[Unit]:
        return plan_units(self.config, self.current_year)

    def pending(
        self, failed: set[Unit] | None = None, *, force_done: set[Unit] | None = None
    ) -> list[Unit]:
        with self.session_factory() as db:
            runs = latest_runs(db)
        units = [u for u in self.units() if u not in (force_done or set())]
        return pending_units(units, runs, self.current_year, failed or set(), self.config.force)

    def run_unit(self, unit: Unit) -> JobResult:
        if unit.provider == JOLPICA:
            return ingest_jolpica(
                unit.year,
                session_factory=self.session_factory,
                client_factory=self.jolpica_factory,
            )
        return ingest_openf1(
            unit.year,
            sessions=self.config.openf1_sessions,
            session_factory=self.session_factory,
            client_factory=self.openf1_factory,
        )

    def run(
        self,
        *,
        max_units: int | None = None,
        on_progress: Callable[[Unit, str, int, int], None] | None = None,
    ) -> BackfillSummary:
        summary = BackfillSummary()
        failed: set[Unit] = set()
        finished: set[Unit] = set()  # with --force, don't loop on units already run now
        total = len(self.pending())
        while max_units is None or len(summary.completed) + len(summary.failed) < max_units:
            pending = self.pending(failed, force_done=finished)
            if not pending:
                break
            unit = pending[0]
            position = len(summary.completed) + len(summary.failed) + 1
            if on_progress:
                on_progress(unit, "started", position, total)
            try:
                result = self.run_unit(unit)
            except Exception as exc:  # recorded on the run row by the job; keep going
                failed.add(unit)
                summary.failed.append((unit, f"{type(exc).__name__}: {exc}"))
                if unit.provider == JOLPICA and Unit(OPENF1, unit.year) in self.units():
                    summary.skipped_dependents.append(Unit(OPENF1, unit.year))
                if on_progress:
                    on_progress(unit, "failed", position, total)
                continue
            finished.add(unit)
            summary.completed.append((unit, result))
            if on_progress:
                on_progress(unit, "succeeded", position, total)
        return summary


# --------------------------------------------------------------------------- status and quality


def unit_states(backfill: Backfill) -> list[tuple[Unit, str, IngestionRun | None]]:
    with backfill.session_factory() as db:
        runs = latest_runs(db)
        rows = []
        for unit in backfill.units():
            run = runs.get(unit)
            if is_done(unit, run, backfill.current_year):
                state = "done"
            elif run is None:
                state = "pending"
            elif run.status is RunStatus.SUCCEEDED:
                state = "refresh"  # current season: re-run every time
            else:
                state = run.status.value  # failed / running
            rows.append((unit, state, run))
        return rows


def quality_report(db: Session, years: Iterable[int]) -> list[dict]:
    """Per season: what's stored, and where the data is incomplete or held."""
    years = sorted(set(years), reverse=True)
    if not years:
        return []

    def per_year(query) -> dict[int, int]:
        return {year: n for year, n in db.execute(query)}

    meetings = per_year(
        select(Season.year, func.count(Meeting.id))
        .join(Meeting, Meeting.season_id == Season.id)
        .where(Season.year.in_(years))
        .group_by(Season.year)
    )
    coverage_rows = db.execute(
        select(Season.year, SessionDataCoverage.dataset, SessionDataCoverage.status, func.count())
        .join(F1Session, SessionDataCoverage.session_id == F1Session.id)
        .join(Meeting, F1Session.meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year.in_(years))
        .group_by(Season.year, SessionDataCoverage.dataset, SessionDataCoverage.status)
    ).all()
    laps = per_year(
        select(Season.year, func.count(Lap.id))
        .join(SessionEntry, Lap.entry_id == SessionEntry.id)
        .join(F1Session, SessionEntry.session_id == F1Session.id)
        .join(Meeting, F1Session.meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year.in_(years))
        .group_by(Season.year)
    )
    held: dict[int, int] = {}
    for unit, run in latest_runs(db).items():
        if unit.year in years and run.warnings:
            held[unit.year] = held.get(unit.year, 0) + sum(
                1 for w in run.warnings if w.startswith("identity held")
            )

    report = []
    for year in years:
        cov = [(d, s, n) for y, d, s, n in coverage_rows if y == year]
        report.append(
            {
                "year": year,
                "meetings": meetings.get(year, 0),
                "sessions_with_results": sum(
                    n for d, s, n in cov if d is Dataset.RESULTS and s is CoverageStatus.AVAILABLE
                ),
                "laps": laps.get(year, 0),
                "partial_datasets": sum(n for _, s, n in cov if s is CoverageStatus.PARTIAL),
                "unavailable_datasets": sum(
                    n for _, s, n in cov if s is CoverageStatus.UNAVAILABLE
                ),
                "held_identities": held.get(year, 0),
            }
        )
    return report


# --------------------------------------------------------------------------- CLI


def _config_from(args: argparse.Namespace) -> BackfillConfig:
    return BackfillConfig(
        jolpica_from=args.jolpica_from,
        jolpica_to=args.jolpica_to,
        openf1_from=args.openf1_from,
        openf1_to=args.openf1_to,
        openf1_sessions=tuple(SessionType(s) for s in args.sessions),
        force=getattr(args, "force", False),
    )


def _print_plan(backfill: Backfill) -> None:
    pending = backfill.pending()
    sessions = backfill.config.openf1_sessions
    est = estimate_hours(pending, sessions)
    print(f"\n{len(pending)} of {len(backfill.units())} units to run (newest first):")
    for unit in pending[:12]:
        print(f"  {unit!s:<14} ~{estimate_requests(unit, sessions)} requests")
    if len(pending) > 12:
        print(f"  ... and {len(pending) - 12} more, down to {pending[-1]}")
    print(
        f"\nEstimated: Jolpica ~{est['jolpica_requests']} requests (~{est['jolpica']:.1f} h), "
        f"OpenF1 ~{est['openf1_requests']} requests (~{est['openf1'] * 60:.0f} min)."
    )
    total = est["jolpica"] + est["openf1"]
    print(f"Units run one at a time, so expect roughly the sum: ~{total:.1f} h.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Historical importer (APEX-020).")
    parser.add_argument("command", choices=["plan", "run", "status", "report"])
    parser.add_argument("--jolpica-from", type=int, default=1950)
    parser.add_argument("--jolpica-to", type=int, default=None)
    parser.add_argument("--openf1-from", type=int, default=2023)
    parser.add_argument("--openf1-to", type=int, default=None)
    parser.add_argument(
        "--sessions",
        nargs="+",
        default=[s.value for s in DEFAULT_OPENF1_SESSIONS],
        choices=[t.value for t in SessionType if t is not SessionType.TESTING],
    )
    parser.add_argument("--max-units", type=int, default=None, help="stop after N units")
    parser.add_argument("--force", action="store_true", help="re-run seasons already done")
    parser.add_argument("--celery", action="store_true", help="run in the background worker")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apex_core.ingestion.jobs").setLevel(logging.WARNING)

    backfill = Backfill(_config_from(args))

    if args.command == "plan":
        _print_plan(backfill)

    elif args.command == "status":
        states = unit_states(backfill)
        counts: dict[str, int] = {}
        for _, state, _ in states:
            counts[state] = counts.get(state, 0) + 1
        print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
        for unit, state, run in states:
            if state != "done":
                when = run.finished_at.strftime("%Y-%m-%d %H:%M") if run and run.finished_at else ""
                error = f"  {run.error[:80]}" if run and run.error else ""
                print(f"  {unit!s:<14} {state:<8} {when}{error}")

    elif args.command == "report":
        with SessionLocal() as db:
            rows = quality_report(db, [u.year for u in backfill.units()])
        print(
            f"\n{'year':<6}{'meetings':>9}{'w/ results':>11}{'laps':>9}"
            f"{'partial':>9}{'unavail.':>9}{'held':>6}"
        )
        for r in rows:
            if r["meetings"] == 0:
                continue
            print(
                f"{r['year']:<6}{r['meetings']:>9}{r['sessions_with_results']:>11}{r['laps']:>9}"
                f"{r['partial_datasets']:>9}{r['unavailable_datasets']:>9}{r['held_identities']:>6}"
            )

    elif args.celery:
        from apex_worker.tasks import backfill_step  # worker package is optional for core

        task = backfill_step.delay(backfill.config.to_dict(), args.max_units)
        print(
            f"Backfill started in the worker (task {task.id}). Follow it with: ... backfill status"
        )

    else:
        _print_plan(backfill)
        started = time.monotonic()

        def progress(unit: Unit, event: str, position: int, total: int) -> None:
            elapsed = (time.monotonic() - started) / 60
            print(
                f"[{position}/{total}] {unit!s:<14} {event:<9} ({elapsed:.0f} min elapsed)",
                flush=True,
            )

        summary = backfill.run(max_units=args.max_units, on_progress=progress)
        print(f"\nDone: {len(summary.completed)} succeeded, {len(summary.failed)} failed.")
        for unit, error in summary.failed:
            print(f"  FAILED {unit}: {error}")
        for unit in summary.skipped_dependents:
            print(f"  skipped {unit} (its Jolpica season failed)")
        print("Run it again any time: finished seasons are skipped.")


if __name__ == "__main__":
    main()
