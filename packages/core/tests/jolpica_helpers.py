"""Shared helpers for the Jolpica tests."""

import copy
from datetime import UTC, datetime

import httpx
from apex_core.infrastructure.providers.http import RawResponse
from apex_core.infrastructure.providers.jolpica.schemas import JMRData

AFTER_2023 = datetime(2026, 12, 14, tzinfo=UTC)


def pages_from(payload: dict, endpoint: str = "test/") -> list[tuple[RawResponse, JMRData]]:
    """Wrap a recorded payload as if the client had just fetched it."""
    raw = RawResponse(
        provider="jolpica",
        endpoint=endpoint,
        params={},
        url="https://api.jolpi.ca/ergast/f1/" + endpoint,
        payload=payload,
        fetched_at=AFTER_2023,
    )
    return [(raw, JMRData.model_validate(payload["MRData"]))]


RESULT_KEYS = ("Results", "QualifyingResults", "SprintResults")


class FakeJolpica:
    def __init__(self, load_fixture, server_limit: int = 7, schedule_omits=()) -> None:
        def races(name):
            return load_fixture(f"jolpica/{name}")["MRData"]["RaceTable"]["Races"]

        schedule = races("races_2023.json")
        for race in schedule:  # e.g. ("Qualifying",): look like a pre-2006 schedule
            for key in schedule_omits:
                race.pop(key, None)

        sprint_round_4 = [r for r in races("sprint_2023_page1.json") if r["round"] == "4"]
        self.tables = {
            "2023/races/": (None, schedule),
            "2023/results/": ("Results", races("results_2023_r9.json")),
            "2023/qualifying/": ("QualifyingResults", races("qualifying_2023_r13.json")),
            "2023/sprint/": ("SprintResults", sprint_round_4),
        }
        self.standings = {
            "2023/driverstandings/": (
                "DriverStandings",
                load_fixture("jolpica/driverstandings_2023.json"),
            ),
            "2023/constructorstandings/": (
                "ConstructorStandings",
                load_fixture("jolpica/constructorstandings_2023.json"),
            ),
        }
        self.server_limit = server_limit
        self.requests: list[tuple[str, int, int]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/ergast/f1/", 1)[1]
        limit = min(int(request.url.params["limit"]), self.server_limit)
        offset = int(request.url.params["offset"])
        self.requests.append((path, limit, offset))
        if path in self.standings:
            return self._standings_page(path, limit, offset)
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


def _standings_page_impl(self, path, limit, offset):
    """Row-based pagination, like the real server: one round's rows can span pages."""
    key, payload = self.standings[path]
    table = payload["MRData"]["StandingsTable"]
    shell = {k: v for k, v in table["StandingsLists"][0].items() if k != key}
    rows = table["StandingsLists"][0][key]
    page = [shell | {key: rows[offset : offset + limit]}]
    body = {
        "MRData": {
            "limit": str(limit),
            "offset": str(offset),
            "total": str(len(rows)),
            "StandingsTable": {"season": "2023", "round": "9", "StandingsLists": page},
        }
    }
    return httpx.Response(200, json=body)


FakeJolpica._standings_page = _standings_page_impl


def fake_jolpica_batch(load_fixture, year: int = 2023, schedule_omits=()):
    """A full AdapterBatch produced by the real adapter against the fake server."""
    from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient

    server = FakeJolpica(load_fixture, schedule_omits=schedule_omits)
    client = JolpicaClient.create(
        transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
    )
    return JolpicaAdapter(client).fetch_season(year, now=AFTER_2023)
