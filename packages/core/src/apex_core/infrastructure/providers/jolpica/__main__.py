"""Fetch real data from Jolpica and print what the adapter produced. Writes nothing.

uv run python -m apex_core.infrastructure.providers.jolpica 2026 --round 1
"""

from __future__ import annotations

import argparse
import logging

from apex_core.domain.f1.enums import SessionType
from apex_core.domain.f1.schemas import (
    MeetingRecord,
    SessionRecord,
    SessionResultRecord,
)
from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("year", type=int)
    parser.add_argument("--round", type=int, dest="round_", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    client = JolpicaClient.create()
    try:
        batch = JolpicaAdapter(client).fetch_season(args.year, args.round_)
    finally:
        client.close()

    print(f"\nJolpica {args.year}" + (f" round {args.round_}" if args.round_ else ""))
    for name, count in batch.summary().items():
        print(f"  {name:<22} {count}")

    for meeting in batch.of_type(MeetingRecord)[:3]:
        print(
            f"\n  R{meeting.round} {meeting.name} "
            f"({meeting.format}, {meeting.start_date}..{meeting.end_date})"
        )
        for session in batch.of_type(SessionRecord):
            if session.meeting == meeting.source:
                print(f"     {session.type:<18} {session.scheduled_start_at}  {session.status}")

    podium = [
        r
        for r in batch.of_type(SessionResultRecord)
        if r.session.external_id.endswith(f"/{SessionType.RACE}") and r.position in (1, 2, 3)
    ]
    for result in sorted(podium, key=lambda r: (r.session.external_id, r.position))[:6]:
        gap = f"+{result.gap_to_leader_ms / 1000:.3f}s" if result.gap_to_leader_ms else ""
        print(
            f"  {result.session.external_id:<16} P{result.position} "
            f"{result.driver.external_id} {gap}"
        )

    if batch.warnings:
        print("\n  Warnings:")
        for warning in batch.warnings:
            print(f"   - {warning}")


if __name__ == "__main__":
    main()
