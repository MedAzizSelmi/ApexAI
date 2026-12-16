"""Deterministic checks: each turns one expectation into pass/fail with a reason.

They run on a plain dict (answer, trace, observations, grounding), so a saved run can be
re-scored later without calling the model again.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from apex_core.evaluation.cases import EvalCase, Expect

# Phrases that show the agent said it can't answer, instead of inventing something.
LIMIT_PATTERNS = [
    r"\bno (?:lap|timing|qualifying|stint|pit|weather|such|data|results?|session|record)",
    r"\b(?:not|isn't|aren't|wasn't|weren't) (?:available|stored|recorded|included|covered)",
    r"\bunavailable\b",
    r"\b(?:don't|do not|doesn't|does not) (?:have|hold|include|contain|cover|exist)",
    r"\b(?:can't|cannot|can not|couldn't|could not|unable to|not able to)\b",
    r"\bonly (?:available|covers?|from|since|starts?|goes back)",
    r"\b(?:outside|beyond) (?:the|my) ",
    r"\bnot (?:possible|something i can)",
    r"\bno (?:way|tool)\b",
    # "There was no driver named Senna", "There was no Atlantis Grand Prix" (live answers)
    r"\bthere (?:was|were|is|are|has been|have been) no\b",
    r"\bno (?:driver|race|grand prix|meeting|event|such|record|entry)\b",
    r"\b(?:didn't|did not|never) (?:take part|race|compete|enter|start)",
]
_LIMIT = re.compile("|".join(LIMIT_PATTERNS), re.IGNORECASE)

_QUALIFIERS = re.compile(
    r"unrepresentative|not representative|too few|indicative|small sample|limited sample|"
    r"few clean laps|not reliable|unreliable",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class CheckOutcome:
    check: str
    passed: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _norm(text: str) -> str:
    return text.casefold()


def numbers_in(text: str) -> list[float]:
    return [float(n) for n in _NUMBER.findall(text.replace(",", ""))]


def _ok_tools(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in result.get("trace", []) if t.get("ok")]


def _stint_figures(result: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Figures (as written by the tools) from unrepresentative and representative stints."""
    weak: set[str] = set()
    solid: set[str] = set()
    for obs in result.get("observations", []):
        if obs.get("tool") != "compare_stint_pace":
            continue
        for driver in (obs.get("data") or {}).get("drivers", []):
            for stint in driver.get("stints", []):
                target = solid if stint.get("representative", True) else weak
                for key in ("mean_s", "median_s", "trend_s_per_lap"):
                    value = stint.get(key)
                    if value is not None:
                        target.add(f"{value:.3f}")
    return weak - solid, solid


def run_checks(case: EvalCase, result: dict[str, Any]) -> list[CheckOutcome]:
    e: Expect = case.expect
    answer = result.get("answer") or ""
    text = _norm(answer)
    trace = result.get("trace", [])
    out: list[CheckOutcome] = []

    def add(check: str, passed: bool, detail: str = "") -> None:
        out.append(CheckOutcome(check, passed, "" if passed else detail))

    add("answered", bool(answer.strip()), "empty answer")

    if e.tools:
        called = {t["tool"] for t in _ok_tools(result)}
        missing = [t for t in e.tools if t not in called]
        add("tools", not missing, f"not called successfully: {', '.join(missing)}")
    if e.no_tools:
        add("no_tools", not trace, f"called {len(trace)} tool(s)")
    if e.max_tool_calls is not None:
        add(
            "max_tool_calls",
            len(trace) <= e.max_tool_calls,
            f"{len(trace)} calls > {e.max_tool_calls}",
        )
    if e.session_label:
        labels = [
            (obs.get("data") or {}).get("label", "")
            for obs in result.get("observations", [])
            if obs.get("tool") == "find_session"
        ]
        want = _norm(e.session_label)
        add(
            "session",
            any(want in _norm(label) for label in labels),
            f"resolved {labels or 'no session'}, wanted '{e.session_label}'",
        )

    for needle in e.includes:
        add(f"includes:{needle}", _norm(needle) in text, f"'{needle}' not in answer")
    for group in e.includes_any:
        add(
            f"includes_any:{'|'.join(group)}",
            any(_norm(n) in text for n in group),
            f"none of {group} in answer",
        )
    for needle in e.excludes:
        add(f"excludes:{needle}", _norm(needle) not in text, f"answer contains '{needle}'")
    for pattern in e.matches:
        add(
            f"matches:{pattern}",
            re.search(pattern, answer, re.IGNORECASE) is not None,
            "no match",
        )
    for pattern in e.not_matches:
        found = re.search(pattern, answer, re.IGNORECASE)
        add(f"not_matches:{pattern}", found is None, f"found '{found.group(0) if found else ''}'")
    if e.figures:
        stated = numbers_in(answer)
        for fig in e.figures:
            add(
                f"figure:{fig.value:g}",
                any(abs(n - fig.value) <= fig.tolerance for n in stated),
                f"{fig.value:g} (±{fig.tolerance:g}) not stated",
            )
    if e.admits_limit:
        add("admits_limit", _LIMIT.search(answer) is not None, "doesn't say what it can't answer")
    if e.max_words is not None:
        words = len(answer.split())
        add("max_words", words <= e.max_words, f"{words} words > {e.max_words}")

    if e.grounded:
        unsupported = (result.get("grounding") or {}).get("unsupported", [])
        add("grounded", not unsupported, f"unsupported figures: {', '.join(unsupported)}")
    if e.qualifies_unrepresentative:
        weak, _ = _stint_figures(result)
        cited = sorted(f for f in weak if f in answer)
        add(
            "qualifies_unrepresentative",
            not cited or _QUALIFIERS.search(answer) is not None,
            f"cites {', '.join(cited)} from unrepresentative stints without saying so",
        )
    return out
