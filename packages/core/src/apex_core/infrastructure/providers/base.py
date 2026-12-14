"""What every adapter returns: canonical records plus the raw responses they came from."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from apex_core.domain.f1.schemas import ProvenancedRecord
from apex_core.infrastructure.providers.http import RawResponse


@dataclass
class AdapterBatch:
    """Output of one adapter run, ready for the ingestion pipeline (APEX-015).

    `responses` become SourceRecords; `records` are validated canonical data;
    `warnings` document anything the adapter had to interpret (never silently).
    """

    provider: str
    responses: list[RawResponse] = field(default_factory=list)
    records: list[ProvenancedRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def extend(self, other: AdapterBatch) -> None:
        self.responses.extend(other.responses)
        self.records.extend(other.records)
        self.warnings.extend(other.warnings)

    def of_type[T: ProvenancedRecord](self, record_type: type[T]) -> list[T]:
        return [r for r in self.records if type(r) is record_type]

    def summary(self) -> dict[str, int]:
        counts = Counter(type(r).__name__ for r in self.records)
        return {"requests": len(self.responses), **dict(sorted(counts.items()))}
