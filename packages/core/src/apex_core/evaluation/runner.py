"""Run cases through the agent, score them, save the run, compare runs.

A run file records everything needed to understand a score later: the configuration
(model, prompt fingerprint), every answer, its tool trace and each check's outcome.
"""

from __future__ import annotations

import hashlib
import json
import statistics
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from apex_core.evaluation.cases import EvalCase
from apex_core.evaluation.checks import run_checks
from apex_core.evaluation.judge import judge_answer
from apex_core.intelligence.grounding import evidence_values, verify
from apex_core.intelligence.llm import (
    LLMClient,
    LLMNotConfiguredError,
    LLMQuotaExceededError,
    LLMUnavailableError,
)

Ask = Callable[[str], Any]  # question -> AgentResult


def config_fingerprint(**config: Any) -> str:
    """Short hash of whatever shapes the agent (prompt, tool schemas), to tell runs apart."""
    blob = json.dumps(config, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def _record(case: EvalCase) -> dict[str, Any]:
    return {
        "id": case.id,
        "category": case.category.value,
        "tags": case.tags,
        "question": case.question,
    }


def reverify(record: dict[str, Any]) -> dict[str, Any]:
    """Re-run the CURRENT grounding verifier on a saved answer, from the tool data saved
    with it. Keeps the verdict given at run time as grounding_at_run."""
    evidence = [
        pair for obs in record.get("observations", []) for pair in evidence_values(obs["data"])
    ]
    return record | {
        "grounding": verify(record.get("answer") or "", evidence).as_dict(),
        "grounding_at_run": record.get("grounding_at_run", record.get("grounding")),
    }


def score_case(case: EvalCase, outcome: dict[str, Any]) -> dict[str, Any]:
    checks = run_checks(case, outcome)
    failed = [c for c in checks if not c.passed]
    return outcome | {
        "status": "failed" if failed else "passed",
        "checks": [c.as_dict() for c in checks],
        "failed_checks": [f"{c.check}: {c.detail}" for c in failed],
    }


def run_case(
    case: EvalCase, ask: Ask, judge: LLMClient | None = None
) -> tuple[dict[str, Any], bool]:
    """Returns (record, stop). stop=True when the provider is out (quota/outage)."""
    record = _record(case)
    started = time.perf_counter()
    try:
        result = ask(case.question)
    except LLMNotConfiguredError:
        raise
    except LLMQuotaExceededError as exc:
        return record | {"status": "error", "error": str(exc)[:500], "quota": True}, True
    except LLMUnavailableError as exc:
        return record | {"status": "error", "error": str(exc)[:500]}, True
    except Exception as exc:  # one broken case must not end the run
        return record | {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:500]}, False
    outcome = record | {
        "answer": result.answer,
        "trace": result.trace,
        "observations": result.observations,
        "grounding": result.grounding,
        "usage": result.usage,
        "models": result.models,
        "revisions": result.revisions,
        "seconds": round(time.perf_counter() - started, 2),
    }
    scored = score_case(case, outcome)
    if judge is not None and case.expect.rubric:
        try:
            scored["judge"] = judge_answer(judge, case.question, result.answer, case.expect.rubric)
        except (LLMUnavailableError, LLMNotConfiguredError) as exc:
            scored["judge"] = {"pass": None, "reason": f"judge unavailable: {exc}"[:300]}
    return scored, False


def run_suite(
    cases: list[EvalCase],
    ask: Ask,
    *,
    judge: LLMClient | None = None,
    pause: float = 0.0,
    previous: dict[str, dict[str, Any]] | None = None,
    only_model: str | None = None,
    patience: int = 3,
    cooldown: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[str], None] = print,
) -> tuple[list[dict[str, Any]], bool]:
    """Run every case not already completed in `previous`. Returns (records, complete).

    With only_model, a previous answer from any other model (a fallback) is redone, so a
    resumed run ends up measured on one model.
    """
    previous = previous or {}
    records: list[dict[str, Any]] = []
    stopped = False

    def needs_run(case: EvalCase) -> bool:
        record = previous.get(case.id)
        if record is None or record.get("status") == "error":
            return True
        return only_model is not None and set(record.get("models") or []) != {only_model}

    todo = [c for c in cases if needs_run(c)]
    done = 0
    for case in cases:
        if case not in todo or stopped:
            if case.id in previous:
                records.append(previous[case.id])
            continue
        if done and pause:
            sleep(pause)
        done += 1
        record, stopped = run_case(case, ask, judge)
        # Overload spikes clear within minutes: wait (60 s, 120 s, ...) before giving up.
        for attempt in range(1, patience + 1):
            if not stopped or record.get("quota"):
                break  # nothing to wait for when the quota itself is used up
            progress(f"Provider unavailable; waiting {cooldown * attempt:.0f} s, then retry.")
            sleep(cooldown * attempt)
            record, stopped = run_case(case, ask, judge)
        records.append(record)
        mark = {"passed": "PASS", "failed": "FAIL", "error": "ERR "}[record["status"]]
        detail = "; ".join(record.get("failed_checks", [])) or record.get("error", "")
        progress(f"[{done}/{len(todo)}] {mark} {case.id}" + (f"  ({detail})" if detail else ""))
        if stopped:
            progress(
                "Quota used up: continue after it resets with --resume."
                if record.get("quota")
                else "Provider still unavailable. Saved; continue later with --resume."
            )
    complete = not stopped and all(c.id in {r["id"] for r in records} for c in cases)
    return records, complete


# --------------------------------------------------------------------------- summaries


def summarise(records: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in records if r["status"] in ("passed", "failed")]
    passed = [r for r in scored if r["status"] == "passed"]
    by_category: dict[str, dict[str, int]] = {}
    for r in scored:
        cat = by_category.setdefault(r["category"], {"passed": 0, "run": 0})
        cat["run"] += 1
        cat["passed"] += r["status"] == "passed"
    failures = Counter(
        c["check"].split(":", 1)[0] for r in scored for c in r["checks"] if not c["passed"]
    )
    judged = [r["judge"] for r in scored if r.get("judge", {}).get("pass") is not None]
    tokens = Counter()
    for r in scored:
        tokens.update(r.get("usage", {}))
    models = Counter(m for r in scored for m in set(r.get("models") or []))
    return {
        "cases": len(records),
        "scored": len(scored),
        "passed": len(passed),
        "errors": sum(r["status"] == "error" for r in records),
        "score": round(len(passed) / len(scored), 3) if scored else None,
        "by_category": by_category,
        "failing_checks": dict(failures.most_common()),
        "grounded_rate": round(
            sum(not (r.get("grounding") or {}).get("unsupported") for r in scored) / len(scored), 3
        )
        if scored
        else None,
        "mean_tool_calls": round(statistics.fmean(len(r["trace"]) for r in scored), 2)
        if scored
        else None,
        "median_seconds": round(statistics.median(r["seconds"] for r in scored), 1)
        if scored
        else None,
        "tokens": dict(tokens),
        "models": dict(models.most_common()),
        "judge": {"passed": sum(j["pass"] for j in judged), "judged": len(judged)}
        if judged
        else None,
    }


def format_summary(run: dict[str, Any]) -> str:
    s = run["summary"]
    lines = [
        f"Dataset {run['dataset']} | model {run['config'].get('llm_model')} | "
        f"config {run['config'].get('fingerprint')}",
        f"Score: {s['passed']}/{s['scored']}"
        + (f" = {s['score']:.0%}" if s["score"] is not None else "")
        + (f"   ({s['errors']} errored, not scored)" if s["errors"] else ""),
    ]
    if s["by_category"]:
        lines.append("By category:")
        for cat, v in sorted(s["by_category"].items()):
            lines.append(f"  {cat:<11} {v['passed']:>3}/{v['run']:<3}")
    if s["failing_checks"]:
        lines.append(
            "Failing checks: " + ", ".join(f"{k} x{v}" for k, v in s["failing_checks"].items())
        )
    if s["scored"]:
        lines.append(
            f"Grounded: {s['grounded_rate']:.0%} | tool calls/answer: {s['mean_tool_calls']} | "
            f"median {s['median_seconds']} s | tokens {s['tokens']}"
        )
    if len(s.get("models") or {}) > 1:
        lines.append(
            "Mixed models (fallback used): "
            + ", ".join(f"{m} x{n}" for m, n in s["models"].items())
            + ". Scores are less comparable; rerun those cases when the main model is free."
        )
    if s.get("judge"):
        lines.append(f"Judge (informative): {s['judge']['passed']}/{s['judge']['judged']} passed")
    if not run.get("complete", True):
        lines.append("INCOMPLETE run: continue it with --resume <this file>.")
    return "\n".join(lines)


def build_run(
    dataset: str, config: dict[str, Any], records: list[dict[str, Any]], complete: bool
) -> dict[str, Any]:
    return {
        "dataset": dataset,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "config": config,
        "complete": complete,
        "summary": summarise(records),
        "cases": records,
    }


def save_run(run: dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")
    return path


def load_run(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def compare_runs(old: dict[str, Any], new: dict[str, Any]) -> str:
    before = {r["id"]: r for r in old["cases"]}
    after = {r["id"]: r for r in new["cases"]}
    so, sn = old["summary"], new["summary"]
    lines = [
        f"Score: {so['passed']}/{so['scored']} -> {sn['passed']}/{sn['scored']}"
        + (
            f"  ({(sn['score'] - so['score']) * 100:+.1f} points)"
            if so["score"] is not None and sn["score"] is not None
            else ""
        ),
        f"Config: {old['config'].get('fingerprint')} -> {new['config'].get('fingerprint')}",
    ]
    fixed, broken = [], []
    for case_id, rec in after.items():
        was = before.get(case_id, {}).get("status")
        if was == "failed" and rec["status"] == "passed":
            fixed.append(case_id)
        elif was == "passed" and rec["status"] == "failed":
            broken.append(f"{case_id}  ({'; '.join(rec['failed_checks'])})")
    lines.append("Fixed: " + (", ".join(fixed) if fixed else "none"))
    lines.append("Regressed: " + ("\n  " + "\n  ".join(broken) if broken else "none"))
    return "\n".join(lines)
