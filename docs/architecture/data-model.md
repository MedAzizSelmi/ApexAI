# Canonical F1 Data Model

- **Task:** APEX-011 (with APEX-016 provenance)
- **Status:** Accepted v1.0 (implemented)
- **Date:** 2026-12-14

This document defines Apex AI's internal, provider-independent representation of Formula 1 data. Every provider adapter outputs these models. Every service, analytical tool, ML feature pipeline and AI agent reads only these models. See [ADR-0005](../adr/0005-provider-independent-data-layer.md).

---

## 1. Goals and non-goals

**Goals**

- One consistent model for all F1 eras, from 1950 results to 2026 lap timing.
- Record **where every value came from**, under which license, and how reliable it is.
- Make **data availability explicit**, so that agents can say "no lap timing exists for this session" instead of guessing.
- Store numbers in a form that deterministic calculations can trust: integer milliseconds, UTC timestamps, explicit units.
- Support several providers for the same fact, and detect when they disagree.

**Non-goals for APEX-011**

- High-frequency telemetry (car data, location, intervals, positions). These come later as partitioned time-series tables (§8).
- Documents and regulations for RAG (Epic 5).
- User, conversation and AI-execution tables (later epics).

---

## 2. Data sources and what they cover

| Provider | Coverage | Strengths | Constraints |
|---|---|---|---|
| **Jolpica** (Ergast-compatible) | 1950 → present | Seasons, circuits, schedule, results, qualifying, sprint, standings, drivers, constructors; historical laps and pit stops for later eras (exact start years to be verified in APEX-013) | Rate limit: burst 4 req/s, sustained 500 req/h. Terms of use apply, and commercial use must be cleared with the maintainers |
| **OpenF1** | 2023 → present (historical, free) | Meetings, sessions, per-session drivers, laps with sectors, stints, pit stops, race control, weather, positions, intervals, car data | Free tier: 3 req/s and 30 req/min. Live data needs a paid sponsor tier. CC BY-NC-SA 4.0, intended for non-commercial use |
| **FastF1** | Recent seasons (timing, telemetry) | Rich timing and telemetry processing | Since **October 2026**, F1's data APIs require authentication, so FastF1 needs an **F1TV Access (or higher) account** and tokens expire after about 4 days. **Treated as optional and deferred** (APEX-014) |

**Implication:** Jolpica is the **backbone** (structure + results, every era), and OpenF1 is the **timing layer** (2023+). FastF1 becomes an optional enrichment adapter, not a dependency.

---

## 3. Core modelling decisions

### D1. Internal surrogate keys plus stable slugs

Every entity has an internal `id` (`BIGINT GENERATED ALWAYS AS IDENTITY`) used for joins and foreign keys. Long-lived entities also get a human-readable, stable **slug** for APIs and URLs (`max-verstappen`, `monaco`, `2026-monaco-grand-prix`).

*Why:* provider IDs are inconsistent and sometimes reused. For example, OpenF1 identifies drivers by car number within a session, and car numbers get reused across eras.

### D2. External identifiers live in a mapping table

`external_ids` maps `(provider, entity_type, external_id, scope)` → internal entity. Every provider ID we have ever seen is recorded there.

| provider | entity_type | external_id | scope | entity_id |
|---|---|---|---|---|
| jolpica | driver | `max_verstappen` | – | 42 |
| openf1 | driver | `1` | `season:2026` | 42 |
| openf1 | session | `9839` | – | 1177 |

*Why:* adding a provider never changes canonical tables, and identity resolution becomes explicit and auditable (§6).

### D3. A session "entry" is its own entity

`session_entries` = (session, driver, constructor, car number, team display name). Results, laps, stints and pit stops reference the **entry**, not the driver directly.

*Why:* driver–team pairings change mid-season, car numbers change, and teams rebrand. The entry captures "who drove what, for whom, in this session".

### D4. Units are fixed and explicit

| Quantity | Storage |
|---|---|
| Durations (lap, sector, gaps, pit) | `INTEGER` **milliseconds**. Never floats, never strings |
| Points | `NUMERIC(6,2)` (half points, sprint points) |
| Timestamps | `TIMESTAMPTZ`, **UTC** |
| Temperature | °C |
| Speed | km/h |
| Distance | metres |

### D5. Every canonical row carries provenance

All canonical tables share a provenance mixin (§5): source provider, link to the raw source record, license class, quality status and timestamps.

### D6. Multiple sources, explicit conflicts

A canonical row holds the **selected** value. A per-dataset precedence policy decides which source wins (for example: classification comes from Jolpica, lap timing from OpenF1). Whenever two providers disagree beyond a tolerance, a row is written to `data_conflicts`, and the canonical row is marked `quality_status = 'conflicting'` until the conflict is resolved. **We never silently pick a value.**

### D7. Data coverage is first-class

`session_data_coverage` records, per session and dataset, whether data is `available`, `partial`, `unavailable` or `not_applicable`, along with which provider supplied it and how many records exist.

*Why:* this is what lets an agent answer "lap-by-lap tyre data isn't available for the 1998 Monaco GP" with confidence. It's also directly testable in the evaluation suite ("does the agent acknowledge missing data?").

### D8. Raw payloads are kept separately (where terms allow)

`source_records` stores each provider response (JSONB), its request fingerprint, a content hash and the fetch time. Canonical rows link back to it, so any value can be traced to the exact response that produced it, and the data can be reprocessed when mapping logic changes. Retention follows each provider's terms.

### D9. Domain schemas are separate from ORM models

- `apex_core.domain.*`: **Pydantic** canonical schemas. Pure, with no database imports. Adapters output these.
- `apex_core.infrastructure.database.models`: **SQLAlchemy** tables.
- Mappers convert between the two.

*Why:* agents, tools and adapters depend on stable, validated contracts and not on the database layout (ADR-0004 and ADR-0005).

---

## 4. Entity catalogue

Columns from the provenance mixin (§5) are omitted below but present on every canonical table.

### Reference entities

**`providers`**: `id`, `slug` (`jolpica`, `openf1`, `fastf1`, `apex`), `name`, `base_url`, `license_class`, `license_url`, `commercial_use_allowed` (bool), `rate_limit_notes`

**`seasons`** (already exists): `id`, `year` (unique)

**`circuits`**: `id`, `slug`, `name`, `locality`, `country`, `country_code` (ISO 3166-1 alpha-3), `latitude`, `longitude`, `timezone` (IANA)

**`drivers`**: `id`, `slug`, `code` (e.g. `VER`, nullable for early eras), `given_name`, `family_name`, `full_name`, `date_of_birth`, `nationality`, `country_code`, `permanent_number` (nullable)

**`constructors`**: `id`, `slug`, `name`, `nationality`, `predecessor_id` (nullable self-FK for lineage, e.g. Sauber → Audi; see open questions)

### Event structure

**`meetings`** (a Grand Prix weekend or a test): `id`, `season_id`, `round` (nullable for testing), `slug`, `name` ("Monaco Grand Prix"), `official_name`, `circuit_id`, `start_date`, `end_date`, `format` (`conventional` | `sprint` | `testing`)
- Unique: `(season_id, round)` where `round` is not null

**`sessions`**: `id`, `meeting_id`, `type`, `name` (as published), `scheduled_start_at`, `start_at`, `end_at`, `status` (`scheduled` | `completed` | `cancelled` | `abandoned`)
- `type` enum: `practice_1`, `practice_2`, `practice_3`, `sprint_qualifying`, `sprint`, `qualifying`, `race`, `testing`
- Mapping note: OpenF1's "Sprint Shootout" (2023) and "Sprint Qualifying" (2024+) both map to `sprint_qualifying`.
- Unique: `(meeting_id, type)`, except for testing days

**`session_entries`**: `id`, `session_id`, `driver_id`, `constructor_id`, `car_number`, `team_display_name`, `team_colour` (hex, nullable)
- Unique: `(session_id, driver_id)`

### Results

**`session_results`**: `id`, `entry_id` (unique), `position` (nullable), `position_text` (`1`, `R`, `D`, `W`, `NC`…), `classification` (`finished` | `lapped` | `retired` | `disqualified` | `did_not_start` | `did_not_qualify` | `not_classified` | `excluded`), `status_detail` (provider's text, e.g. "Gearbox"), `grid_position` (nullable), `laps_completed`, `total_time_ms` (nullable), `gap_to_leader_ms` (nullable), `points`, `q1_ms`, `q2_ms`, `q3_ms` (qualifying sessions only, nullable)

### Timing and strategy (2023+ via OpenF1; earlier where available)

**`laps`**: `id`, `entry_id`, `lap_number`, `lap_time_ms`, `sector_1_ms`, `sector_2_ms`, `sector_3_ms`, `started_at`, `is_pit_in_lap`, `is_pit_out_lap`, `is_deleted` (track-limits deletion), `speed_i1_kph`, `speed_i2_kph`, `speed_trap_kph`
- Unique: `(entry_id, lap_number)`

**`stints`**: `id`, `entry_id`, `stint_number`, `compound` (`soft` | `medium` | `hard` | `intermediate` | `wet` | `unknown`), `lap_start`, `lap_end`, `tyre_age_at_start` (laps)
- Unique: `(entry_id, stint_number)`

**`pit_stops`**: `id`, `entry_id`, `stop_number`, `lap`, `started_at`, `pit_lane_duration_ms`, `stationary_duration_ms` (nullable, often unavailable)
- Unique: `(entry_id, stop_number)`

**`race_control_messages`**: `id`, `session_id`, `occurred_at`, `lap` (nullable), `category`, `flag` (nullable), `scope` (`track` | `sector` | `driver`), `sector` (nullable), `entry_id` (nullable), `message`

**`neutralisations`** (*derived* by Apex from race control): `id`, `session_id`, `type` (`safety_car` | `virtual_safety_car` | `red_flag`), `start_lap`, `end_lap`, `started_at`, `ended_at`. Provider = `apex`, license class = `internal_derived`. This is essential for degradation modelling, because SC laps distort pace.

**`weather_samples`**: `id`, `session_id`, `sampled_at`, `air_temp_c`, `track_temp_c`, `humidity_pct`, `pressure_mbar`, `rainfall` (bool), `wind_speed_ms`, `wind_direction_deg`

### Championship

**`driver_standings`**: `id`, `season_id`, `after_meeting_id`, `driver_id`, `position`, `points`, `wins`

**`constructor_standings`**: `id`, `season_id`, `after_meeting_id`, `constructor_id`, `position`, `points`, `wins`

### Platform tables

**`external_ids`**: `id`, `provider_id`, `entity_type`, `external_id`, `scope` (nullable), `entity_id`, `first_seen_at`, `last_seen_at`
- Unique: `(provider_id, entity_type, external_id, scope)`

**`source_records`**: `id`, `provider_id`, `endpoint`, `request_params` (JSONB), `request_fingerprint`, `payload` (JSONB, nullable when retention forbids), `content_hash`, `fetched_at`, `schema_version`

**`data_conflicts`**: `id`, `entity_type`, `entity_id`, `field`, `values` (JSONB: provider → value), `detected_at`, `status` (`open` | `resolved` | `accepted`), `resolution` (nullable text), `resolved_at`

**`session_data_coverage`**: `id`, `session_id`, `dataset` (`results` | `laps` | `stints` | `pit_stops` | `race_control` | `weather` | `telemetry`), `status` (`available` | `partial` | `unavailable` | `not_applicable`), `provider_id` (nullable), `record_count`, `checked_at`
- Unique: `(session_id, dataset)`

---

## 5. Provenance mixin

Every canonical table includes:

| Column | Type | Meaning |
|---|---|---|
| `source_provider_id` | FK → `providers` | Which provider the selected value came from |
| `source_record_id` | FK → `source_records`, nullable | The exact response it was parsed from |
| `license_class` | enum | Usage classification copied from the provider at ingestion (auditable even if provider terms change later) |
| `quality_status` | enum | `confirmed` · `estimated` · `missing` · `conflicting` · `stale` |
| `ingested_at` | TIMESTAMPTZ | First ingestion |
| `updated_at` | TIMESTAMPTZ | Last change |
| `schema_version` | SMALLINT | Version of the canonical schema that wrote it |

`license_class` enum (initial): `cc_by_nc_sa_4_0`, `non_commercial_terms`, `subscription_restricted`, `internal_derived`, `unknown`.

Derived data (for example `neutralisations`, or future model outputs) uses provider `apex` and `internal_derived`, but its **inputs** keep their own licenses. Anything derived from non-commercial data inherits that restriction for commercial purposes.

---

## 6. Identity resolution

Matching the same real-world entity across providers is a real engineering problem, so it's handled explicitly:

| Entity | Jolpica key | OpenF1 key | Resolution rule |
|---|---|---|---|
| Season | `season` | `year` | Exact year |
| Meeting | `season` + `round` | `meeting_key` | Season + date window + circuit match |
| Session | race/quali/sprint per round | `session_key` | Meeting + session type |
| Driver | `driverId` (slug) | `driver_number` + `name_acronym` per session | (season, car number) → candidate. Confirmed by acronym and family name |
| Constructor | `constructorId` | `team_name` per session | Name normalisation + season alias table |

Rules:

1. An exact match on a known `external_ids` row wins.
2. Otherwise, apply the rule above. A **single** candidate matching all checks is auto-linked and logged.
3. **Several candidates, or a contradiction** (for example the car number belongs to a differently named driver, or meeting dates disagree), are never guessed. The identity is *held*: it's reported as a warning, and every record depending on it is skipped. A persistent review queue may follow in APEX-019.
4. **Zero candidates** means a genuinely new entity (for example an FP1-only rookie). A later provider then matches it by name. *(Amended during APEX-012: the original draft held this case too, which would have dropped real practice data.)*

The rules are implemented in `ingestion/identity_rules.py`. Resolution decisions are covered by unit tests with known historical edge cases, such as reused car numbers, the #1 champion number, mid-season driver swaps and team rebrands.

---

## 7. Entity-relationship overview

```mermaid
erDiagram
    SEASONS ||--o{ MEETINGS : has
    CIRCUITS ||--o{ MEETINGS : hosts
    MEETINGS ||--o{ SESSIONS : contains
    SESSIONS ||--o{ SESSION_ENTRIES : has
    DRIVERS ||--o{ SESSION_ENTRIES : drives
    CONSTRUCTORS ||--o{ SESSION_ENTRIES : fields
    SESSION_ENTRIES ||--o| SESSION_RESULTS : classified
    SESSION_ENTRIES ||--o{ LAPS : completes
    SESSION_ENTRIES ||--o{ STINTS : runs
    SESSION_ENTRIES ||--o{ PIT_STOPS : makes
    SESSIONS ||--o{ RACE_CONTROL_MESSAGES : issues
    SESSIONS ||--o{ NEUTRALISATIONS : derived
    SESSIONS ||--o{ WEATHER_SAMPLES : records
    SESSIONS ||--o{ SESSION_DATA_COVERAGE : describes
    SEASONS ||--o{ DRIVER_STANDINGS : ranks
    SEASONS ||--o{ CONSTRUCTOR_STANDINGS : ranks
    PROVIDERS ||--o{ SOURCE_RECORDS : supplies
    PROVIDERS ||--o{ EXTERNAL_IDS : identifies
```

---

## 8. Deferred: high-frequency time series

These are planned but not part of APEX-011:

- `car_samples` (speed, throttle, brake, gear, RPM; aero-mode fields under the 2026 regulations)
- `location_samples` (x, y, z)
- `position_samples` and `interval_samples`

They will be range-partitioned by season (or session) in PostgreSQL, loaded only for selected sessions, and possibly moved to an analytical store as volume grows (see the blueprint's database section).

---

## 9. Implementation plan for APEX-011

1. `apex_core/domain/f1/`: Pydantic schemas plus enums (`SessionType`, `Classification`, `Compound`, `QualityStatus`, `LicenseClass`, `CoverageStatus`).
2. `apex_core/infrastructure/database/models/`: split the ORM into modules (`reference.py`, `events.py`, `results.py`, `timing.py`, `platform.py`) plus a `ProvenanceMixin`.
3. One Alembic migration creating all tables, followed by a seed migration for the `providers` rows.
4. Unit tests:
   - Schema validation (for example, negative lap times or `lap_end < lap_start` are rejected).
   - Unit invariants (for example, the sector sum is within tolerance of the lap time, or the lap is flagged).
   - Migration round-trip (`upgrade` → `downgrade` → `upgrade`) in CI.
5. Update `docs/architecture/overview.md` and add an ER diagram to the README.

---

## 10. Decisions on the open questions

| # | Question | Decision |
|---|---|---|
| 1 | Internal IDs | `BIGINT` identity internally; slugs for public URLs and APIs |
| 2 | Qualifying times | `q1_ms` / `q2_ms` / `q3_ms` columns on `session_results` |
| 3 | Constructor lineage | `predecessor_id` self-reference on `constructors` |
| 4 | Initial import scope | 1950–2026 structure and results (Jolpica); 2023–2026 full timing (OpenF1) |
| 5 | Testing sessions | Out of scope for v1 (the `testing` enum values exist for later) |

## 11. Implementation notes

- **Enums** are stored as `VARCHAR` + `CHECK` constraints rather than native PostgreSQL enums. The database still rejects unknown values (even from raw SQL), but adding a value is an ordinary migration, and Alembic autogenerate can see the change.
- **`external_ids.scope`** is `NOT NULL DEFAULT ''` (empty = global), so the unique constraint works without PostgreSQL's NULLS NOT DISTINCT.
- **Column order:** `id` first and provenance columns last (`sort_order`), so tables read naturally in pgAdmin.
- **Verification:** CI applies the migrations to a real PostgreSQL, runs `alembic check` (models and migrations must match exactly), performs a downgrade/upgrade round trip, and runs the domain and database test suites.
