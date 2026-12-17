# Engineering log

What was built, what broke, how it was diagnosed, and what it taught. Newest last.
Each entry is written so it can become a devlog post or an interview story.

## Epic 0: foundation (December 2026)

- Monorepo with two package managers on purpose: pnpm for TypeScript, uv for Python, one
  lockfile each at the root.
- **Port conflicts.** Docker PostgreSQL failed to authenticate with a French-language
  error: the connection was reaching one of two local Windows PostgreSQL servers on 5432
  and 5433. Fix: Docker on 55432. Lesson: when credentials are definitely right, check
  *which server* answers.
- **CI vs local.** The web job failed on `LayoutProps` types that Next.js generates at
  build time; locally they existed from earlier builds. Fix: `next typegen` before `tsc`.
  A nested `pnpm-workspace.yaml` in `apps/web` also had to merge into the root one.

## Epic 1: canonical data model and ingestion

- **Canonical model** with provenance on every row, `external_ids` for provider identity,
  `source_records` keeping raw JSON, `data_conflicts`, per-session `session_data_coverage`
  (available / partial / unavailable / not_applicable) and `ingestion_runs`.
- **Jolpica adapter.** Row-based pagination (a page can split a race; races are merged
  back). Legacy "SecondPractice" is really sprint qualifying on 2023+ sprint weekends.
- **Negative gaps in 2023.** First diagnosis, "provider bug", was wrong: a retired car's
  `Time.millis` is elapsed time, not race time. Fix: race time only for finishers, gaps
  only for lead-lap finishers, impossible times flagged `conflicting` and kept for review.
- **OpenF1 adapter.** Rate limit 3/s and 30/min. Australia 2025 stints came back inverted
  and overlapping. My first guess (zero-lap stints) was wrong; a diagnostic query from the
  data proved it. Fix: reject inverted stints, flag overlapping ones `conflicting`, mark
  coverage `partial`.
- **Identity across providers.** Pure, tested rules: meetings by season + round with dates
  within 3 days; drivers by car number + season confirmed by code or name; ambiguity is
  *held* for review, never guessed. **2026 driver swaps** between Red Bull and Racing Bulls
  held teams until constructors were matched per (driver, meeting) instead of per season.
  The regression test was proven to fail under the old rule.
- **Bulk upserts** for timing data: `ON CONFLICT ... WHERE IS DISTINCT FROM ... RETURNING
  (xmax = 0)` tells inserts from updates in one statement, so re-imports are idempotent
  and cheap.

## APEX-020: historical import (1950–2026)

- Backfill planner: provider-season units, newest first, resumable from `ingestion_runs`,
  current season always refreshed, a Celery task with a Redis lock.
- **1961–63 failed whole seasons** because some car numbers arrive as the text `"None"`.
  Fix: null markers plus row-level validation of the raw response, so one bad row is
  dropped with a warning naming season, round, driver and field.
- **Silent data loss found by reading a report.** Seasons 1950–2005 showed results only
  for races. A diagnostic query found thousands of "unknown session" warnings in runs
  marked *succeeded*: old schedules list only the race, so qualifying results pointed at
  a session that was never created. Fix: a results response also declares its session
  (the schedule's richer version wins on de-duplication). Re-import of 1994–2005 recovered
  every qualifying session the source has; the warning counts predicted the recovered
  sessions exactly. Lesson: "succeeded with warnings" needs monitoring, and the warning
  cap (500) hid the true scale.
- Result: 77 seasons, ~143k laps, 0 held identities.

## Agent v0.1

- LangGraph loop model → tools → verify, 8-tool budget, one revision. Four typed tools
  (find_session, get_session_results, compare_stint_pace, get_data_coverage), JSON schemas
  generated from Pydantic. Grounding verifier: every decimal figure must equal a tool value
  or a difference of two.
- **LLM choice.** Gemini free tier through LiteLLM (provider-agnostic, switch by config).
  The local GTX 1650 (4 GB) is too small for an agent LLM; it's reserved for embeddings,
  reranking and ML.
- **Provider failures, three kinds.** Unsupported `temperature` (send no default,
  `drop_params`); 503 "high demand" and 60 s timeouts (retries with backoff, fallback model,
  the answering model recorded); a retired fallback model returning 404 (skip it at once;
  if every model is retired, a clear configuration error). Lesson: an LLM dependency fails
  in more ways than a database does.
- **First live answer looked right and wasn't.** All 31 figures were grounded, the margin
  was correct, yet the "clean" median lap of one stint was 133.9 s next to an 82.2 s best:
  the clean-lap filter used the stint median, which is itself slow when most of a stint is
  behind the safety car. Fix: reference the fastest lap; stints with fewer than 5 clean laps
  are `representative: false` with no trend. The tool's caveat also over-claimed that
  safety-car laps were excluded (they aren't identified yet); the model repeated it and
  the verifier couldn't catch it, because it checks numbers, not claims. Lesson: grounding
  verifies provenance, not correctness, and tool caveats are part of the truth.

## Evaluation suite v1

- 53 cases in 8 categories (results, qualifying, history, pace, coverage, robustness,
  limits, gap), facts checked against official results, each with a `note` on its source.
- Deterministic checks on behaviour (tools, session resolved, tool budget), content
  (includes, regexes, numeric figures with tolerance, admitting limits, length) and
  analysis quality (grounded, unrepresentative stints must be flagged, read from the tool
  data the agent actually saw). Optional LLM judge, reported separately from the score.
- Run files record model and a fingerprint of the prompt and tool schemas; runs resume
  after quota exhaustion; `rescore` re-applies new checks for free; `compare` lists fixed
  and regressed cases.
- "Gap" cases encode missing capabilities (standings, weather, pit stops, regulations)
  and should turn green as features land.

## First evaluation run (2026-12-16)

- 29 of 53 cases before Google's servers overloaded (503 on both models): **27/29 passed,
  100% grounded**. Results 13/13, qualifying 4/4. The run stopped cleanly and resumes later.
- The pace failure was the known Australia issues (drying track, stint numbering), as
  intended: the checks were written from those observations.
- **The eval found a bug nobody was looking for.** "Who won the 2020 Sakhir Grand Prix?"
  failed after 7 `find_session` calls. The Sakhir GP ran at the Bahrain GP's circuit, which
  is in the town of Sakhir, so the name matched both meetings; asking again by name
  stripped "Grand Prix" as filler and stayed ambiguous, so the agent looped and guessed.
  Fix: a match on the meeting's own name beats a venue match, and the ambiguity caveat
  tells the model it can pass the round number. The same rule fixes 2020's Austrian vs
  Styrian GPs (both in Austria). The regression test mirrors the case and fails under the
  old logic. Lesson: a tool's error messages are part of its interface for the model; an
  ambiguity it can't resolve by following the instructions becomes a loop.

## Baseline: 47/53, and the verifier was weaker than it looked

- Full run: **47/53 (89%)**, one model throughout, "100% grounded". Failures: Sakhir
  (fixed), the Australia pace issues (known), two capability gaps (standings, pit stops),
  and two `admits_limit` failures.
- **Reading the failures, not just counting them.** The two `admits_limit` "failures" were
  correct answers ("There was no driver named Senna...") that my phrase list didn't
  recognise: a bug in the eval, fixed with those exact answers as test cases.
- **A pass that should have been a fail.** The weather gap case *passed*: the answer gave
  track temperatures, air temperatures and humidity, yet no tool returns weather. The
  verifier accepted "18.5" and "21.0" because it allowed differences between *any* two
  evidence numbers, including positions, points, laps and ids (21.0 = 25 points - 4
  points), and because it truncated evidence to the 400 smallest values. Even differences
  within one field were too permissive at 1 decimal: 15 race gaps give 105 differences
  between 0 and 37 s, so a random 1-decimal figure matches about a third of the time.
- **Fix:** evidence is (field, float) pairs; differences only between values of the same
  field and only for figures written with at least 2 decimals; integers never support
  decimal figures; no truncation. The prompt asks for differences with 3 decimals and
  forbids figures no tool returned. The regression test uses evidence on which the old rule
  accepts both figures. `rescore` now re-runs the current verifier on saved tool data, so
  the baseline is re-judged honestly without model calls.
- **A third hole, found while building `explain`** (traces each unsupported figure to the
  values or pairs that could produce it): the figure pattern refused a match when a "."
  followed, so any figure ending a sentence ("averaged 89.862.") was never checked.
- **A fix that broke something, caught by the next tool.** The stricter rule "regressed"
  two pace answers. `explain` showed why in seconds: "Trend: -0.055" next to evidence
  `trend_s_per_lap=-0.055`. Figures are read without their sign, so every negative value
  failed a direct match; the old rule had only passed them through a meaningless
  cross-field difference (-0.055 minus a gap of 0.0). Fixed by comparing magnitudes.
  Two bugs had been cancelling each other out.
- **Lesson:** "100% grounded" was a metric I trusted because I built it. A check that
  accepts too much looks exactly like a system that works. Test the tester: every check
  needs a case it must reject, built from realistic data, not toy numbers.

## First measured fix: stint conditions, numbering, concise answers

- Baseline after the verifier fixes: **48/53**. Target: `aus-2025-pace-nor-ver`, failing on
  the drying-track explanation and "Stint 4".
- `compare_stint_pace` now labels each stint's conditions from the weather samples during
  its laps plus the compound (inters with no rain = drying), adds a caveat when conditions
  change, and numbers stints 1..n in lap order. The prompt asks for a one-sentence answer
  first, under ~200 words, unrepresentative stints in one line.
- The prompt changed, so the config fingerprint changed: the gain is measured with a full
  run and `compare`, not one hand-picked answer.
- **First check failed, for a reason I hadn't predicted.** The answer still said "Stint 4",
  yet renumbering made a provider "4" impossible. Printing the tool data showed six *valid*
  stints per driver: OpenF1 had split the safety-car start into one-lap stints on laps 1,
  2 and 3, on the same intermediates. The eval check was right (a driver with 3 real stints
  shouldn't have a "Stint 4"); my diagnosis of *why* had been wrong. Fix: join adjacent
  same-compound stints with no pit stop between them, in the tool, leaving stored data raw.
- **A check loosened, with its reason recorded.** The model wrote "changing track
  conditions drove the trends, not tyre wear": correct, since rain flags were mixed during
  that stint, so the tool said "changing", not "drying". The case now accepts "changing
  conditions" and its note says why. Loosening a check is legitimate only with evidence
  from the data, never to make a number go up.
- **Second attempt: "Stint 5".** The drying explanation now passed, but the joining didn't
  work: OpenF1 records pit entries for all 17 running cars on laps 2, 3 and 4 (~13 s in the
  lane, no stationary time), consistent with the field being sent through the pit lane
  behind the safety car. Nobody changed tyres, but my rule treated them as stops. A lap
  where at least half the field has a record without stationary time is now a field
  pass-through, not a stop (not "no stationary time" alone: older data may lack it for
  real stops). Also an off-by-one: OpenF1 records a stop on the *new* stint's first lap
  (34, 44, 46), not the old stint's last. Lesson: when a fix doesn't work, print the data
  before changing the rule; the second guess was again wrong without it.
- **A test that passed here and failed on the author's machine**: an unordered `.first()`
  picked a different driver's stint. PostgreSQL guarantees no row order without ORDER BY.

## Measurement discipline

- An overload had the lite fallback answer 26 of 28 cases: a run on mixed models measures
  nothing. Evaluation runs now never use the fallback; overload spikes are waited out
  (60/120/180 s); a used-up quota (Gemini's "exceeded your current quota", a 429 like a
  rate limit but not temporary) stops at once instead of retrying for 6 minutes; the run
  checks the database before the first model call. `--resume` redoes answers from another
  model.
- Process: targeted runs (affected cases + smoke) after each fix, a full run per milestone.
- The fixes held: `aus-2025-pace-nor-ver` passed on the main model.

## M1: standings, weather, pit stops

- **Standings ingestion**: Jolpica `driverstandings/` and `constructorstandings/`, row-level
  validation like results, stored per meeting. Official totals, not summed race points:
  before 1991 only a driver's best results counted, so a sum would be wrong. A
  standings-only import fills an existing database in minutes.
- **Three tools**: `get_standings`, `get_weather` (rain periods mapped to the leader's
  laps), `get_pit_stops` (pass-throughs excluded, compound before/after from joined stints).
- **Eval**: the gap cases these cover moved to new categories (ids kept for comparability);
  new cases for 2023 points, 2024 constructors, Schumacher's 1997 exclusion, 1988's dropped
  scores, Verstappen's stop count in Australia (2, not the 5 that counting pass-throughs
  gives), and a strategy case that fails if the agent claims McLaren's internal reasoning.

- **1954 standings failed: 1/7 of a point.** At the 1954 British GP seven drivers shared
  the fastest lap and each got 1/7 point (published 0.142857); shared drives split points
  into thirds. Points were numeric(6,2), so those standings rows were rejected. I
  suspected the same limit had silently dropped 1950s *race result* rows too; a query of
  the import warnings found none, and re-importing 1954 showed all 212 results unchanged:
  the fractional fastest-lap point appears only in the standings. Checked, not assumed.
  Fix: migration 0005 widens points to numeric(8,4) and the mapper rounds provider values
  to 4 places instead of rejecting them.

## Next

Baseline run → fix drying-track explanation, stint numbering, answer length → measure.
Then standings/weather/pit tools, RAG over FIA regulations, chat UI, ML models.
