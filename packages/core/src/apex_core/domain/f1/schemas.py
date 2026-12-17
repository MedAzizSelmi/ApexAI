"""Canonical F1 records.

Provider adapters output these models; nothing downstream reads provider formats.
Records reference other entities by `SourceRef` (the provider's own identifier),
because adapters don't know Apex's internal IDs. The ingestion pipeline resolves
`SourceRef`s to internal IDs through the `external_ids` table (data-model.md, §6).
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, model_validator

from apex_core.domain.f1.enums import (
    Classification,
    Compound,
    LicenseClass,
    MeetingFormat,
    MessageScope,
    QualityStatus,
    SessionStatus,
    SessionType,
)
from apex_core.domain.f1.types import (
    CarNumber,
    CountryCode,
    DriverCode,
    HexColour,
    LapNumber,
    Milliseconds,
    Points,
    PositiveMilliseconds,
    ProviderSlug,
    UtcDatetime,
)


class CanonicalModel(BaseModel):
    """Immutable, strict base: unknown fields are an error, not silently dropped."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class SourceRef(CanonicalModel):
    """A provider's identifier for an entity, e.g. ("openf1", "1", scope="season:2026")."""

    provider: ProviderSlug
    external_id: str = Field(min_length=1, max_length=200)
    scope: str = Field(default="", max_length=100)


class Provenance(CanonicalModel):
    """Where a record came from and how far it can be trusted (data-model.md, §5)."""

    provider: ProviderSlug
    license_class: LicenseClass
    quality_status: QualityStatus = QualityStatus.CONFIRMED
    retrieved_at: UtcDatetime
    source_fingerprint: str | None = Field(default=None, max_length=64)


class ProvenancedRecord(CanonicalModel):
    provenance: Provenance


# --------------------------------------------------------------------------- reference


class SeasonRecord(ProvenancedRecord):
    source: SourceRef
    year: int = Field(ge=1950, le=2100)


class CircuitRecord(ProvenancedRecord):
    source: SourceRef
    name: str = Field(min_length=1, max_length=200)
    locality: str | None = Field(default=None, max_length=200)
    country: str | None = Field(default=None, max_length=100)
    country_code: CountryCode | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = Field(default=None, max_length=64)


class DriverRecord(ProvenancedRecord):
    source: SourceRef
    given_name: str = Field(min_length=1, max_length=100)
    family_name: str = Field(min_length=1, max_length=100)
    code: DriverCode | None = None
    date_of_birth: date | None = None
    nationality: str | None = Field(default=None, max_length=100)
    country_code: CountryCode | None = None
    permanent_number: CarNumber | None = None

    @property
    def full_name(self) -> str:
        return f"{self.given_name} {self.family_name}"


class ConstructorRecord(ProvenancedRecord):
    source: SourceRef
    name: str = Field(min_length=1, max_length=200)
    nationality: str | None = Field(default=None, max_length=100)


# --------------------------------------------------------------------------- event structure


class MeetingRecord(ProvenancedRecord):
    source: SourceRef
    season: int = Field(ge=1950, le=2100)
    round: int | None = Field(default=None, ge=1)
    name: str = Field(min_length=1, max_length=200)
    official_name: str | None = Field(default=None, max_length=300)
    circuit: SourceRef
    format: MeetingFormat = MeetingFormat.CONVENTIONAL
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _check(self) -> "MeetingRecord":
        if self.format is not MeetingFormat.TESTING and self.round is None:
            raise ValueError("championship meetings must have a round number")
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date is before start_date")
        return self


class SessionRecord(ProvenancedRecord):
    source: SourceRef
    meeting: SourceRef
    type: SessionType
    name: str = Field(min_length=1, max_length=100)
    status: SessionStatus = SessionStatus.SCHEDULED
    scheduled_start_at: UtcDatetime | None = None
    start_at: UtcDatetime | None = None
    end_at: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> "SessionRecord":
        if self.start_at and self.end_at and self.end_at < self.start_at:
            raise ValueError("end_at is before start_at")
        return self


class SessionEntryRecord(ProvenancedRecord):
    """Who drove which car, for which team, in one session (data-model.md, D3)."""

    session: SourceRef
    driver: SourceRef
    constructor: SourceRef
    car_number: CarNumber | None = None
    team_display_name: str | None = Field(default=None, max_length=200)
    team_colour: HexColour | None = None


# --------------------------------------------------------------------------- results


class SessionResultRecord(ProvenancedRecord):
    session: SourceRef
    driver: SourceRef
    position: int | None = Field(default=None, ge=1)
    position_text: str | None = Field(default=None, max_length=8)
    classification: Classification
    status_detail: str | None = Field(default=None, max_length=100)
    grid_position: int | None = Field(default=None, ge=0)  # 0 = pit lane start
    laps_completed: int | None = Field(default=None, ge=0)
    total_time_ms: PositiveMilliseconds | None = None
    gap_to_leader_ms: Milliseconds | None = None
    points: Points | None = None
    q1_ms: PositiveMilliseconds | None = None
    q2_ms: PositiveMilliseconds | None = None
    q3_ms: PositiveMilliseconds | None = None

    @model_validator(mode="after")
    def _check(self) -> "SessionResultRecord":
        classified = {Classification.FINISHED, Classification.LAPPED}
        if self.classification in classified and self.position is None:
            raise ValueError(f"a '{self.classification}' result needs a position")
        return self


# --------------------------------------------------------------------------- standings


class DriverStandingRecord(ProvenancedRecord):
    """Championship standing after a meeting (official totals, dropped scores included)."""

    after_meeting: SourceRef
    driver: SourceRef
    position: int | None = Field(default=None, ge=1)  # None: excluded (e.g. 1997 Schumacher)
    points: Points
    wins: int = Field(default=0, ge=0)


class ConstructorStandingRecord(ProvenancedRecord):
    after_meeting: SourceRef
    constructor: SourceRef
    position: int | None = Field(default=None, ge=1)
    points: Points
    wins: int = Field(default=0, ge=0)


# --------------------------------------------------------------------------- timing


class LapRecord(ProvenancedRecord):
    session: SourceRef
    driver: SourceRef
    lap_number: LapNumber
    lap_time_ms: PositiveMilliseconds | None = None  # None = not timed (e.g. lap 1 in some feeds)
    sector_1_ms: PositiveMilliseconds | None = None
    sector_2_ms: PositiveMilliseconds | None = None
    sector_3_ms: PositiveMilliseconds | None = None
    started_at: UtcDatetime | None = None
    is_pit_in_lap: bool = False
    is_pit_out_lap: bool = False
    is_deleted: bool = False
    speed_i1_kph: int | None = Field(default=None, ge=0, le=450)
    speed_i2_kph: int | None = Field(default=None, ge=0, le=450)
    speed_trap_kph: int | None = Field(default=None, ge=0, le=450)

    def sectors_consistent(self, tolerance_ms: int = 10) -> bool | None:
        """True if the three sectors add up to the lap time; None if anything is missing.

        Inconsistency is *flagged* by the data-quality stage (APEX-019), not rejected here:
        real timing feeds contain rounding and occasional sector glitches.
        """
        parts = (self.sector_1_ms, self.sector_2_ms, self.sector_3_ms)
        if self.lap_time_ms is None or any(p is None for p in parts):
            return None
        return abs(sum(parts) - self.lap_time_ms) <= tolerance_ms  # type: ignore[arg-type]


class StintRecord(ProvenancedRecord):
    session: SourceRef
    driver: SourceRef
    stint_number: int = Field(ge=1)
    compound: Compound = Compound.UNKNOWN
    lap_start: LapNumber
    lap_end: LapNumber | None = None  # None while a stint is still running
    tyre_age_at_start: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check(self) -> "StintRecord":
        if self.lap_end is not None and self.lap_end < self.lap_start:
            raise ValueError("lap_end is before lap_start")
        return self

    @property
    def length_laps(self) -> int | None:
        return None if self.lap_end is None else self.lap_end - self.lap_start + 1


class PitStopRecord(ProvenancedRecord):
    session: SourceRef
    driver: SourceRef
    stop_number: int = Field(ge=1)
    lap: LapNumber
    started_at: UtcDatetime | None = None
    pit_lane_duration_ms: PositiveMilliseconds | None = None
    stationary_duration_ms: PositiveMilliseconds | None = None

    @model_validator(mode="after")
    def _check(self) -> "PitStopRecord":
        lane, stationary = self.pit_lane_duration_ms, self.stationary_duration_ms
        if lane is not None and stationary is not None and stationary > lane:
            raise ValueError("stationary time cannot exceed pit-lane time")
        return self


class RaceControlRecord(ProvenancedRecord):
    session: SourceRef
    occurred_at: UtcDatetime
    message: str = Field(min_length=1, max_length=1000)
    category: str | None = Field(default=None, max_length=50)
    flag: str | None = Field(default=None, max_length=50)
    scope: MessageScope | None = None
    sector: int | None = Field(default=None, ge=1)
    lap: LapNumber | None = None
    driver: SourceRef | None = None


class WeatherRecord(ProvenancedRecord):
    session: SourceRef
    sampled_at: UtcDatetime
    air_temp_c: float | None = Field(default=None, ge=-30, le=70)
    track_temp_c: float | None = Field(default=None, ge=-30, le=90)
    humidity_pct: float | None = Field(default=None, ge=0, le=100)
    pressure_mbar: float | None = Field(default=None, ge=800, le=1100)
    rainfall: bool | None = None
    wind_speed_ms: float | None = Field(default=None, ge=0, le=80)
    wind_direction_deg: int | None = Field(default=None, ge=0, le=360)
