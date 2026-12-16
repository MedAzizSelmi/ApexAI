# OpenF1 test fixtures (synthetic)

Unlike the Jolpica fixtures, these are **synthetic**: built in the exact response format
documented by OpenF1 (`documentation/includes/_api_endpoints.md` in
[br-g/openf1](https://github.com/br-g/openf1)), not recorded from the live API.

They are deliberately coherent with the Jolpica recordings so cross-provider identity
resolution can be tested:

| File | Contents |
|---|---|
| `meetings_2023.json` | The 2023 calendar (dates from the Jolpica 2023 schedule) plus Pre-Season Testing and the **cancelled** Emilia Romagna GP |
| `sessions_2023.json` | All sessions, OpenF1 naming ("Sprint Qualifying"), cancelled Imola sessions, testing days |
| `*_9155.json` | The 2023 Austrian GP race (session 9155): drivers, laps, stints, pit, race control, weather |

Deliberate edge cases: a driver unknown to Jolpica (#99), a driver row with no number,
lap 1 without a lap time, an impossible lap 0, an inverted stint, a pit stop without a
stationary time (pre-2024), safety-car and track-limits messages.

Meeting/session keys and lap values are illustrative. Verify against the live API with:
`uv run python -m apex_core.infrastructure.providers.openf1 2023 --round 9`.

## Real excerpt

`stints_9693_excerpt.json` is **real** OpenF1 data: the stints of cars #5, #30 and #87 at
the wet 2025 Australian GP (session 9693), as returned by the live API on 2026-12-16. Its
opening laps contain contradictory fragments (inverted and overlapping stint ranges), and
it serves as a regression test for how the adapter handles them. OpenF1 data is licensed
CC BY-NC-SA 4.0.
