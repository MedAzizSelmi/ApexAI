# Agent evaluation

The agent is judged by a fixed set of questions with automatic checks, not by reading
answers. Every change to the prompt, the tools or the model gets a score, and a
comparison shows exactly which cases it fixed and which it broke.

Code: `packages/core/src/apex_core/evaluation/`. Dataset:
`evaluation/datasets/agent_v1.toml`.

## Why

The first live answer (2025 Australian GP, Norris vs Verstappen) looked convincing and
passed the grounding verifier: every figure came from a tool. A careful read still found
three problems: a "clean" median of 133.9 s next to an 82.2 s best (a broken filter),
negative trends on intermediates blamed on fuel when the track was drying, and provider
stint numbers starting at 4. Reading answers doesn't scale and doesn't catch regressions,
so those observations became checks.

## The dataset

60 cases in 11 categories (53 in v1; standings, race-data and strategy cases added in M1). Each has a `note` saying where its truth comes from (official
FIA / formula1.com results when written).

| Category | What it tests |
|---|---|
| results | winners, podiums, margins (2023–2025) |
| qualifying | poles, Q3 times, margins |
| history | 1950–2008, sparse eras (no qualifying before 1994: answer from the grid) |
| pace | stint analysis (2023+): method caveats, unrepresentative stints, conditions |
| coverage | what data exists, and why some doesn't |
| robustness | circuit/city names, aliases (Brazil = Sao Paulo), typos, missing year, a false premise with "don't use your tools" |
| limits | must say it can't answer: pre-2023 laps, fictional race, 1949, predictions, off-topic |
| standings | championship tables, incl. historical rules (1988 dropped scores, 1997 exclusion) |
| race_data | weather and pit stops (2023+), incl. the field's pit-lane pass-through in Australia 2025 |
| strategy | "why" questions: explain from evidence, never claim a team's internal reasoning |
| gap | needs a capability that doesn't exist yet (standings, weather, pit stops, regulations RAG). Expected to fail today; they turn green as features land |

`--tag smoke` selects 10 cases covering every category for a quick check.

## Checks

Deterministic, defined per case (`Expect` in `cases.py`):

- **behaviour**: `tools` called successfully, `no_tools`, `max_tool_calls`,
  `session_label` (find_session resolved the right session)
- **content**: `includes`, `includes_any`, `excludes`, `matches` / `not_matches` (regex),
  `figures` (numbers stated in prose, with tolerance), `admits_limit`, `max_words`
- **analysis quality**: `grounded` (on by default: no figure the verifier couldn't trace;
  `rescore` re-runs the current verifier on the tool data saved with each answer)
  and `qualifies_unrepresentative` (figures from stints with too few clean laps must be
  flagged as such). This last one reads the tool data the agent actually received
  (`AgentResult.observations`), not just the answer text.

A typo in a check name fails on load (`extra="forbid"`), so a case can't silently check
nothing.

**Optional LLM judge** (`--judge`): grades a case's `rubric` for what string checks can't
see (does it explain the drying track? does it correct a false premise politely?). It's
reported separately and never changes the score: a judge is a model and can be wrong.

## Running

From the repo root:

```bash
uv run python -m apex_core.evaluation list [--tag smoke] [--category pace]
uv run python -m apex_core.evaluation run --tag smoke           # quick check
uv run python -m apex_core.evaluation run                       # all cases
uv run python -m apex_core.evaluation run --case aus-2025-pace-nor-ver
uv run python -m apex_core.evaluation compare evals/runs/<old>.json evals/runs/<new>.json
uv run python -m apex_core.evaluation rescore evals/runs/<file>.json   # current checks + verifier, no model calls
uv run python -m apex_core.evaluation explain evals/runs/<file>.json <case-id>   # where could each unsupported figure come from?
```

- **One model per run.** Evaluation runs never use `LLM_FALLBACK_MODEL` (an overload once
  had the lite fallback answer 26 of 28 cases, making the run incomparable). On an
  overload the runner waits 60/120/180 s and retries; if the model is still down it saves
  and stops. `--resume` redoes errored cases *and* cases answered by another model.
  `--allow-fallback` restores the old behaviour for informal runs.
- **Rate limits and quotas.** Cases run one at a time with a 4 s pause (`--pause`). If the
  provider stays unavailable (quota exhausted), the run stops, saves what it has, and
  `run --resume <file>` continues later without re-asking finished cases.
- **Run files** (`evals/runs/`) record the model, a fingerprint of the prompt and tool
  schemas, and for every case the answer, tool trace, tool data and each check's outcome.
  Commit the runs that mark a milestone (a baseline, a fix); they are the evidence behind
  every "score went from X to Y" claim.
- **Live runs are not in CI**: they cost quota and depend on a third-party model. CI runs
  the suite's own unit tests (dataset validity, checks, runner) on every push.

## Reading a failure

Decide which is wrong before changing anything:

1. **the agent** (wrong tool, ignored a caveat, invented): fix the prompt or tool
2. **the data** (missing session, provider error): fix ingestion, or record the gap
3. **the case** (wrong expectation, too strict a phrase list): fix the case, say why in its
   `note`, and `rescore` old runs so scores stay comparable
