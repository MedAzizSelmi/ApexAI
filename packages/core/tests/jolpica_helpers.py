"""Shared helpers for the Jolpica tests."""

from datetime import UTC, datetime

from apex_core.infrastructure.providers.http import RawResponse
from apex_core.infrastructure.providers.jolpica.schemas import JMRData

AFTER_2023 = datetime(2026, 12, 14, tzinfo=UTC)


def pages_from(payload: dict, endpoint: str = "test/") -> list[tuple[RawResponse, JMRData]]:
    """Wrap a recorded payload as if the client had just fetched it."""
    raw = RawResponse(
        provider="jolpica",
        endpoint=endpoint,
        params={},
        url="https://api.jolpi.ca/ergast/f1/" + endpoint,
        payload=payload,
        fetched_at=AFTER_2023,
    )
    return [(raw, JMRData.model_validate(payload["MRData"]))]
