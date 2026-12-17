# Apex AI: context for AI assistants

Read this first. It's the project's memory: what exists, how it's built, why it's built
that way, and how to work on it. History and lessons are in
`docs/devlog/engineering-log.md`, deeper design in `docs/architecture/`, `docs/ai/` and
`docs/adr/`.

## What it is

An AI-powered Formula 1 intelligence platform, built as a portfolio project for AI /
agentic engineering. Public, free and non-commercial for F1 fans (the data licences require
non-commercial use; monetising would need data licensing). Author works on Windows with
Git Bash.

## Stack

- **Monorepo**: pnpm workspace (`apps/web`, `packages/ui`, `packages/api-contracts`,
  `packages/config`) + uv workspace (`apps/api`, `apps/worker`, `packages/core`).
  Python 3.12, pnpm 10.
- **Web**: Next.js 16 (Cache Components; live fetches wrapped in Suspense).
- **API**: FastAPI (`apps/api`). **Worker**: Celery + Redis (`apps/worker`).
- **Core** (`packages/core/src/apex_core`): everything that matters.
  - `config.py`: pydantic-settings, reads `.env` from the current directory (run from repo root)
  - `domain/f1`: enums and frozen Pydantic records (UTC datetimes, integer milliseconds)
  - `infrastructure/database`: SQLAlchemy 2 models, Alembic migrations (`packages/core/migrations`)
  - `infrastructure/providers`: Jolpica and OpenF1 adapters on a shared rate-limited HTTP client
  - `ingestion`: identity resolution, idempotent pipeline, historical backfill
  - `intelligence`: LangGraph agent, typed tools, grounding verifier, LiteLLM client
  - `evaluation`: 60-case agent evaluation suite
- **Infra**: Docker Compose (PostgreSQL 17 on host port **55432**, Redis 6379). Port
  55432 because the author's machine runs two local PostgreSQL servers on 5432/5433.
- **LLM**: Gemini free tier via LiteLLM (`LLM_MODEL`, `LLM_FALLBACK_MODEL`, `LLM_API_KEY`
  in `.env`). Model names get retired: check the provider's list when a 404 appears.
- **CI**: GitHub Actions: ruff, alembic upgrade/check/round-trip, pytest against real
  Postgres + Redis; web lint, typecheck (`next typegen && tsc`), build.

## Commands (repo root, Git Bash)

```bash
docker compose up -d
uv run alembic -c packages/core/alembic.ini upgrade head
uv run pytest -q apps/api apps/worker packages/core
uv run ruff check . && uv run ruff format .
uv run python -m apex_core.ingestion jolpica 2025 [--round N]
uv run python -m apex_core.ingestion openf1 2025 [--round N]
uv run python -m apex_core.ingestion standings 1950 --to 2026   # standings only
uv run python -m apex_core.ingestion.backfill plan|run|status|report
uv run python -m apex_core.intelligence ask "question" [--json]
uv run python -m apex_core.evaluation run --tag smoke | run | compare A B | rescore F
uv run uvicorn apex_api.main:app --reload        # POST /api/v1/agent/run
pnpm --filter web dev
```

## Data

- **Sources**: Jolpica (Ergast successor; results 1950+, non-commercial terms) and OpenF1
  (laps, stints, pits, race control, weather from 2023; CC BY-NC-SA 4.0). FastF1 data must
  never be served publicly (personal F1TV account).
- **Loaded**: all 77 seasons 1950–2026, ~143,000 laps for 2023–2026, 0 held identities.
- **Coverage facts the agent must respect**: qualifying complete from 2003 and in 1994–95,
  partial 1996–2002, none before 1994 (the race grid is the fallback). Lap data only from
  2023. Some OpenF1 stints are contradictory and flagged `conflicting`.
- **Canonical model**: every row carries provenance (source provider, source record,
  licence class, quality status). Provider identifiers live in `external_ids`. Another
  provider may only fill empty fields, never overwrite.

## Conventions

- Integer milliseconds in storage; tools report seconds with 3 decimals.
- Enums stored as VARCHAR + CHECK. BIGINT identity ids. Naming convention on metadata.
- Bad provider rows are skipped with a precise warning; one bad row never fails a season.
- Tests run against real PostgreSQL; ingestion tests isolate data as provider `apex_test`
  and year 2099. Real recorded fixtures where possible (`tests/fixtures`).
- Agent rule (ADR-0004): tools compute every number; the LLM only chooses tools and
  explains. The verifier rejects figures not traceable to tool results.
- Every agent change is measured with the evaluation suite; milestone runs are committed
  in `evals/runs/`.
- Deliverables are tested in a sandbox first; never commit `.env` or API keys.

## Status (2026-12-16, end of day)

Done: Epic 0, Epic 1 data foundation (all 77 seasons), agent v0.1 (4 tools, LangGraph loop,
verifier, resilience), evaluation suite v1 (53 cases, explain/rescore/compare).
Official baseline: `evals/runs/20261216-185833_agent_v1_rescored.json` = **48/53**, after
fixing four verifier holes (cross-field differences, 1-decimal differences, unsigned
figures, sentence-final figures) and the Sakhir shared-venue bug.

Waiting to be measured (code committed, not yet run on the main model): stint conditions
(dry/wet/drying/changing), fragment joining, renumbering, concise-answer prompt.
Gemini free-tier daily quota ran out; resume with:

```bash
uv run python -m apex_core.evaluation run --case aus-2025-pace-nor-ver
uv run python -m apex_core.evaluation run --pause 10
uv run python -m apex_core.evaluation compare evals/runs/20261216-185833_agent_v1_rescored.json evals/runs/<new>.json
```

Never mix models in a baseline run (the lite fallback is weaker): check the summary's
"Mixed models" line.

## Roadmap (agreed with the author: the blueprint diagram is the target)

The current single agent is the agent *template*: it holds the orchestrator's position and
does the Race and Tyre agents' work until M3 splits it. Each specialist will be a
configuration of it (name, instructions, tools) under a LangGraph orchestrator.

| Milestone | Blueprint boxes |
|---|---|
| Done | F1 data platform, PostgreSQL, OpenF1/Jolpica, shared tools (4), Redis, job queue |
| M1 (in progress) | standings ingestion + `get_standings`, `get_weather`, `get_pit_stops` built; to measure |
| M2 | Research & RAG agent, hybrid retrieval, Qdrant, FIA documents |
| M3 | orchestrator + Race, Tyre, Performance, Verification agents; Langfuse/OTel |
| M4 | conversation service, chat UI, auth, dashboard API; **race replay**: track map with cars as circles (OpenF1 location data, free for past sessions) and time-aware Q&A ("as of lap 34") |
| M5 | ML (tyre degradation, lap time, Monte Carlo), **Strategy** and **Prediction** agents, model serving/registry; strategy "what if" questions |
| M6 (optional) | **live mode** during sessions: OpenF1 paid real-time access (MQTT/WebSocket); author-only at first (public rebroadcast of live data is the sensitive case). Live location/car_data/intervals feeds were unavailable when checked, so the live map may stay replay-only |

Rules carried forward:
- Strategy answers say what the data suggests ("consistent with an undercut"), never a
  team's internal reasoning unless a source states it. Add an eval case for this.
- Replay/live tools only use data up to the current moment; never announce a result early.
- FastF1 data is private-only (personal F1TV account).
- Present order changes explicitly and let the author decide; never silently deviate
  from the blueprint.
