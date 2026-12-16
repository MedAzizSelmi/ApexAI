"""Fetch real data from OpenF1 and print what the adapter produced. Writes nothing.

uv run python -m apex_core.infrastructure.providers.openf1 2025 --round 1
"""

from __future__ import annotations

import argparse
import logging

from apex_core.domain.f1.enums import SessionType
from apex_core.domain.f1.schemas import LapRecord, StintRecord
from apex_core.infrastructure.providers.openf1 import OpenF1Adapter, OpenF1Client


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("year", type=int)
    parser.add_argument("--round", type=int, dest="round_", default=None)
    parser.add_argument(
        "--sessions",
        nargs="+",
        default=["race"],
        choices=[t.value for t in SessionType if t is not SessionType.TESTING],
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    client = OpenF1Client.create()
    try:
        batch = OpenF1Adapter(client).fetch_season(
            args.year, args.round_, sessions=[SessionType(s) for s in args.sessions]
        )
    finally:
        client.close()

    print(f"\nOpenF1 {args.year}" + (f" round {args.round_}" if args.round_ else ""))
    for name, count in batch.summary().items():
        print(f"  {name:<22} {count}")

    laps = [lap for lap in batch.of_type(LapRecord) if lap.lap_time_ms]
    if laps:
        fastest = min(laps, key=lambda lap: lap.lap_time_ms)
        print(
            f"\n  Fastest lap: car #{fastest.driver.external_id}, lap {fastest.lap_number}, "
            f"{fastest.lap_time_ms / 1000:.3f}s (session {fastest.session.external_id})"
        )
    stints = batch.of_type(StintRecord)
    if stints:
        compounds = sorted({s.compound.value for s in stints})
        print(f"  Compounds used: {', '.join(compounds)}")
    for obs in batch.coverage[:12]:
        print(f"  coverage {obs.session.external_id:<6} {obs.dataset:<13} {obs.record_count}")
    if batch.warnings:
        print(f"\n  {len(batch.warnings)} warning(s):")
        for warning in batch.warnings[:20]:
            print(f"   - {warning}")


if __name__ == "__main__":
    main()
