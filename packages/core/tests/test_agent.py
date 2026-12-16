"""The agent graph with a scripted LLM: tool loop, budget, verification and revision."""

import pytest
from agent_helpers import ScriptedLLM, call, last_tool_data, say
from apex_core.ingestion import IngestionPipeline
from apex_core.intelligence.agent import run_agent
from apex_core.intelligence.grounding import evidence_values, figures_in, verify
from conftest import new_session
from ingestion_helpers import isolate
from jolpica_helpers import fake_jolpica_batch
from openf1_helpers import fake_openf1_batch


@pytest.fixture
def sessions(connection, load_fixture):
    for batch in (isolate(fake_jolpica_batch(load_fixture)), isolate(fake_openf1_batch())):
        with new_session(connection) as setup:
            IngestionPipeline(setup).ingest(batch)
            setup.commit()
    return lambda: new_session(connection)


FIND = call("find_session", {"year": 2099, "grand_prix": "Austria"})
PACE = call(
    "compare_stint_pace",
    lambda m: {"session_id": last_tool_data(m)["data"]["session_id"], "drivers": ["VER", "LEC"]},
    call_id="c2",
)


def test_answer_grounded_in_tool_results(sessions):
    llm = ScriptedLLM(
        [FIND, PACE, say("Verstappen averaged 69.675 s on mediums, with a best lap of 69.600 s.")]
    )
    result = run_agent("How was Verstappen's pace in Austria 2099?", llm, sessions)

    assert [t["tool"] for t in result.trace] == ["find_session", "compare_stint_pace"]
    assert all(t["ok"] for t in result.trace)
    assert result.grounding == {"checked": 2, "unsupported": [], "grounded": True}
    assert result.revisions == 0 and "⚠" not in result.answer
    assert "apex_test2 (internal_derived)" in result.sources
    assert result.usage["prompt_tokens"] == 10 + 10 + 20
    assert result.models == ["scripted"]
    assert [o["tool"] for o in result.observations] == ["find_session", "compare_stint_pace"]
    assert "observations" not in result.as_dict()  # kept out of API responses


def test_unsupported_figure_triggers_one_revision(sessions):
    llm = ScriptedLLM(
        [
            FIND,
            PACE,
            say("Verstappen averaged 68.912 s."),  # invented
            say("Verstappen averaged 69.675 s."),  # corrected after verification
        ]
    )
    result = run_agent("Verstappen pace?", llm, sessions)
    assert result.revisions == 1
    assert result.grounding["grounded"] and result.answer == "Verstappen averaged 69.675 s."
    feedback = llm.calls[-1]["messages"][-1]["content"]
    assert "68.912" in feedback and "not supported" in feedback


def test_persistent_hallucination_is_flagged_not_hidden(sessions):
    llm = ScriptedLLM([FIND, PACE, say("It was 68.912 s."), say("Definitely 68.912 s.")])
    result = run_agent("Verstappen pace?", llm, sessions)
    assert result.grounding["unsupported"] == ["68.912"]
    assert "⚠ Verification" in result.answer and "68.912" in result.answer


def test_tool_budget_forces_an_answer(sessions):
    looping = [
        call("find_session", {"year": 2099, "grand_prix": "Austria"}, f"c{i}") for i in range(3)
    ]
    llm = ScriptedLLM([*looping, say("I could not finish the analysis.")])
    result = run_agent("Loop forever", llm, sessions, max_tool_calls=3)
    assert len(result.trace) == 3
    assert llm.calls[-1]["tools"] is None  # tools withdrawn once the budget is spent
    assert "Tool budget reached" in llm.calls[-1]["messages"][-1]["content"]


def test_tool_errors_are_returned_to_the_model(sessions):
    llm = ScriptedLLM(
        [
            call("find_session", {"year": 2099, "grand_prix": "Narnia"}),
            call("no_such_tool", {}, "c2"),
            say("I couldn't find that race."),
        ]
    )
    result = run_agent("Narnia GP?", llm, sessions)
    assert [t["ok"] for t in result.trace] == [False, False]
    assert "Narnia" in result.trace[0]["error"]
    assert "unknown tool" in result.trace[1]["error"]
    second_call_messages = llm.calls[1]["messages"]
    assert "No 2099 meeting matches" in second_call_messages[-1]["content"]


# --------------------------------------------------------------------------- grounding


def test_grounding_accepts_rounding_and_differences():
    evidence = evidence_values(
        {"drivers": [{"mean_s": 80.965}, {"mean_s": 81.401}], "label": "x", "flag": True}
    )
    assert verify("80.97 vs 81.40: 0.436 s apart, best 1:20.965", evidence).grounded
    assert verify("79.999", evidence).unsupported == ["79.999"]
    assert [f.text for f in figures_in("P3 in 2023, lap 45")] == []  # integers aren't checked
    # live (Monaco 2024): "Trend: -0.055" was rejected because figures are read unsigned
    trends = evidence_values({"stints": [{"trend_s_per_lap": -0.055}, {"trend_s_per_lap": 0.02}]})
    assert verify("Trend: -0.055 s/lap, then +0.020", trends).grounded
    # live gap: a figure ending a sentence was never checked
    assert [f.text for f in figures_in("He averaged 89.862. Best 1:27.126.")] == [
        "89.862",
        "1:27.126",
    ]
    assert [f.text for f in figures_in("version 1.2.3 and 10.5.1")] == []  # not figures


def test_grounding_rejects_figures_assembled_from_unrelated_numbers():
    """Live: a weather answer (no weather tool exists) quoted '18.5' and '21.0' degrees and
    passed: differences of any two evidence numbers (positions, points, laps, gaps) cover
    almost every short figure. Both are accepted by the old rule with this evidence."""
    gaps = [0.895, 8.481, 12.773, 15.0, 15.588, 16.395, 18.389, 19.442, 20.026, 20.701]
    gaps += [21.218, 22.113, 22.851, 32.597, 37.416]
    points = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1, 0, 0, 0, 0, 0]
    evidence = evidence_values(
        {
            "session_id": 807,
            "results": [
                {"position": i + 1, "grid": (i * 7) % 20 + 1, "laps": 57}
                | {"points": points[i], "gap_s": gap}
                for i, gap in enumerate(gaps)
            ],
        }
    )
    assert verify("Track temperature 18.5 °C to 21.0 °C", evidence).unsupported == [
        "18.5",
        "21.0",
    ]
    # a real difference within one field, written as computed, still passes
    assert verify("P2 to P3 was 4.292 s", evidence).grounded  # 12.773 - 8.481
    # the same difference at 1 decimal can't be told apart from chance
    assert verify("P2 to P3 was 4.3 s", evidence).unsupported == ["4.3"]
