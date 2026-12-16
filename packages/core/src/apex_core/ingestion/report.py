from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import StrEnum


class Outcome(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"


@dataclass
class IngestionReport:
    """What one ingestion changed. Stored on the IngestionRun row as `stats`."""

    counts: dict[str, dict[str, int]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(int))
    )
    warnings: list[str] = field(default_factory=list)
    identity: Counter[str] = field(default_factory=Counter)
    source_records_new: int = 0
    source_records_seen: int = 0

    def count(self, entity: str, outcome: Outcome) -> None:
        self.counts[entity][outcome.value] += 1

    def total(self, outcome: Outcome) -> int:
        return sum(per.get(outcome.value, 0) for per in self.counts.values())

    def as_stats(self) -> dict:
        return {
            "source_records": {"new": self.source_records_new, "seen": self.source_records_seen},
            "entities": {name: dict(per) for name, per in sorted(self.counts.items())},
            "identity": dict(sorted(self.identity.items())),
            "totals": {o.value: self.total(o) for o in Outcome},
        }
