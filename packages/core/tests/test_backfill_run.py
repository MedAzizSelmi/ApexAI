"""End-to-end importer runs against the fake servers.

Requests for season 2098 are answered with the 2023 fixtures, so run bookkeeping (which is
keyed by year) never collides with real imports in the database. Everything is rolled back.
"""

import json
from pathlib import Path

import httpx
import pytest
from apex_core.domain.f1.enums import RunStatus, SessionType
from apex_core.infrastructure.database.models import IngestionRun, Provider
from apex_core.infrastructure.providers.jolpica import JolpicaClient
from apex_core.infrastructure.providers.openf1 import OpenF1Client
from apex_core.ingestion.backfill import (
    JOLPICA,
    OPENF1,
    Backfill,
    BackfillConfig,
    Unit,
    latest_runs,
    quality_report,
)
from conftest import new_session
from jolpica_helpers import FakeJolpica
from openf1_helpers import FakeOpenF1
from sqlalchemy import select

FIXTURES = Path(__file__).parent / "fixtures"
YEAR = 2098


def load(rel):
    return json.loads((FIXTURES / rel).read_text(encoding="utf-8"))


def jolpica_factory():
    server = FakeJolpica(load)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).replace(f"/{YEAR}/", "/2023/")
        return server.handler(httpx.Request("GET", url))

    return lambda: JolpicaClient.create(
        transport=httpx.MockTransport(handler), sleep=lambda s: None, clock=lambda: 0.0
    )


def openf1_factory():
    server = FakeOpenF1()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).replace(f"year={YEAR}", "year=2023")
        return server.handler(httpx.Request("GET", url))

    return lambda: OpenF1Client.create(
        transport=httpx.MockTransport(handler), sleep=lambda s: None, clock=lambda: 0.0
    )


def make_backfill(connection, **overrides) -> Backfill:
    config = BackfillConfig(
        jolpica_from=YEAR,
        jolpica_to=YEAR,
        openf1_from=YEAR,
        openf1_to=YEAR,
        openf1_sessions=(SessionType.RACE,),
    )
    return Backfill(
        config,
        session_factory=lambda: new_session(connection),
        jolpica_factory=overrides.get("jolpica", jolpica_factory()),
        openf1_factory=overrides.get("openf1", openf1_factory()),
        current_year=YEAR + 1,  # 2098 is a finished season
    )


def test_import_runs_jolpica_then_openf1_and_records_both(connection):
    summary = make_backfill(connection).run()
    assert [str(u) for u, _ in summary.completed] == [f"jolpica {YEAR}", f"openf1 {YEAR}"]
    assert summary.failed == []
    with new_session(connection) as db:
        runs = latest_runs(db)
        assert runs[Unit(JOLPICA, YEAR)].status is RunStatus.SUCCEEDED
        assert runs[Unit(OPENF1, YEAR)].status is RunStatus.SUCCEEDED


def test_finished_seasons_are_skipped_on_restart(connection):
    make_backfill(connection).run()
    again = make_backfill(connection)
    assert again.pending() == []
    assert again.run().completed == []


def test_a_failed_season_is_recorded_and_its_openf1_import_skipped(connection):
    def broken():
        raise ConnectionError("jolpica unreachable")

    summary = make_backfill(connection, jolpica=broken).run()
    assert [str(u) for u, _ in summary.failed] == [f"jolpica {YEAR}"]
    assert summary.skipped_dependents == [Unit(OPENF1, YEAR)]
    assert summary.completed == []
    with new_session(connection) as db:
        run = latest_runs(db)[Unit(JOLPICA, YEAR)]
        assert run.status is RunStatus.FAILED
        assert "jolpica unreachable" in run.error

    # Next time, the failed season is simply retried.
    assert make_backfill(connection).pending()[0] == Unit(JOLPICA, YEAR)


def test_round_only_runs_do_not_count_as_a_finished_season(connection):
    with new_session(connection) as db:
        provider_id = db.scalar(select(Provider.id).where(Provider.slug == "jolpica"))
        db.add(
            IngestionRun(
                provider_id=provider_id,
                job="jolpica.season",
                params={"year": YEAR, "round": 1},
                status=RunStatus.SUCCEEDED,
            )
        )
        db.commit()
    assert Unit(JOLPICA, YEAR) in make_backfill(connection).pending()


def test_quality_report_summarises_a_season(connection):
    make_backfill(connection).run()
    with new_session(connection) as db:
        (row,) = quality_report(db, [2023])
    assert row["meetings"] >= 22
    assert row["sessions_with_results"] >= 3  # race, qualifying and sprint in the fixtures
    assert row["laps"] >= 15
    assert row["partial_datasets"] >= 2  # the fixture's rejected lap and stint
    assert row["held_identities"] == 0


@pytest.mark.parametrize("max_units", [1])
def test_max_units_stops_early(connection, max_units):
    summary = make_backfill(connection).run(max_units=max_units)
    assert len(summary.completed) == 1
