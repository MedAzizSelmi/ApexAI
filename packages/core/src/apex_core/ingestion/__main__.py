"""Ingest real data into the database.

uv run python -m apex_core.ingestion jolpica 2025 --round 1
uv run python -m apex_core.ingestion jolpica 2025
"""

from __future__ import annotations

import argparse
import logging

from apex_core.domain.f1.enums import SessionType
from apex_core.ingestion.jobs import ingest_jolpica, ingest_openf1


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest F1 data into the Apex database.")
    parser.add_argument("provider", choices=["jolpica", "openf1"])
    parser.add_argument("year", type=int)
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


if __name__ == "__main__":
    main()
