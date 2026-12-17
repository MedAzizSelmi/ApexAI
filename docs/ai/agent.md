# The Apex agent (v0.1, first vertical slice)

_The first working slice of the multi-agent system in the blueprint. Implements ADR-0004._

```
question ──► model ──(tool calls)──► tools ──► model ──► ... ──► verify ──► answer
                                                ▲                   │
                                                └── unsupported ────┘ (one revision)
```

## Principles

1. **The model decides, the tools compute.** Every number in an answer comes from a deterministic tool over the database. The model chooses which tools to call and explains the results.
2. **Bounded.** A tool-call budget (default 8) caps cost and prevents loops. When it's spent, tools are withdrawn and the model must answer with what it has.
3. **Verified.** Before an answer is returned, every decimal figure in it is checked against the tool evidence. A figure is accepted if it equals a decimal value a tool returned, or the difference between two values *of the same field* written with at least 2 decimals (for example "0.436 s slower" from two drivers' mean lap times), at the precision it's written with. Integers (positions, laps, ids) never support decimal figures. The first version allowed differences between any two numbers, which let invented weather figures through; see the engineering log. If something is unsupported, the model gets **one** chance to correct itself. Anything still unsupported is **flagged in the answer**, never silently passed on.
4. **Honest about data.** Tools report missing and partial data (from `session_data_coverage`) and their own method limits, and the model is instructed to pass them on.
5. **Provider-independent.** The agent depends on an `LLMClient` protocol. Production uses LiteLLM (any provider, or a local model); tests use a scripted LLM, so they're deterministic, free and need no API key.

## Tools (`apex_core.intelligence.tools`)

| Tool | Purpose |
|---|---|
| `find_session` | Year + Grand Prix name, country, city, circuit or round → session id, plus which datasets exist. Word-prefix matching ("Austria" → "Austrian GP", but "USA" ≠ "Lusail"). Ambiguity returns candidates instead of guessing |
| `get_session_results` | Classification, gaps, points and status; Q1/Q2/Q3 for qualifying. Includes sources and license |
| `compare_stint_pace` | Per tyre stint: compound, clean-lap mean/median/best and lap-time trend per lap of tyre age (2023+) |
| `get_data_coverage` | What exists for a session, and what `partial` / `unavailable` / `not_applicable` mean |

Each tool has a **Pydantic input contract**, which becomes the JSON schema the model sees and rejects invalid arguments with a readable error. Each returns `data`, `sources` and `caveats`. Errors go back to the model as text, so it can recover (for example by retrying with a more specific name).

**Pace method (`compare_stint_pace`).** Clean laps exclude in-laps, out-laps, deleted laps and laps more than 7% slower than the stint's **fastest** lap. The reference was the median until the first live run: in Australia 2025 most of one stint ran behind the safety car on a drying track, so the median itself was a 134 s lap and nothing got filtered. Safety-car periods aren't identified directly yet (the neutralisations table is still empty); their laps drop out only because they're slow, and the caveat says so. Stints with fewer than 5 clean laps are marked `representative: false` and get no trend. The trend is a least-squares slope of lap time against tyre age. It's **not fuel-corrected**: burning fuel makes cars faster, so the trend understates pure tyre degradation. The tool says so in its caveats. Only `confirmed` stints are used, so contradictory provider records are excluded.

## Using it

Add to `.env`:

```
LLM_MODEL=<provider>/<model>
LLM_API_KEY=<key>
LLM_FALLBACK_MODEL=<provider>/<model>   # optional
```

`LLM_MODEL` uses LiteLLM's `provider/model` naming (for example `openai/…`, `anthropic/…`, `gemini/…`). Use a model from your provider that supports **tool calling**. A free local option is `ollama/<model>` with no key, though small local models call tools less reliably.

```bash
uv run python -m apex_core.intelligence ask "How did Norris's tyre pace compare to Verstappen's in Australia 2025?"
uv run python -m apex_core.intelligence ask "Who was on pole at Monza in 2024?" --json
```

```http
POST /api/v1/agent/run
{"question": "Who won the 2025 Australian Grand Prix?"}
```

The response contains `answer`, `trace` (each tool call with arguments, success and duration), `sources`, `grounding` (figures checked / unsupported), token `usage` and `revisions`.

## Resilience

Providers are sometimes briefly unavailable. For example, a newly released model answered *"This model is currently experiencing high demand"* (HTTP 503) on its first real use.

- **Temporary errors are retried** with exponential backoff (2 s, then 4 s): overloaded (503), rate-limited (429), timeouts, connection errors and other 5xx.
- **Optional fallback model:** set `LLM_FALLBACK_MODEL` (for example an older, less busy model). It's used only when the main model is still unavailable after retries.
- **Retired models:** providers retire model names (a 404 "no longer available"). Such a model is skipped without retries; if every configured model is retired, the agent reports a configuration error naming them, so update `LLM_MODEL` / `LLM_FALLBACK_MODEL`.
- **Each answer records which model produced it** (`models` in the result). That matters for evaluations, which must compare like with like.
- **Permanent errors** (invalid key, bad request) are raised immediately, not retried.
- If nothing can answer, the CLI prints one clear message, and the API returns **503** with the reason.
- **Model parameters:** `temperature` is only sent when explicitly configured, and unsupported options are dropped (some reasoning models reject `temperature`), so switching providers doesn't break requests.

## Tests

- `test_agent_tools.py`: each tool over real ingested data (isolated to year 2099).
- `test_agent.py`: the graph with a scripted LLM. Covers a grounded answer, a hallucinated figure that's corrected after verification, a persistent hallucination that's flagged, the budget forcing an answer, and tool errors returned to the model.
- `apps/api/tests/test_agent_api.py`: the endpoint, a missing LLM configuration (503), and input validation.

## Known limits (next steps)

- Only decimal figures are verified; whole numbers (positions, laps) aren't yet.
- One agent with four tools. The blueprint's specialist agents (strategy, tyre, research/RAG, prediction) come in Epic 4, built on this same tool contract.
- No streaming yet. The chat UI will stream each step over WebSocket.
- An **evaluation set** (benchmark questions with expected tool calls and facts) is the next quality step, so model or prompt changes can be measured (Epic 7).

## Stint conditions and numbering

`compare_stint_pace` labels each stint with its track **conditions**, from the weather
samples taken during its laps and the tyre compound: `dry`, `wet`, `drying` (intermediates
or wets with no rain falling), `changing` (rain in some samples, or rain on slicks) or
`unknown` (no samples). When any stint is drying or changing, a caveat tells the model that
trends there reflect the track, not tyre wear. Stints are numbered 1, 2, 3 in lap order;
provider numbers aren't shown because they can skip (contradictory fragments excluded).

**Fragments are joined.** OpenF1 can split one real stint into pieces (Australia 2025: one-lap
"stints" on laps 1, 2 and 3 behind the safety car, then the same tyres to lap 33). Adjacent
stints on the same compound are joined unless a pit stop separates them; without pit data,
a stint starting on fresh tyres (age 0) counts as a real change. Stored data stays exactly
as the provider sent it: joining is analysis, done in the tool, and reported in a caveat.
A lap where at least half the field has a pit record without stationary time is a
pass-through (e.g. behind the safety car), not a stop. OpenF1 records a stop on the new
stint's first lap.

## M1 tools: standings, weather, pit stops

- `get_standings(year, kind, after_round, limit)`: official drivers' or constructors'
  standings after the latest stored round (or a given one), with wins and points behind
  the leader. Caveats for an unfinished season, excluded entries (Schumacher 1997) and
  pre-1991 dropped scores. Needs no session, so the prompt no longer forces find_session.
- `get_weather(session_id)`: air/track temperature and humidity (start, end, min, max),
  wind, the share of samples with rain falling, and rain periods as lap ranges of the race
  leader.
- `get_pit_stops(session_id, drivers)`: real stops only (field pass-throughs excluded),
  with pit-lane and stationary time and the compound before and after each stop.

The prompt also gained a rule for "why" questions: explain from the evidence, never claim
to know a team's internal reasoning.
