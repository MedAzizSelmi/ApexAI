"""End-to-end adapter test against a fake Jolpica server built from real recordings.

The fake server paginates by *row* with a small page size, exactly like the real API,
so races are deliberately split across pages.
"""

import copy
import math

import httpx
import pytest
from apex_core.domain.f1.enums import SessionType
from apex_core.domain.f1.schemas import (
    ConstructorStandingRecord,
    DriverRecord,
    DriverStandingRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
)
from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient
from apex_core.infrastructure.providers.jolpica.client import merge_races
from apex_core.infrastructure.providers.jolpica.mapper import map_results
from apex_core.infrastructure.providers.jolpica.schemas import JMRData
from jolpica_helpers import AFTER_2023, FakeJolpica, pages_from


@pytest.fixture
def server(load_fixture):
    return FakeJolpica(load_fixture)


@pytest.fixture
def batch(server):
    client = JolpicaClient.create(
        transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
    )
    return JolpicaAdapter(client).fetch_season(2023, now=AFTER_2023)


def test_pagination_follows_every_page(server, batch):
    standings = math.ceil(9 / 7) + math.ceil(4 / 7)  # driver rows span 2 pages
    expected = math.ceil(22 / 7) + 3 * math.ceil(20 / 7) + standings
    assert len(server.requests) == len(batch.responses) == expected
    offsets = [o for path, _, o in server.requests if path == "2023/results/"]
    assert offsets == [0, 7, 14]
    assert [o for path, _, o in server.requests if path == "2023/driverstandings/"] == [0, 7]


def test_standings_are_mapped_with_their_round_and_bad_rows_dropped(batch):
    drivers = batch.of_type(DriverStandingRecord)
    by_id = {r.driver.external_id: r for r in drivers}
    assert len(drivers) == 8  # 9 rows, the one without points rejected
    assert by_id["max_verstappen"].position == 1 and by_id["max_verstappen"].points == 229
    assert by_id["max_verstappen"].after_meeting.external_id == "2023/9"
    assert by_id["russell"].position is None  # excluded ("D"), still has points
    assert "stroll" not in by_id
    assert any("DriverStandings" in w and "(stroll) rejected" in w for w in batch.warnings)
    constructors = batch.of_type(ConstructorStandingRecord)
    assert [c.constructor.external_id for c in constructors][:2] == ["red_bull", "aston_martin"]


def test_races_split_across_pages_are_complete(batch):
    results = batch.of_type(SessionResultRecord)
    per_session = {}
    for r in results:
        per_session[r.session.external_id] = per_session.get(r.session.external_id, 0) + 1
    assert per_session == {"2023/9/race": 20, "2023/13/qualifying": 20, "2023/4/sprint": 20}


def test_results_reference_sessions_from_the_schedule(batch):
    """Referential integrity inside one batch: nothing points at a session we don't have."""
    sessions = {s.source for s in batch.of_type(SessionRecord)}
    for record in batch.of_type(SessionResultRecord) + batch.of_type(SessionEntryRecord):
        assert record.session in sessions


def test_every_record_traces_back_to_a_response(batch):
    fingerprints = {raw.request_fingerprint for raw in batch.responses}
    assert len(fingerprints) == len(batch.responses)
    assert all(r.provenance.source_fingerprint in fingerprints for r in batch.records)
    assert {r.provenance.provider for r in batch.records} == {"jolpica"}


def test_entities_are_deduplicated_across_sessions(batch):
    drivers = batch.of_type(DriverRecord)
    assert len(drivers) == len({d.source for d in drivers})


def test_merge_races_joins_a_race_split_in_two(load_fixture):
    payload = load_fixture("jolpica/results_2023_r9.json")
    first, second = copy.deepcopy(payload), copy.deepcopy(payload)
    rows = payload["MRData"]["RaceTable"]["Races"][0]["Results"]
    first["MRData"]["RaceTable"]["Races"][0]["Results"] = rows[:12]
    second["MRData"]["RaceTable"]["Races"][0]["Results"] = rows[12:]
    pages = pages_from(first) + pages_from(second, endpoint="page-2/")
    merged = merge_races(pages)
    assert len(merged) == 1
    assert len(merged[0][0].results) == 20
    mapped = map_results(merged, SessionType.RACE)
    assert len([r for r in mapped.records if type(r) is SessionResultRecord]) == 20


def test_missing_envelope_is_a_provider_error():
    from apex_core.infrastructure.providers.http import ProviderError

    client = JolpicaClient.create(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"oops": 1})),
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    with pytest.raises(ProviderError, match="MRData"):
        client.fetch_pages("2023/races/")
    assert JMRData  # schema module importable for type checks


def test_row_level_parse_warnings_reach_the_batch(load_fixture):
    import httpx
    from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient

    server = FakeJolpica(load_fixture)
    server.tables["2023/results/"][1][0]["Results"][2]["grid"] = "pit lane?"
    client = JolpicaClient.create(
        transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
    )
    batch = JolpicaAdapter(client).fetch_season(2023, now=AFTER_2023)
    assert any("Results row 2" in w and "grid" in w for w in batch.warnings)
    results = [
        r for r in batch.of_type(SessionResultRecord) if r.session.external_id == "2023/9/race"
    ]
    assert len(results) == 19


def test_standings_alone_need_only_the_standings_endpoints(server):
    """The standings-only import (for databases filled before standings existed)."""
    client = JolpicaClient.create(
        transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
    )
    batch = JolpicaAdapter(client).fetch_standings(2023)
    assert {path for path, _, _ in server.requests} == {
        "2023/driverstandings/",
        "2023/constructorstandings/",
    }
    kinds = {type(r).__name__ for r in batch.records}
    assert kinds == {
        "DriverRecord",
        "ConstructorRecord",
        "DriverStandingRecord",
        "ConstructorStandingRecord",
    }
