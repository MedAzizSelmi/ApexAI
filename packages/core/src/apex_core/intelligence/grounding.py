"""Verification: every figure in an answer must come from the tool evidence.

Checks decimal figures (lap times, gaps, trends: '80.965', '1:20.965', '+5.155s').
A figure is supported if it equals an evidence value, or the difference between two
evidence values (e.g. "Norris was 0.4 s slower" from two mean lap times), at the
precision it is written with. Whole numbers (positions, laps, years) aren't checked yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

_FIGURE = re.compile(
    r"(?<![\w.:])(?:(?P<min>\d{1,2}):(?P<sec>\d{2}\.\d{1,3})|(?P<dec>\d+\.\d{1,3}))(?![\d.])"
)
MAX_EVIDENCE_VALUES = 400  # pairwise differences stay cheap


@dataclass(frozen=True)
class Figure:
    text: str
    value: float
    decimals: int


@dataclass
class GroundingReport:
    checked: int = 0
    unsupported: list[str] = field(default_factory=list)

    @property
    def grounded(self) -> bool:
        return not self.unsupported

    def as_dict(self) -> dict[str, Any]:
        return {"checked": self.checked, "unsupported": self.unsupported, "grounded": self.grounded}


def figures_in(text: str) -> list[Figure]:
    figures = []
    for match in _FIGURE.finditer(text or ""):
        if match.group("min"):
            sec = match.group("sec")
            value = int(match.group("min")) * 60 + float(sec)
            decimals = len(sec.split(".")[1])
        else:
            raw = match.group("dec")
            value, decimals = float(raw), len(raw.split(".")[1])
        figures.append(Figure(match.group(0), value, decimals))
    return figures


def evidence_values(obj: Any) -> list[float]:
    values: list[float] = []

    def walk(item: Any) -> None:
        if isinstance(item, bool):
            return
        if isinstance(item, int | float):
            values.append(float(item))
        elif isinstance(item, dict):
            for v in item.values():
                walk(v)
        elif isinstance(item, list | tuple):
            for v in item:
                walk(v)

    walk(obj)
    return sorted(set(values))[:MAX_EVIDENCE_VALUES]


def verify(answer: str, evidence: list[float]) -> GroundingReport:
    report = GroundingReport()
    differences = {abs(a - b) for a, b in combinations(evidence, 2)}
    for figure in figures_in(answer):
        report.checked += 1
        tolerance = 0.5 * 10 ** (-figure.decimals) + 1e-9
        supported = any(abs(figure.value - v) <= tolerance for v in evidence) or any(
            abs(figure.value - d) <= tolerance for d in differences
        )
        if not supported:
            report.unsupported.append(figure.text)
    return report
