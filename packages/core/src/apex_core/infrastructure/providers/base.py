"""What every adapter returns: canonical records plus the raw responses they came from."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from apex_core.domain.f1.enums import Dataset
from apex_core.domain.f1.schemas import ProvenancedRecord, SourceRef
from apex_core.infrastructure.providers.http import RawResponse


@dataclass(frozen=True)
class CoverageObservation:
    """The adapter asked for `dataset` of `session` and got `record_count` usable records.

    Zero is meaningful: the data was requested and does not exist (data-model.md, D7).
    `issues` counts provider rows that were rejected or flagged as conflicting: when
    it's non-zero, the dataset is only *partially* reliable for this session.
    """

    provider: str
    session: SourceRef
    dataset: Dataset
    record_count: int
    issues: int = 0
    # False when the dataset doesn't exist for this kind of session (e.g. pit stops in
    # qualifying): zero records then means "not applicable", not "missing".
    applicable: bool = True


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
    coverage: list[CoverageObservation] = field(default_factory=list)

    def extend(self, other: AdapterBatch) -> None:
        self.responses.extend(other.responses)
        self.records.extend(other.records)
        self.warnings.extend(other.warnings)
        self.coverage.extend(other.coverage)

    def of_type[T: ProvenancedRecord](self, record_type: type[T]) -> list[T]:
        return [r for r in self.records if type(r) is record_type]

    def summary(self) -> dict[str, int]:
        counts = Counter(type(r).__name__ for r in self.records)
        return {"requests": len(self.responses), **dict(sorted(counts.items()))}
