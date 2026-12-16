"""Shared helpers for OpenF1 tests: a fake OpenF1 server serving the synthetic fixtures."""

import json
from pathlib import Path

import httpx
from apex_core.domain.f1.enums import SessionType
from apex_core.infrastructure.providers.http import RawResponse
from jolpica_helpers import AFTER_2023

FIXTURES = Path(__file__).parent / "fixtures" / "openf1"
AUSTRIA_RACE = 9155


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def raw(endpoint: str, payload, **params) -> RawResponse:
    return RawResponse(
        provider="openf1",
        endpoint=endpoint,
        params=params,
        url=f"https://api.openf1.org/v1/{endpoint}",
        payload=payload,
        fetched_at=AFTER_2023,
    )


class FakeOpenF1:
    """Serves the fixtures; any other session simply has no data (`[]`)."""

    def __init__(self, overrides: dict | None = None, extra: dict | None = None) -> None:
        self.overrides = overrides or {}
        self.extra = extra or {}  # {session_key: {endpoint: payload}} for more sessions
        self.requests: list[tuple[str, dict]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        params = dict(request.url.params)
        self.requests.append((endpoint, params))
        if endpoint in self.overrides:
            return httpx.Response(200, json=self.overrides[endpoint])
        if endpoint in ("meetings", "sessions") and params.get("year") == "2023":
            return httpx.Response(200, json=load(f"{endpoint}_2023.json"))
        for session_key, payloads in self.extra.items():
            if params.get("session_key") == str(session_key) and endpoint in payloads:
                return httpx.Response(200, json=payloads[endpoint])
        if params.get("session_key") == str(AUSTRIA_RACE):
            return httpx.Response(200, json=load(f"{endpoint}_{AUSTRIA_RACE}.json"))
        return httpx.Response(200, json=[])


def fake_openf1_batch(overrides: dict | None = None, server: FakeOpenF1 | None = None):
    """Calendar for 2023 plus the full Austrian GP race, via the real adapter."""
    from apex_core.infrastructure.providers.openf1 import OpenF1Adapter, OpenF1Client

    server = server or FakeOpenF1(overrides)
    client = OpenF1Client.create(
        transport=httpx.MockTransport(server.handler), sleep=lambda s: None, clock=lambda: 0.0
    )
    return OpenF1Adapter(client).fetch_season(2023, 9, sessions=[SessionType.RACE], now=AFTER_2023)
