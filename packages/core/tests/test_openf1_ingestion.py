"""Cross-provider ingestion: OpenF1 timing data joins the entities Jolpica created.

Scenario: the 2023 Austrian GP. Jolpica provides the structure and results, OpenF1 the
laps, stints, pit stops, race control and weather. Both batches are isolated to test-only
providers and year 2099 (see ingestion_helpers.py), and every test is rolled back.
"""

import httpx
import pytest
from apex_core.domain.f1.enums import CoverageStatus, Dataset, SessionType
from apex_core.infrastructure.database.models import (
    Constructor,
    Driver,
    F1Session,
    Lap,
    Meeting,
    PitStop,
    Provider,
    RaceControlMessage,
    Season,
    SessionDataCoverage,
    SessionEntry,
    Stint,
    WeatherSample,
)
from apex_core.infrastructure.providers.openf1 import OpenF1Adapter, OpenF1Client
from apex_core.ingestion import IngestionPipeline
from apex_core.ingestion.report import Outcome
from conftest import new_session
from ingestion_helpers import TEST_PROVIDERS, isolate
from jolpica_helpers import AFTER_2023, fake_jolpica_batch
from openf1_helpers import FakeOpenF1, fake_openf1_batch, load
from sqlalchemy import func, select

JOLPICA, OPENF1 = TEST_PROVIDERS["jolpica"], TEST_PROVIDERS["openf1"]


@pytest.fixture
def jolpica_batch(load_fixture):
    return isolate(fake_jolpica_batch(load_fixture))


@pytest.fixture
def openf1_batch():
    return isolate(fake_openf1_batch())


def ingest(connection, batch):
    with new_session(connection) as db:
        report = IngestionPipeline(db).ingest(batch)
        db.commit()
    return report


def scalar(connection, query):
    with new_session(connection) as db:
        return db.scalar(query)


def austria_race_id(db) -> int:
    return db.scalar(
        select(F1Session.id)
        .join(Meeting, F1Session.meeting_id == Meeting.id)
        .join(Season, Meeting.season_id == Season.id)
        .where(Season.year == 2099, Meeting.round == 9, F1Session.type == SessionType.RACE)
    )


# --------------------------------------------------------------------------- the happy path


def test_openf1_links_to_jolpica_entities_instead_of_duplicating(
    connection, jolpica_batch, openf1_batch
):
    ingest(connection, jolpica_batch)
    report = ingest(connection, openf1_batch)

    identity = report.identity
    assert identity["meeting:linked"] == 22  # computed rounds match Jolpica's
    assert identity["session:linked"] >= 110
    # #1, #16, #4 confirmed by car number + code. #99 never raced: new, unless a driver of
    # the same name already exists in this database (then the name rule links to it).
    assert identity["driver:linked"] >= 3
    assert identity["driver:linked"] + identity["driver:new"] == 4
    # "Red Bull Racing" -> Jolpica's "Red Bull", Ferrari, McLaren; the test team as for #99.
    assert identity["constructor:linked"] >= 3
    assert identity["constructor:linked"] + identity["constructor:new"] == 4

    with new_session(connection) as db:
        meetings = db.scalar(
            select(func.count())
            .select_from(Meeting)
            .join(Season, Meeting.season_id == Season.id)
            .where(Season.year == 2099)
        )
        assert meetings == 22  # no duplicate weekends
        verstappens = db.scalar(
            select(func.count()).select_from(Driver).where(Driver.family_name == "Verstappen")
        )
        red_bulls = db.scalars(
            select(Constructor.name).where(Constructor.name.like("Red Bull%"))
        ).all()
        assert verstappens >= 1 and "Red Bull Racing" not in red_bulls


def test_timing_data_attaches_to_the_canonical_race_entries(
    connection, jolpica_batch, openf1_batch
):
    ingest(connection, jolpica_batch)
    ingest(connection, openf1_batch)

    with new_session(connection) as db:
        race_id = austria_race_id(db)
        rows = db.execute(
            select(Driver.family_name, func.count(Lap.id))
            .join(SessionEntry, Lap.entry_id == SessionEntry.id)
            .join(Driver, SessionEntry.driver_id == Driver.id)
            .where(SessionEntry.session_id == race_id)
            .group_by(Driver.family_name)
        ).all()
        assert dict(rows) == {"Verstappen": 5, "Leclerc": 5, "Norris": 5}

        # Jolpica's entry, enriched (never overwritten) with OpenF1's team colour.
        entry = db.scalars(
            select(SessionEntry)
            .join(Driver, SessionEntry.driver_id == Driver.id)
            .where(SessionEntry.session_id == race_id, Driver.family_name == "Verstappen")
        ).one()
        assert entry.team_colour == "3671C6"
        assert entry.team_display_name == "Red Bull"  # Jolpica's value kept
        jolpica_id = db.scalar(select(Provider.id).where(Provider.slug == JOLPICA))
        assert entry.source_provider_id == jolpica_id

        pit_in = db.scalar(
            select(Lap.is_pit_in_lap)
            .join(SessionEntry, Lap.entry_id == SessionEntry.id)
            .join(Driver, SessionEntry.driver_id == Driver.id)
            .where(
                SessionEntry.session_id == race_id,
                Driver.family_name == "Leclerc",
                Lap.lap_number == 3,
            )
        )
        assert pit_in is True
        for model, expected in ((Stint, 4), (PitStop, 1)):
            stored = db.scalar(
                select(func.count())
                .select_from(model)
                .join(SessionEntry, model.entry_id == SessionEntry.id)
                .where(SessionEntry.session_id == race_id)
            )
            assert stored == expected
        assert (
            db.scalar(
                select(func.count())
                .select_from(RaceControlMessage)
                .where(RaceControlMessage.session_id == race_id)
            )
            == 4
        )
        assert (
            db.scalar(
                select(func.count())
                .select_from(WeatherSample)
                .where(WeatherSample.session_id == race_id)
            )
            == 3
        )


def test_coverage_combines_both_providers(connection, jolpica_batch, openf1_batch):
    ingest(connection, jolpica_batch)
    ingest(connection, openf1_batch)
    with new_session(connection) as db:
        rows = db.execute(
            select(
                SessionDataCoverage.dataset,
                SessionDataCoverage.status,
                SessionDataCoverage.record_count,
            ).where(SessionDataCoverage.session_id == austria_race_id(db))
        ).all()
    coverage = {d: (s, n) for d, s, n in rows}
    assert coverage[Dataset.RESULTS] == (CoverageStatus.AVAILABLE, 20)  # Jolpica
    # OpenF1: one impossible lap (lap 0) and one inverted stint were rejected, so those
    # datasets are only partially reliable; the pit-stop data was clean.
    assert coverage[Dataset.LAPS] == (CoverageStatus.PARTIAL, 15)
    assert coverage[Dataset.STINTS] == (CoverageStatus.PARTIAL, 4)
    assert coverage[Dataset.PIT_STOPS] == (CoverageStatus.AVAILABLE, 1)


def test_reingesting_openf1_changes_nothing(connection, jolpica_batch, openf1_batch):
    ingest(connection, jolpica_batch)
    ingest(connection, openf1_batch)
    again = ingest(connection, openf1_batch)
    assert again.total(Outcome.CREATED) == 0
    assert again.total(Outcome.UPDATED) == 0
    assert again.counts["lap"]["unchanged"] == 15


# --------------------------------------------------------------------------- never guess


def test_meeting_with_contradicting_dates_is_held(connection, jolpica_batch):
    meetings = load("meetings_2023.json")
    for meeting in meetings:
        if meeting["meeting_key"] == 1215:  # Austria, moved a week later
            meeting["date_start"] = "2023-07-07T11:30:00+00:00"
            meeting["date_end"] = "2023-07-09T15:00:00+00:00"
    openf1_batch = isolate(fake_openf1_batch(overrides={"meetings": meetings}))

    ingest(connection, jolpica_batch)
    report = ingest(connection, openf1_batch)

    assert report.identity["meeting:held"] == 1
    assert any("dates disagree" in w for w in report.warnings)
    assert report.counts["lap"]["skipped"] == 15  # nothing attached to the wrong race
    assert report.counts["meeting"].get("created", 0) == 0


def test_car_number_with_the_wrong_name_is_held(connection, jolpica_batch):
    drivers = load("drivers_9155.json")
    for driver in drivers:
        if driver.get("driver_number") == 16:
            driver.update(first_name="Liam", last_name="Lawson", name_acronym="LAW")
    openf1_batch = isolate(fake_openf1_batch(overrides={"drivers": drivers}))

    ingest(connection, jolpica_batch)
    report = ingest(connection, openf1_batch)

    assert report.identity["driver:held"] == 1
    held = next(w for w in report.warnings if "identity held" in w)
    assert "Leclerc" in held and "Lawson" in held
    # One aggregated warning for the held driver's laps, not one per lap.
    lap_warnings = [w for w in report.warnings if "lap skipped" in w]
    assert len(lap_warnings) == 1 and lap_warnings[0].startswith("5 lap skipped")


def test_openf1_first_then_jolpica_does_not_duplicate_drivers(
    connection, jolpica_batch, openf1_batch
):
    """Reverse order: Jolpica must recognise the drivers OpenF1 already created.

    Counted relative to the database's state, because the name rule also (correctly)
    links to real drivers that may already be stored.
    """

    def leclercs() -> int:
        return scalar(
            connection,
            select(func.count()).select_from(Driver).where(Driver.family_name == "Leclerc"),
        )

    before = leclercs()
    ingest(connection, openf1_batch)
    after_openf1 = leclercs()
    report = ingest(connection, jolpica_batch)

    assert after_openf1 - before <= 1  # at most one new Leclerc
    assert leclercs() == after_openf1  # Jolpica created no second one
    assert report.identity["driver:linked"] >= 3


# --------------------------------------------------------------------------- driver swaps


def test_mid_season_driver_swap_does_not_block_team_identity(connection, load_fixture):
    """Regression (live 2026 data): sister teams swapping drivers were held.

    Simulated swap: Leclerc races for Red Bull in the Baku sprint (Jolpica), and OpenF1
    lists him under "Red Bull Racing" there but under "Ferrari" in Austria. Asking
    "which team did this driver race for at this meeting?" per pair links both teams.
    """
    import httpx
    from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient
    from apex_core.infrastructure.providers.openf1 import OpenF1Adapter, OpenF1Client
    from jolpica_helpers import AFTER_2023, FakeJolpica
    from openf1_helpers import FakeOpenF1

    jolpica = FakeJolpica(load_fixture)
    for race in jolpica.tables["2023/sprint/"][1]:
        for row in race["SprintResults"]:
            if row["Driver"]["driverId"] == "leclerc":
                row["Constructor"] = {
                    "constructorId": "red_bull",
                    "name": "Red Bull",
                    "nationality": "Austrian",
                }
    jolpica_batch = JolpicaAdapter(
        JolpicaClient.create(
            transport=httpx.MockTransport(jolpica.handler), sleep=lambda s: None, clock=lambda: 0.0
        )
    ).fetch_season(2023, now=AFTER_2023)

    baku_sprint = next(
        s["session_key"]
        for s in load("sessions_2023.json")
        if s["meeting_key"] == 1304 and s["session_name"] == "Sprint"
    )
    baku_drivers = [
        d | {"session_key": baku_sprint, "team_name": "Red Bull Racing"}
        for d in load("drivers_9155.json")
        if d.get("driver_number") in (1, 16)
    ]
    server = FakeOpenF1(extra={baku_sprint: {"drivers": baku_drivers}})
    openf1_batch = OpenF1Adapter(
        OpenF1Client.create(
            transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
        )
    ).fetch_season(2023, sessions=[SessionType.RACE, SessionType.SPRINT], now=AFTER_2023)

    ingest(connection, isolate(jolpica_batch))
    report = ingest(connection, isolate(openf1_batch))

    assert report.identity.get("constructor:held", 0) == 0
    assert not [w for w in report.warnings if "identity held" in w]
    with new_session(connection) as db:
        from apex_core.infrastructure.database.models import ExternalId

        linked = dict(
            db.execute(
                select(ExternalId.external_id, Constructor.name)
                .join(Constructor, Constructor.id == ExternalId.entity_id)
                .join(Provider, Provider.id == ExternalId.provider_id)
                .where(Provider.slug == OPENF1, ExternalId.entity_type == "constructor")
            ).all()
        )
    assert linked["red-bull-racing"] == "Red Bull"
    assert linked["ferrari"] == "Ferrari"


def test_qualifying_without_pit_data_is_not_applicable(connection, jolpica_batch):
    """Live 2026 data: 18 qualifying sessions had no pit data, reported as 'unavailable'."""
    from apex_core.domain.f1.enums import CoverageStatus as CS

    server = FakeOpenF1()  # only the race has data; qualifying returns nothing
    batch = OpenF1Adapter(
        OpenF1Client.create(
            transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
        )
    ).fetch_season(2023, 9, sessions=[SessionType.RACE, SessionType.QUALIFYING], now=AFTER_2023)
    ingest(connection, jolpica_batch)
    ingest(connection, isolate(batch))
    with new_session(connection) as db:
        rows = db.execute(
            select(F1Session.type, SessionDataCoverage.dataset, SessionDataCoverage.status)
            .join(F1Session, SessionDataCoverage.session_id == F1Session.id)
            .join(Meeting, F1Session.meeting_id == Meeting.id)
            .join(Season, Meeting.season_id == Season.id)
            .where(Season.year == 2099, Meeting.round == 9)
        ).all()
    coverage = {(t.value, d.value): s for t, d, s in rows}
    assert coverage[("qualifying", "pit_stops")] is CS.NOT_APPLICABLE
    assert coverage[("qualifying", "laps")] is CS.UNAVAILABLE  # laps *should* exist: a real gap
    assert coverage[("race", "pit_stops")] is CS.AVAILABLE
