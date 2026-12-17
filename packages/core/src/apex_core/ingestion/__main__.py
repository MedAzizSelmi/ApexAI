"""Ingest real data into the database.

uv run python -m apex_core.ingestion jolpica 2025 --round 1
uv run python -m apex_core.ingestion jolpica 2025
uv run python -m apex_core.ingestion standings 1950 --to 2026   # standings only
"""

from __future__ import annotations

import argparse
import logging

from apex_core.domain.f1.enums import SessionType
from apex_core.ingestion.jobs import ingest_jolpica, ingest_jolpica_standings, ingest_openf1


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest F1 data into the Apex database.")
    parser.add_argument("provider", choices=["jolpica", "openf1", "standings"])
    parser.add_argument("year", type=int)
    parser.add_argument("--to", type=int, default=None, help="standings: last year (inclusive)")
    parser.add_argument("--round", type=int, dest="round_", default=None)
    parser.add_argument(
        "--sessions",
        nargs="+",
        default=["race"],
        choices=[t.value for t in SessionType if t is not SessionType.TESTING],
        help="OpenF1 only: which sessions to fetch timing data for (default: race)",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.provider == "standings":
        _standings(args.year, args.to or args.year)
        return
    if args.provider == "jolpica":
        result = ingest_jolpica(args.year, args.round_)
    else:
        result = ingest_openf1(
            args.year, args.round_, sessions=[SessionType(s) for s in args.sessions]
        )
    stats = result.report.as_stats() if result.report else {}

    print(f"\nIngestion run {result.run_id}: {result.status}")
    sources = stats.get("source_records", {})
    print(f"  source records: {sources.get('new', 0)} new, {sources.get('seen', 0)} already stored")
    print(f"  {'entity':<16}{'created':>9}{'updated':>9}{'unchanged':>11}{'skipped':>9}")
    for name, counts in stats.get("entities", {}).items():
        print(
            f"  {name:<16}{counts.get('created', 0):>9}{counts.get('updated', 0):>9}"
            f"{counts.get('unchanged', 0):>11}{counts.get('skipped', 0):>9}"
        )
    identity = stats.get("identity", {})
    if identity:
        print("\n  identity: " + ", ".join(f"{k} {v}" for k, v in identity.items()))
    if result.report and result.report.warnings:
        print(f"\n  {len(result.report.warnings)} warning(s):")
        for warning in result.report.warnings[:20]:
            print(f"   - {warning}")


def _standings(first: int, last: int) -> None:
    """Newest first; one run per season, so a failure leaves the rest intact."""
    failed = []
    for year in range(last, first - 1, -1):
        try:
            result = ingest_jolpica_standings(year)
        except Exception as exc:  # the run row records it; keep going with other seasons
            print(f"{year}: failed ({type(exc).__name__}: {str(exc)[:120]})")
            failed.append(year)
            continue
        counts = result.report.as_stats().get("entities", {}) if result.report else {}
        drivers = counts.get("driver_standing", {})
        teams = counts.get("constructor_standing", {})
        stored = sum(drivers.values()) + sum(teams.values())
        skipped = drivers.get("skipped", 0) + teams.get("skipped", 0)
        print(
            f"{year}: {result.status}, {stored} standings rows"
            + (f", {skipped} skipped" if skipped else "")
        )
        if result.status != "succeeded" or skipped:
            failed.append(year)
    print(f"\nDone. Seasons to check: {failed}" if failed else "\nDone: every season stored.")


if __name__ == "__main__":
    main()
