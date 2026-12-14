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
    DriverRecord,
    SessionEntryRecord,
    SessionRecord,
    SessionResultRecord,
)
from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient
from apex_core.infrastructure.providers.jolpica.client import merge_races
from apex_core.infrastructure.providers.jolpica.mapper import map_results
from apex_core.infrastructure.providers.jolpica.schemas import JMRData
from jolpica_helpers import AFTER_2023, pages_from

RESULT_KEYS = ("Results", "QualifyingResults", "SprintResults")


class FakeJolpica:
    def __init__(self, load_fixture, server_limit: int = 7) -> None:
        def races(name):
            return load_fixture(f"jolpica/{name}")["MRData"]["RaceTable"]["Races"]

        sprint_round_4 = [r for r in races("sprint_2023_page1.json") if r["round"] == "4"]
        self.tables = {
            "2023/races/": (None, races("races_2023.json")),
            "2023/results/": ("Results", races("results_2023_r9.json")),
            "2023/qualifying/": ("QualifyingResults", races("qualifying_2023_r13.json")),
            "2023/sprint/": ("SprintResults", sprint_round_4),
        }
        self.server_limit = server_limit
        self.requests: list[tuple[str, int, int]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/ergast/f1/", 1)[1]
        limit = min(int(request.url.params["limit"]), self.server_limit)
        offset = int(request.url.params["offset"])
        self.requests.append((path, limit, offset))
        key, races = self.tables[path]

        if key is None:
            rows, page = races, races[offset : offset + limit]
        else:
            rows = [(race, row) for race in races for row in race[key]]
            page = []
            for race, row in rows[offset : offset + limit]:
                if not page or page[-1]["round"] != race["round"]:
                    shell = {k: v for k, v in race.items() if k not in RESULT_KEYS}
                    page.append(copy.deepcopy(shell) | {key: []})
                page[-1][key].append(row)

        body = {
            "MRData": {
                "limit": str(limit),
                "offset": str(offset),
                "total": str(len(rows)),
                "RaceTable": {"season": "2023", "Races": page},
            }
        }
        return httpx.Response(200, json=body)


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
    expected = math.ceil(22 / 7) + 3 * math.ceil(20 / 7)
    assert len(server.requests) == len(batch.responses) == expected
    offsets = [o for path, _, o in server.requests if path == "2023/results/"]
    assert offsets == [0, 7, 14]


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
