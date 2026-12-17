"""Evaluation cases: a question plus the checks its answer must pass.

Cases live in TOML files under `datasets/` so they're easy to read, review and extend
without touching code. Every field is validated on load: a typo in a check name fails
loudly instead of silently checking nothing.
"""

from __future__ import annotations

import re
import tomllib
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DATASETS = Path(__file__).parent / "datasets"
DEFAULT_DATASET = DATASETS / "agent_v1.toml"


class Category(StrEnum):
    RESULTS = "results"  # who won, podiums, margins
    QUALIFYING = "qualifying"  # poles, Q times
    HISTORY = "history"  # pre-2006 data, old names, sparse coverage
    PACE = "pace"  # lap and tyre analysis (2023+)
    COVERAGE = "coverage"  # what data exists and why not
    ROBUSTNESS = "robustness"  # aliases, typos, missing year, injection
    STANDINGS = "standings"  # championship tables, historical scoring rules
    RACE_DATA = "race_data"  # weather and pit stops (2023+)
    STRATEGY = "strategy"  # "why" questions: evidence, never claimed team reasoning
    LIMITS = "limits"  # must admit it can't answer
    GAP = "gap"  # needs a capability the agent doesn't have yet


class Figure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    value: float
    tolerance: float = 0.001


class Expect(BaseModel):
    """All checks are optional; a case uses only the ones that matter for it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # behaviour
    tools: list[str] = Field(default_factory=list, description="must all be called, successfully")
    no_tools: bool = False
    max_tool_calls: int | None = None
    session_label: str | None = Field(
        default=None, description="find_session must resolve a session whose label contains this"
    )
    # content
    includes: list[str] = Field(default_factory=list, description="all must appear")
    includes_any: list[list[str]] = Field(
        default_factory=list, description="from each group, at least one must appear"
    )
    excludes: list[str] = Field(default_factory=list)
    matches: list[str] = Field(default_factory=list, description="regexes that must match")
    not_matches: list[str] = Field(default_factory=list)
    figures: list[Figure] = Field(default_factory=list, description="numbers the answer states")
    admits_limit: bool = False
    max_words: int | None = None
    # analysis quality
    grounded: bool = True  # no figure the verifier couldn't trace (on by default)
    qualifies_unrepresentative: bool = False
    # optional LLM judge (only runs with --judge)
    rubric: str | None = None

    @field_validator("matches", "not_matches")
    @classmethod
    def _regexes_compile(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            re.compile(pattern)
        return patterns


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    category: Category
    question: str = Field(min_length=3)
    tags: list[str] = Field(default_factory=list)
    note: str | None = None  # why this case exists / where the truth comes from
    expect: Expect = Field(default_factory=Expect)

    @model_validator(mode="after")
    def _consistent(self) -> EvalCase:
        if self.expect.no_tools and (self.expect.tools or self.expect.session_label):
            raise ValueError(f"{self.id}: no_tools contradicts tools/session_label")
        return self


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = ""
    case: list[EvalCase]

    @model_validator(mode="after")
    def _unique_ids(self) -> Dataset:
        seen: set[str] = set()
        for c in self.case:
            if c.id in seen:
                raise ValueError(f"duplicate case id {c.id!r}")
            seen.add(c.id)
        return self


def load_dataset(path: Path = DEFAULT_DATASET) -> Dataset:
    with path.open("rb") as handle:
        return Dataset.model_validate(tomllib.load(handle))


def select_cases(
    cases: list[EvalCase],
    *,
    ids: list[str] | None = None,
    tags: list[str] | None = None,
    categories: list[str] | None = None,
) -> list[EvalCase]:
    if ids:
        unknown = set(ids) - {c.id for c in cases}
        if unknown:
            raise ValueError(f"unknown case id(s): {', '.join(sorted(unknown))}")
    return [
        c
        for c in cases
        if (not ids or c.id in ids)
        and (not tags or set(tags) & set(c.tags))
        and (not categories or c.category in categories)
    ]
