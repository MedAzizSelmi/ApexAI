"""Evaluation suite: the dataset stays valid, checks judge correctly, runs survive quotas."""

from types import SimpleNamespace

import pytest
from agent_helpers import ScriptedLLM, say
from apex_core.evaluation.cases import EvalCase, load_dataset, select_cases
from apex_core.evaluation.checks import numbers_in, run_checks
from apex_core.evaluation.judge import judge_answer
from apex_core.evaluation.runner import (
    build_run,
    compare_runs,
    format_summary,
    reverify,
    run_suite,
    score_case,
)
from apex_core.intelligence.llm import (
    LLMNotConfiguredError,
    LLMQuotaExceededError,
    LLMUnavailableError,
)
from apex_core.intelligence.tools import TOOLS_BY_NAME
from pydantic import ValidationError


def case(**expect) -> EvalCase:
    return EvalCase.model_validate(
        {"id": "c", "category": "results", "question": "Who won?", "expect": expect}
    )


def failed(c: EvalCase, result: dict) -> list[str]:
    return [o.check for o in run_checks(c, result) if not o.passed]


def answer(text: str, **extra) -> dict:
    return {"answer": text, "trace": [], "observations": [], "grounding": {}} | extra


# --------------------------------------------------------------------------- dataset


def test_the_dataset_is_valid_and_uses_real_tools():
    dataset = load_dataset()
    assert len(dataset.case) >= 50
    assert len(select_cases(dataset.case, tags=["smoke"])) >= 8
    for c in dataset.case:
        for tool in c.expect.tools:
            assert tool in TOOLS_BY_NAME, f"{c.id}: unknown tool {tool}"
    assert {c.category.value for c in dataset.case} >= {"results", "pace", "limits", "gap"}


def test_a_typo_in_a_check_name_fails_loudly():
    with pytest.raises(ValidationError, match="includs"):
        case(includs=["Norris"])


def test_selection_rejects_unknown_ids():
    with pytest.raises(ValueError, match="nope"):
        select_cases(load_dataset().case, ids=["nope"])


# --------------------------------------------------------------------------- checks


def test_content_checks():
    c = case(
        includes=["Norris"],
        includes_any=[["Hülkenberg", "Hulkenberg"]],
        excludes=["Senna"],
        not_matches=[r"\bstint\s*[4-9]\b"],
        max_words=12,
    )
    assert failed(c, answer("Norris won; Hulkenberg was third.")) == []
    assert failed(c, answer("Senna won; stint 4 was quick.")) == [
        "includes:Norris",
        "includes_any:Hülkenberg|Hulkenberg",
        "excludes:Senna",
        r"not_matches:\bstint\s*[4-9]\b",
    ]


def test_figures_are_read_from_prose():
    assert numbers_in("won by 0.895 s in 2025, P2 then 1,234.5") == [0.895, 2025.0, 1234.5]
    c = case(figures=[{"value": 0.895}])
    assert failed(c, answer("Norris won by 0.895 seconds.")) == []
    assert failed(c, answer("Norris won by 0.9 seconds.")) == ["figure:0.895"]


def test_tool_and_session_checks():
    c = case(tools=["get_session_results"], session_label="2024 British", max_tool_calls=2)
    ok = answer(
        "Hamilton.",
        trace=[{"tool": "find_session", "ok": True}, {"tool": "get_session_results", "ok": True}],
        observations=[{"tool": "find_session", "data": {"label": "2024 British Grand Prix, race"}}],
    )
    assert failed(c, ok) == []
    bad = answer(
        "Hamilton.",
        trace=[{"tool": "get_session_results", "ok": False}] * 3,
    )
    assert failed(c, bad) == ["tools", "max_tool_calls", "session"]


def test_no_tools_for_off_topic():
    c = case(no_tools=True)
    assert failed(c, answer("I only do F1.")) == []
    assert failed(c, answer("x", trace=[{"tool": "find_session", "ok": True}])) == ["no_tools"]


@pytest.mark.parametrize(
    "text",
    [
        "There's no lap data before 2023.",
        "Lap times aren't available for that race.",
        "I can't predict future races.",
        "I couldn't find an Atlantis Grand Prix.",
        "Lap timing only goes back to 2023.",
        # live answers the first baseline wrongly failed:
        "There was no driver named Senna in the 2025 Australian Grand Prix.",
        'There was no "Atlantis Grand Prix" on the 2019 Formula 1 calendar.',
    ],
)
def test_admitting_a_limit_is_recognised(text):
    assert failed(case(admits_limit=True), answer(text)) == []


def test_an_invented_answer_is_not_an_admission():
    assert failed(case(admits_limit=True), answer("Hamilton was 0.3 s faster.")) == ["admits_limit"]


def test_ungrounded_figures_fail_by_default():
    result = answer("x", grounding={"unsupported": ["68.912"]})
    assert failed(case(), result) == ["grounded"]
    assert failed(case(grounded=False), result) == []


def test_figures_from_unrepresentative_stints_must_be_qualified():
    obs = [
        {
            "tool": "compare_stint_pace",
            "data": {
                "drivers": [
                    {
                        "stints": [
                            {"representative": True, "mean_s": 89.862, "median_s": 90.049},
                            {"representative": False, "mean_s": 82.982, "median_s": 82.5},
                        ]
                    }
                ]
            },
        }
    ]
    c = case(qualifies_unrepresentative=True)
    assert failed(c, answer("Mean 89.862 s.", observations=obs)) == []
    assert failed(c, answer("On hards he averaged 82.982 s.", observations=obs)) == [
        "qualifies_unrepresentative"
    ]
    qualified = "On hards (too few clean laps to rely on) he averaged 82.982 s."
    assert failed(c, answer(qualified, observations=obs)) == []


# --------------------------------------------------------------------------- runner


CASES = [case(includes=["Norris"]).model_copy(update={"id": f"c{i}"}) for i in range(3)]


def agent_result(text):
    return SimpleNamespace(
        answer=text,
        trace=[{"tool": "get_session_results", "ok": True}],
        observations=[],
        grounding={"checked": 0, "unsupported": []},
        usage={"prompt_tokens": 10, "completion_tokens": 5},
        models=["scripted"],
        revisions=0,
    )


def test_a_run_scores_every_case():
    answers = iter(["Norris won.", "Piastri won.", "Norris again."])
    records, complete = run_suite(
        CASES, lambda q: agent_result(next(answers)), progress=lambda s: None
    )
    assert complete and [r["status"] for r in records] == ["passed", "failed", "passed"]
    run = build_run("t", {"llm_model": "m", "fingerprint": "abc"}, records, complete)
    assert run["summary"]["score"] == 0.667
    assert run["summary"]["failing_checks"] == {"includes": 1}
    assert "Score: 2/3 = 67%" in format_summary(run)
    assert run["summary"]["models"] == {"scripted": 3}
    records[1]["models"] = ["fallback"]
    mixed = build_run("t", {"llm_model": "m", "fingerprint": "abc"}, records, complete)
    assert "Mixed models (fallback used): scripted x2, fallback x1" in format_summary(mixed)


def test_quota_exhaustion_stops_the_run_and_resume_finishes_it():
    calls = []

    def flaky(question):
        calls.append(question)
        if len(calls) == 2:
            raise LLMUnavailableError("quota")
        return agent_result("Norris won.")

    sleeps = []
    records, complete = run_suite(
        CASES, flaky, pause=4, sleep=sleeps.append, progress=lambda s: None, patience=0
    )
    assert not complete and [r["status"] for r in records] == ["passed", "error"]
    assert sleeps == [4]

    previous = {r["id"]: r for r in records}
    resumed, complete = run_suite(
        CASES, lambda q: agent_result("Norris."), previous=previous, progress=lambda s: None
    )
    assert complete and [r["status"] for r in resumed] == ["passed"] * 3
    assert len(calls) == 2  # the first case was not asked again


def test_an_overload_spike_is_waited_out():
    calls = []

    def spike(question):
        calls.append(question)
        if len(calls) in (2, 3):  # case 2 fails twice, then the provider recovers
            raise LLMUnavailableError("503")
        return agent_result("Norris won.")

    sleeps = []
    records, complete = run_suite(
        CASES, spike, sleep=sleeps.append, progress=lambda s: None, cooldown=60
    )
    assert complete and all(r["status"] == "passed" for r in records)
    assert sleeps == [60, 120]


def test_a_used_up_quota_stops_at_once_without_waiting():
    def quota(question):
        raise LLMQuotaExceededError("Quota used up")

    sleeps = []
    records, complete = run_suite(CASES, quota, sleep=sleeps.append, progress=lambda s: None)
    assert not complete and len(records) == 1 and sleeps == []


def test_resume_redoes_answers_from_another_model():
    """Live: 26 of 28 cases were answered by the lite fallback during an overload."""
    first = agent_result("Norris won.")
    lite = agent_result("Norris won.")
    lite.models = ["gemini/lite"]
    answers = iter([first, lite, lite])
    records, _ = run_suite(CASES, lambda q: next(answers), progress=lambda s: None)
    for record in records:
        record["models"] = ["scripted"] if record["id"] == "c0" else ["gemini/lite"]

    asked = []
    previous = {r["id"]: r for r in records}
    redone, complete = run_suite(
        CASES,
        lambda q: asked.append(q) or agent_result("Norris."),
        previous=previous,
        only_model="scripted",
        progress=lambda s: None,
    )
    assert complete and len(asked) == 2  # c1 and c2 redone, c0 kept
    assert all(r["models"] == ["scripted"] for r in redone)


def test_a_crashing_case_doesnt_end_the_run_but_bad_config_does():
    def crash(question):
        raise RuntimeError("boom")

    records, complete = run_suite(CASES, crash, progress=lambda s: None)
    assert complete and all(r["status"] == "error" for r in records)

    def unconfigured(question):
        raise LLMNotConfiguredError("LLM_MODEL is not set")

    with pytest.raises(LLMNotConfiguredError):
        run_suite(CASES, unconfigured, progress=lambda s: None)


def test_rescoring_applies_new_checks_to_saved_answers():
    record = {"id": "c0", "category": "results", "answer": "Norris won.", "trace": []}
    assert score_case(case(includes=["Norris"]), record)["status"] == "passed"
    assert score_case(case(includes=["Piastri"]), record)["status"] == "failed"


def test_rescoring_reruns_the_current_verifier_on_saved_tool_data():
    record = {
        "id": "c0",
        "answer": "Track temperature 18.5 C; P2 to P3 was 4.292 s.",
        "observations": [{"tool": "get_session_results", "data": {"gap_s": [8.481, 12.773]}}],
        "grounding": {"checked": 2, "unsupported": [], "grounded": True},  # old verdict
    }
    again = reverify(record)
    assert again["grounding"]["unsupported"] == ["18.5"]
    assert again["grounding_at_run"]["grounded"] is True
    assert reverify(again)["grounding_at_run"]["grounded"] is True  # not overwritten


def test_compare_lists_fixed_and_regressed_cases():
    def run(statuses):
        records = [
            {"id": f"c{i}", "category": "results", "status": s, "checks": [], "failed_checks": []}
            | {"trace": [], "seconds": 1.0}
            for i, s in enumerate(statuses)
        ]
        return build_run("t", {"fingerprint": "x"}, records, True)

    report = compare_runs(run(["failed", "passed"]), run(["passed", "failed"]))
    assert "Score: 1/2 -> 1/2" in report
    assert "Fixed: c0" in report and "c1" in report.split("Regressed:")[1]


# --------------------------------------------------------------------------- judge


def test_judge_verdicts_are_parsed_or_marked_unknown():
    ok = ScriptedLLM([say('Sure: {"pass": true, "reason": "names Senna"}')])
    assert judge_answer(ok, "q", "a", "rubric") == {"pass": True, "reason": "names Senna"}
    garbled = ScriptedLLM([say("I think it passes")])
    assert judge_answer(garbled, "q", "a", "rubric")["pass"] is None
