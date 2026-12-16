"""Isolation for ingestion tests: move batches to test-only providers and year 2099.

Keeps integration tests independent of any real data already in the database.
"""

from typing import Any

from apex_core.domain.f1.schemas import SourceRef
from apex_core.infrastructure.providers.base import AdapterBatch, CoverageObservation

TEST_PROVIDERS = {"jolpica": "apex_test", "openf1": "apex_test2"}


def _retarget(value: Any) -> Any:
    if isinstance(value, dict):
        out = {k: _retarget(v) for k, v in value.items()}
        if out.get("provider") in TEST_PROVIDERS:
            out["provider"] = TEST_PROVIDERS[out["provider"]]
        if isinstance(out.get("external_id"), str) and out["external_id"].startswith("2023"):
            out["external_id"] = "2099" + out["external_id"][4:]
        if out.get("scope") == "season:2023":
            out["scope"] = "season:2099"
        for key in ("season", "year"):
            if out.get(key) == 2023:
                out[key] = 2099
        return out
    if isinstance(value, list):
        return [_retarget(v) for v in value]
    return value


def isolate(batch: AdapterBatch) -> AdapterBatch:
    records = [type(r).model_validate(_retarget(r.model_dump())) for r in batch.records]
    coverage = [
        CoverageObservation(
            provider=TEST_PROVIDERS.get(o.provider, o.provider),
            session=SourceRef.model_validate(_retarget(o.session.model_dump())),
            dataset=o.dataset,
            record_count=o.record_count,
            issues=o.issues,
            applicable=o.applicable,
        )
        for o in batch.coverage
    ]
    return AdapterBatch(
        provider=TEST_PROVIDERS.get(batch.provider, batch.provider),
        responses=batch.responses,
        records=records,
        warnings=list(batch.warnings),
        coverage=coverage,
    )
