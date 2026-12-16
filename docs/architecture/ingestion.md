# Ingestion pipeline

_APEX-015 (pipeline), APEX-016 (provenance), APEX-017 (deduplication), APEX-012 (cross-provider identity). Last updated: 2026-12-14._

```
Provider API ──► Adapter ──► AdapterBatch ──► IngestionPipeline ──► PostgreSQL
                 (fetch,      (raw responses,   (sources, identity,
                  validate,    canonical         upserts, coverage)
                  normalize)   records,
                               warnings)
```

## Steps

0. **Identity stage (cross-provider).** Before anything is written, the pipeline links this provider's identifiers to entities that *other* providers already created (see below).
1. **Store sources.** Each raw response is inserted into `source_records`, keyed by (provider, request fingerprint, content hash). An identical response is stored once and reused (`ON CONFLICT DO NOTHING`).
2. **Resolve identities.** A provider identifier is looked up in `external_ids`. If it's known, the pipeline updates that entity; if not, it creates the entity and the mapping. Natural keys (season year, meeting season+round, session meeting+type) prevent duplicates when an identifier is new but the entity already exists.
3. **Upsert canonical rows** in dependency order: seasons → circuits → drivers → constructors → meetings → sessions → entries → results. Each row records `source_provider_id`, `source_record_id`, `license_class` and `quality_status`.
4. **Bulk-upsert timing data** (laps, stints, pit stops, race control, weather) with one set-based `INSERT ... ON CONFLICT DO UPDATE ... WHERE IS DISTINCT FROM` per table. Created, updated and unchanged rows are counted from `RETURNING (xmax = 0)`.
5. **Update coverage.** Sessions with results get a `results` coverage row. Adapters also report what they *asked for* and how many rows they had to reject or flag: "requested, but none exists" is stored as `unavailable`, "exists, but some rows were unusable or contradictory" as `partial`, and "doesn't exist for this kind of session" (for example pit stops in qualifying) as `not_applicable`. One provider's "none" never erases another provider's "available".
6. **Report.** Per entity type, the pipeline counts what was *created*, *updated*, *unchanged* or *skipped*, along with every warning.

## Cross-provider identity

The rules live in `ingestion/identity_rules.py` (pure functions, unit-tested) and are applied in this order:

| Entity | Rule | If it doesn't fit |
|---|---|---|
| Meeting | Same season and round, **and** dates within 3 days. OpenF1 has no round numbers; its adapter computes them from the date order of non-cancelled, non-testing meetings | Dates disagree → **held** (nothing attaches to the wrong race) |
| Circuit | Linked through the matched meeting | — |
| Session | Matched meeting + session type | — |
| Driver | Same car number in the same season, confirmed by the 3-letter code or family name (accent-insensitive) | Number belongs to someone else → **held**. No one used the number → name match among drivers this provider hasn't identified yet, else **new** (for example an FP1-only rookie) |
| Constructor | For each (driver, meeting) pair the provider lists under this team: which team did *that driver* race for at *that meeting*? Then the season (only if unambiguous), then the same name | Pairs map to several teams → **held**, else **new** |

*Constructor rule, revised on live data:* the first version combined *all* of a team's drivers with *all* its meetings. In 2026, sister teams swapping drivers mid-season ("Red Bull Racing" / "Racing Bulls") made that combination point to two teams, so both were held. Asking per (driver, meeting) pair gives one answer per pair, swaps included. A regression test reproduces the swap and fails with the old rule.

*Held* means: not linked, not created, reported as a warning, and every record depending on it is skipped. The rules never guess.

**Enrich, never overwrite.** When a provider writes to a row another provider owns, only *empty* fields are filled. For example, OpenF1 adds team colours and actual session times to Jolpica's rows, but Jolpica's values are never changed. Genuine disagreements are APEX-019's job.

**Recommended order:** ingest Jolpica for a season first, then OpenF1. The reverse order works for drivers (they're matched by name), but team names differ between providers ("Red Bull" versus "Red Bull Racing"). Done in reverse, teams first seen in OpenF1 would exist twice.

*Verified end to end:* after Jolpica 2023, OpenF1's Austrian GP linked 22 meetings, 113 sessions, 3 drivers and 3 teams. It created only the genuinely new driver and team, filled in empty fields, and a re-run changed nothing.

## Guarantees

| Guarantee | How |
|---|---|
| **Idempotent** | Re-ingesting the same data creates 0 rows and updates 0 rows. Tested, and verified on a full season (306 rows, then 306 unchanged) |
| **Honest updates** | A row counts as *updated* only if a data field actually changed. A new source link alone isn't a change |
| **Traceable** | Every canonical row links to the exact provider response it came from |
| **No silent cross-provider overwrites** | A row owned by another provider is left untouched. Disagreements are handled by conflict detection (APEX-019) |
| **Partial failure is visible** | A record pointing at an unknown entity is *skipped* with a warning, and the rest still imports |
| **Every run is recorded** | `ingestion_runs` gets a row *before* work starts and is updated with the status, counts, warnings and any error. A crash leaves a `failed` run, never a silent gap |

The pipeline never commits; the job owns the transaction. A batch is therefore all-or-nothing.

## Running it

```bash
# One round, then a full season (from the repo root)
uv run python -m apex_core.ingestion jolpica 2025 --round 1
uv run python -m apex_core.ingestion jolpica 2025

# OpenF1 timing data (after Jolpica), race sessions by default
uv run python -m apex_core.ingestion openf1 2025 --round 1
uv run python -m apex_core.ingestion openf1 2025 --sessions race qualifying sprint

# In the background, via the Celery worker (retried automatically if the provider is down)
uv run --package apex-worker python -c "from apex_worker.tasks import ingest_jolpica_season; print(ingest_jolpica_season.delay(2024).id)"
uv run --package apex-worker python -c "from apex_worker.tasks import ingest_openf1_season; print(ingest_openf1_season.delay(2024).id)"
```

Check what happened:

```sql
SELECT id, job, params, status, stats->'totals' AS totals, finished_at
FROM ingestion_runs ORDER BY id DESC LIMIT 5;
```

## Tests

`tests/test_ingestion.py` runs the real adapter against a fake Jolpica server, then moves the batch to a test-only provider and year 2099. The tests therefore don't depend on whatever real data is already in your database, and each test is rolled back afterwards.

## Historical import (APEX-020)

`apex_core.ingestion.backfill` fills the database season by season:

```bash
uv run python -m apex_core.ingestion.backfill plan     # what would run, request budget, time estimate
uv run python -m apex_core.ingestion.backfill run      # run here (Ctrl+C is safe; run again to resume)
uv run python -m apex_core.ingestion.backfill run --celery   # run in the background worker
uv run python -m apex_core.ingestion.backfill status   # done / pending / failed per season
uv run python -m apex_core.ingestion.backfill report   # per season: meetings, results, laps, partial, held
```

Options: `--jolpica-from/--jolpica-to` (default 1950 → current year), `--openf1-from/--openf1-to` (default 2023 → current year), `--sessions` (OpenF1, default qualifying, sprint and race), `--max-units N`, `--force`.

| Rule | Why |
|---|---|
| A *unit* is one provider-season, run newest first | Recent data is useful soonest |
| Within a season, Jolpica runs before OpenF1 | OpenF1's identity resolution links to what Jolpica created |
| A past season with a succeeded **full-season** run is skipped | Resumable: an interruption loses at most one unit. Single-round runs don't count |
| The current season always re-runs | Its data still changes; ingestion is idempotent |
| A failed unit is recorded and the import continues | That season's OpenF1 unit is skipped; the season is retried on the next run |
| Rate limiters are shared per process | Every season creates a new client, so a per-client limiter would forget earlier requests and exceed Jolpica's hourly quota |

**Background mode.** `run --celery` enqueues `apex.ingest.backfill_step`. Each step imports **one** unit and then schedules the next. That means no multi-hour task (which the Redis broker could redeliver), and a worker restart loses nothing. A Redis lock ensures only one importer runs, even if started twice. Start the worker with `--pool=solo` (required on Windows, and the per-process limiter assumes a single worker process).

**Limits of the current design:** the shared limiter is per process. Several worker processes or machines need the Redis-backed limiter (APEX-018).

**Budget (full defaults):** Jolpica about 680 requests (~1.4 h at the sustained limit) plus OpenF1 about 1,250 requests (~45 min), so roughly **2–2.5 hours** in total.
