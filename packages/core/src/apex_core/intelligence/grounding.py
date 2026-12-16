"""Verification: every figure in an answer must come from the tool evidence.

Checks decimal figures (lap times, gaps, trends: '80.965', '1:20.965', '+5.155s').
A figure is supported if it equals an evidence value, or the difference between two
values of the same field written with at least 2 decimals (e.g. "Norris was 0.436 s
slower" from two drivers' mean lap times), at the precision it is written with.
Whole numbers and percentages (positions, laps, years, "93%") aren't checked yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

# Not followed by a digit or ".digit": a sentence-ending period ("averaged 89.862.") used
# to stop the match, so figures at the end of a sentence went unchecked.
_FIGURE = re.compile(
    r"(?<![\w.:])(?:(?P<min>\d{1,2}):(?P<sec>\d{2}\.\d{1,3})|(?P<dec>\d+\.\d{1,3}))(?!\d|\.\d)"
)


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


Evidence = list[tuple[str, float]]  # (field name, value)

# A difference written with 1 decimal ("0.7 s") is too coarse to verify: 15 race gaps
# alone give 105 differences between 0 and 37 s, so a random 1-decimal figure matches one
# about a third of the time. Differences must be written as computed (tools use 3).
MIN_DIFFERENCE_DECIMALS = 2


def evidence_values(obj: Any) -> Evidence:
    """Every float in a tool result, with the name of the field it came from.

    Only floats count: decimal figures in an answer are times, gaps and trends, which tools
    report as floats. Integers (positions, laps, ids, years) would otherwise "support"
    almost any figure, e.g. "21.0" matched by lap 21.
    """
    values: Evidence = []

    def walk(item: Any, key: str) -> None:
        if isinstance(item, bool):
            return
        if isinstance(item, float):
            values.append((key, item))
        elif isinstance(item, dict):
            for k, v in item.items():
                walk(v, str(k))
        elif isinstance(item, list | tuple):
            for v in item:
                walk(v, key)

    walk(obj, "")
    return sorted(set(values))


def verify(answer: str, evidence: Evidence) -> GroundingReport:
    """A figure must equal an evidence value, or the difference of two values of the
    SAME field ("0.436 s faster" = two drivers' mean_s), written with at least 2 decimals.
    Differences across fields, with integers or at 1 decimal made almost any short figure
    look supported."""
    report = GroundingReport()
    by_field: dict[str, list[float]] = {}
    for key, value in evidence:
        by_field.setdefault(key, []).append(value)
    # Figures are read without their sign ("trend -0.055" -> 0.055), so compare magnitudes:
    # otherwise every negative value (improving trends, negative gaps) looks unsupported.
    values = [abs(v) for _, v in evidence]
    differences = {abs(a - b) for group in by_field.values() for a, b in combinations(group, 2)}
    for figure in figures_in(answer):
        report.checked += 1
        tolerance = 0.5 * 10 ** (-figure.decimals) + 1e-9
        supported = any(abs(figure.value - v) <= tolerance for v in values) or (
            figure.decimals >= MIN_DIFFERENCE_DECIMALS
            and any(abs(figure.value - d) <= tolerance for d in differences)
        )
        if not supported:
            report.unsupported.append(figure.text)
    return report
