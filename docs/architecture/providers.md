# Provider adapters

_Implements ADR-0005. Last updated: 2026-12-14 (APEX-013, APEX-012)._

## Contract

Every provider adapter lives in `apex_core.infrastructure.providers.<provider>` and follows the same shape:

```
client.py   HTTP access: endpoints, pagination, rate limits    (fetch)
schemas.py  Raw provider response models, unknown fields ignored (validate)
mapper.py   Pure functions: raw models -> canonical records    (normalize)
adapter.py  Public API returning an AdapterBatch
```

An `AdapterBatch` contains:

- `responses`: every `RawResponse` fetched, each with a request fingerprint and content hash. These become `source_records`.
- `records`: validated canonical records (`apex_core.domain.f1.schemas`). Each one carries the fingerprint of the response it came from.
- `warnings`: every interpretation the adapter had to make. **Nothing is reinterpreted silently.**

Adapters never touch the database. Identity resolution, upserts, conflicts and coverage belong to the ingestion pipeline (APEX-015).

## Shared HTTP layer (`providers/http.py`)

- **Client-side rate limiting.** A burst rate plus a sustained quota per window, enforced *before* sending. It's per-process for now; a Redis-backed limiter for multiple workers comes in APEX-018.
- **Polite retries.** Requests are retried on 429, 5xx and network errors. `Retry-After` is honoured, otherwise exponential backoff is used. Client errors (such as 404) fail immediately.
- **Provenance fingerprints.** The request fingerprint is a SHA-256 of the endpoint plus sorted params. The content hash is a SHA-256 of the canonical JSON body.

## Jolpica (APEX-013)

| | |
|---|---|
| Base URL | `https://api.jolpi.ca/ergast/f1` |
| Limits | Burst 4 req/s, sustained 500 req/h (we use 3.5/s and 480/h) |
| Page size | 100 rows (the API maximum) |
| License class | `non_commercial_terms` |
| Datasets | Schedule (seasons, circuits, meetings, sessions), race / sprint / qualifying results (drivers, constructors, entries, results) |

### Provider quirks handled (all covered by tests on real recordings)

1. **Row-based pagination splits races.** Pages are counted in result rows, so one race's results can start on one page and finish on the next. `merge_races` joins them by (season, round) before mapping.
2. **Legacy session labels.** Older Ergast-format data labels the 2023+ sprint qualifying session as `SecondPractice`. From 2023, a `SecondPractice` on the same day as the sprint is mapped to `sprint_qualifying`, with a warning. 2021–22 sprint weekends genuinely had a Saturday FP2 and are left untouched.
3. **`permanentNumber` is the driver's *current* number** (for example, Verstappen's changed from 33 to 3 for 2026). Entries use the per-race car number (`number`). Identity resolution must never match historical data on `permanentNumber`.
4. **Classification codes.** `positionText` codes R, D, E, W, F and N map to canonical classifications. A numeric position with a non-finish status (for example "Engine") is a *classified retirement*.
5. **`Time.millis` changes meaning with the outcome.** For drivers who took the flag, it's their race time. For retirements, it's the *elapsed time when they stopped*. Only finishers get `total_time_ms`, and only lead-lap finishers get a `gap_to_leader_ms` (a lapped car's gap is "+N laps", not milliseconds). *Discovered on live 2023 data:* the first version treated retirement times as race times. The domain's `gap >= 0` rule rejected the resulting negative gaps (14 rows, including the Australia restart crashes), which exposed the wrong assumption.
   As a safeguard, a lead-lap finisher faster than the winner (genuinely impossible) keeps the provider's value, gets no gap, and is marked `quality_status = conflicting` with a warning. A row that fails validation is skipped with a precise warning, and the rest of the season still imports. **One bad row never sinks a batch.**
6. **"No value" has several spellings.** Empty strings, `\N` and, in live 1961–63 results for cars without a recorded number, the literal text `"None"`. All of them become `null`. More generally, **every race and result row is validated individually while parsing the raw response**. A malformed row is dropped with a warning naming the season, round, driver and field, and the page and season still import. *Discovered by the historical import:* before this, one unparseable car number failed three whole seasons.
7. **Country names** ("UK", "USA", "UAE") are mapped to ISO 3166-1 alpha-3 codes. Unknown names become `null`, never a guess.
8. **Sessions declared by results.** schedules before 2006 list only the race, but qualifying results exist from 1994. Each results response therefore also declares its session (status completed, no start time); when the schedule lists it too, the schedule's version wins during de-duplication.

### Try it

```bash
uv run python -m apex_core.infrastructure.providers.jolpica 2026 --round 1
```

This prints the record counts, the weekend structure, the podium and any warnings. It writes nothing.

### Request budget

A full season costs about 13 requests: the schedule plus 3 result endpoints, each paginated. Importing 1950–2026 is therefore roughly 1,000 requests, about **2 hours** at the sustained limit. The historical importer (APEX-020) will run as a resumable background job.


## OpenF1 (APEX-012)

| | |
|---|---|
| Base URL | `https://api.openf1.org/v1` |
| Coverage | Historical data from 2023 (free tier) |
| Limits | 3 req/s, 30 req/min (we use 2.5/s and 28/min) |
| Pagination | None: one query returns every matching row. A 404 means "no results" |
| License class | `cc_by_nc_sa_4_0` |
| Datasets | Calendar (meetings, sessions), and per session: drivers/entries, laps, stints, pit stops, race control, weather |
| Budget | 2 requests for the calendar + 6 per session. A race-only season is about 150 requests, roughly 5–6 minutes |

### Specifics handled

1. **Seconds → milliseconds.** Durations arrive as float seconds and are converted to integer ms.
2. **No round numbers.** Rounds are computed from the date order of championship meetings, excluding cancelled and testing meetings. This matters for the cancelled 2023 Emilia Romagna GP: counting it would shift every later round by one.
3. **Session-scoped drivers.** Drivers are identified by car number per session. Refs are scoped to the season (`season:2025`), and identity resolution links them to canonical drivers (see `ingestion.md`).
4. **Pit-in laps.** Laps only carry an out-lap flag, so in-laps are derived from the pit-stop list.
5. **Stationary pit time** is only published from the 2024 US GP, and may be missing during 2026. It's stored as `null`, never estimated.
6. **Per-row validation.** Every row is validated individually. A malformed or impossible row (for example lap 0, or an inverted stint) is skipped with a precise warning, and the rest of the session still imports.
7. **Contradictory stints.** At the wet start of the 2025 Australian GP, the live feed produced stint fragments that are inverted (`lap_start 3, lap_end 1`) or overlap each other (two stints both covering lap 2). Inverted rows are rejected. Overlapping ones are kept as evidence but marked `quality_status = conflicting`, with one warning per car, so analyses use only `confirmed` stints. *Discovered on live data:* the first guess, "zero-lap stints after a retirement", was checked against the raw rows and turned out to be wrong.
8. **Coverage observations.** For each session and dataset, the adapter reports how many records it got, *including zero*, and how many provider rows it had to reject or flag. Zero means `unavailable`, unless the dataset doesn't apply to that kind of session (pit stops outside races and sprints), in which case it's `not_applicable`. Any issue means `partial`, otherwise `available`. *Found on live 2026 data:* 18 qualifying sessions had no pit data, and they were first reported as missing. Agents can therefore say "tyre data for the start of this race is unreliable" instead of trusting it.

### Try it

```bash
uv run python -m apex_core.infrastructure.providers.openf1 2025 --round 1
```

The test fixtures for OpenF1 are **synthetic**: they're built in the documented format, not recorded. Compare this command's output with the expected counts the first time you run it.

## Standings (Jolpica)

`fetch_standings(year, round)` reads `driverstandings/` and `constructorstandings/` (after
the latest round by default) and maps them to `DriverStandingRecord` /
`ConstructorStandingRecord`, stored as `driver_standings` / `constructor_standings` keyed by
the meeting they follow. These are the **official** totals: before 1991 only a driver's
best results counted, so summing race points would be wrong. A driver can have points
but no position (Schumacher was excluded from the 1997 championship: `positionText` "D").
Every season import includes standings; for a database imported earlier:

```bash
uv run python -m apex_core.ingestion standings 1950 --to 2026
```

Constructor standings start in 1958.
