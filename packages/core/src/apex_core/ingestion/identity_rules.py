"""Cross-provider identity rules (data-model.md, §6). Pure functions, no database.

The rules never guess: an identity is linked only when exactly one candidate passes
the confirmation check. Ambiguity is *held* for review instead of resolved arbitrarily.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from apex_core.ingestion.slugs import slugify

MEETING_DATE_TOLERANCE_DAYS = 3


class Decision(StrEnum):
    LINK = "link"  # exactly one confirmed candidate: same real-world entity
    NEW = "new"  # no candidate at all: a genuinely new entity (e.g. an FP1-only rookie)
    HOLD = "hold"  # ambiguous or contradictory: don't link, don't create, report


@dataclass(frozen=True)
class Match:
    decision: Decision
    entity_id: int | None = None
    reason: str = ""


@dataclass(frozen=True)
class DriverCandidate:
    driver_id: int
    code: str | None
    given_name: str
    family_name: str


def same_name(a: str | None, b: str | None) -> bool:
    return bool(a and b) and slugify(a) == slugify(b)


def match_driver_by_number(
    candidates: list[DriverCandidate], *, code: str | None, family_name: str
) -> Match:
    """Drivers who raced car N in the same season, confirmed by code or family name."""
    if not candidates:
        return Match(Decision.NEW, reason="no driver used this number in the season")
    confirmed = {
        c.driver_id
        for c in candidates
        if (code and c.code == code) or same_name(c.family_name, family_name)
    }
    if len(confirmed) == 1:
        return Match(Decision.LINK, next(iter(confirmed)), "car number confirmed by code/name")
    if not confirmed:
        names = ", ".join(sorted({f"{c.given_name} {c.family_name}" for c in candidates}))
        return Match(
            Decision.HOLD, reason=f"car number belongs to {names}, but code/name don't match"
        )
    return Match(Decision.HOLD, reason=f"{len(confirmed)} drivers match; ambiguous")


def match_driver_by_name(
    candidates: list[DriverCandidate], *, given_name: str, family_name: str
) -> Match:
    """Fallback: same full name, among drivers this provider hasn't identified yet."""
    matches = {
        c.driver_id
        for c in candidates
        if same_name(c.family_name, family_name) and same_name(c.given_name, given_name)
    }
    if len(matches) == 1:
        return Match(Decision.LINK, next(iter(matches)), "same full name")
    if len(matches) > 1:
        return Match(Decision.HOLD, reason=f"{len(matches)} drivers share this name")
    return Match(Decision.NEW, reason="no driver with this name")


def dates_agree(
    a_start: date | None,
    a_end: date | None,
    b_start: date | None,
    b_end: date | None,
    tolerance_days: int = MEETING_DATE_TOLERANCE_DAYS,
) -> bool:
    """Two meetings describe the same weekend if their dates are within the tolerance.

    Unknown dates can't contradict anything, so they agree.
    """
    a = a_end or a_start
    b = b_end or b_start
    if a is None or b is None:
        return True
    return abs((a - b).days) <= tolerance_days


def match_constructor(pair_votes: list[int]) -> Match:
    """Teams found for each (driver, meeting) pair of one provider team.

    Asking per pair is what makes mid-season driver swaps safe: a driver who raced for
    Red Bull at one meeting and Racing Bulls at another only votes for the team he
    drove for *at the meetings where the provider lists him under this team*.
    """
    teams = set(pair_votes)
    if len(teams) == 1:
        return Match(Decision.LINK, next(iter(teams)), "same team for every driver-meeting pair")
    if len(teams) > 1:
        return Match(
            Decision.HOLD,
            reason=f"its driver-meeting pairs map to {len(teams)} different teams",
        )
    return Match(Decision.NEW, reason="no driver-meeting pair found")
