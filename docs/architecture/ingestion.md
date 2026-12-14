# Ingestion pipeline

_APEX-015 (pipeline), APEX-016 (provenance), APEX-017 (deduplication). Last updated: 2026-12-14._

```
Provider API ──► Adapter ──► AdapterBatch ──► IngestionPipeline ──► PostgreSQL
                 (fetch,      (raw responses,   (sources, identity,
                  validate,    canonical         upserts, coverage)
                  normalize)   records,
                               warnings)
```

## Steps

1. **Store sources.** Each raw response is inserted into `source_records`, keyed by (provider, request fingerprint, content hash). An identical response is stored once and reused (`ON CONFLICT DO NOTHING`).
2. **Resolve identities.** A provider identifier is looked up in `external_ids`. If it's known, the pipeline updates that entity; if not, it creates the entity and the mapping. Natural keys (season year, meeting season+round, session meeting+type) prevent duplicates when an identifier is new but the entity already exists.
3. **Upsert canonical rows** in dependency order: seasons → circuits → drivers → constructors → meetings → sessions → entries → results. Each row records `source_provider_id`, `source_record_id`, `license_class` and `quality_status`.
4. **Update coverage.** Every session that received results gets a `session_data_coverage` row (`results`, `available`, count).
5. **Report.** Per entity type, the pipeline counts what was *created*, *updated*, *unchanged* or *skipped*, along with every warning.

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

# In the background, via the Celery worker (retried automatically if the provider is down)
uv run --package apex-worker python -c "from apex_worker.tasks import ingest_jolpica_season; print(ingest_jolpica_season.delay(2024).id)"
```

Check what happened:

```sql
SELECT id, job, params, status, stats->'totals' AS totals, finished_at
FROM ingestion_runs ORDER BY id DESC LIMIT 5;
```

## Tests

`tests/test_ingestion.py` runs the real adapter against a fake Jolpica server, then moves the batch to a test-only provider and year 2099. The tests therefore don't depend on whatever real data is already in your database, and each test is rolled back afterwards.
