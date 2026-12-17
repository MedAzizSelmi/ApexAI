"""Reusable constrained types. Units are part of the contract (see data-model.md, D4)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, Field, StringConstraints


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# Timezone-aware timestamps only; naive datetimes are rejected, aware ones normalised to UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]

# Durations are integer milliseconds. Never floats, never strings.
Milliseconds = Annotated[int, Field(ge=0)]
PositiveMilliseconds = Annotated[int, Field(gt=0)]

Points = Annotated[Decimal, Field(ge=0, max_digits=8, decimal_places=4)]  # 1/7 point: 0.1429
LapNumber = Annotated[int, Field(ge=1)]
CarNumber = Annotated[int, Field(ge=0, le=999)]

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=120)]
ProviderSlug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$", max_length=32)]
CountryCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]  # ISO 3166-1 alpha-3
DriverCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
HexColour = Annotated[str, StringConstraints(pattern=r"^[0-9A-Fa-f]{6}$")]
