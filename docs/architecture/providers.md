# Provider adapters

_Implements ADR-0005. Last updated: 2026-12-14 (APEX-013)._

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
6. **Country names** ("UK", "USA", "UAE") are mapped to ISO 3166-1 alpha-3 codes. Unknown names become `null`, never a guess.

### Try it

```bash
uv run python -m apex_core.infrastructure.providers.jolpica 2026 --round 1
```

This prints the record counts, the weekend structure, the podium and any warnings. It writes nothing.

### Request budget

A full season costs about 13 requests: the schedule plus 3 result endpoints, each paginated. Importing 1950–2026 is therefore roughly 1,000 requests, about **2 hours** at the sustained limit. The historical importer (APEX-020) will run as a resumable background job.
