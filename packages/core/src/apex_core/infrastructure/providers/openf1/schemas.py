"""Raw OpenF1 response shapes. Times are seconds (floats); dates are ISO 8601 UTC.

Unknown fields are ignored; documented-but-deprecated fields (e.g. `pit_duration`) are
read only as fallbacks.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class _Raw(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class OMeeting(_Raw):
    meeting_key: int
    year: int
    meeting_name: str
    meeting_official_name: str | None = None
    circuit_key: int
    circuit_short_name: str | None = None
    location: str | None = None
    country_name: str | None = None
    country_code: str | None = None
    date_start: datetime
    date_end: datetime | None = None
    is_cancelled: bool = False

    @property
    def is_testing(self) -> bool:
        return "testing" in self.meeting_name.lower()


class OSession(_Raw):
    session_key: int
    meeting_key: int
    year: int
    session_name: str
    session_type: str | None = None
    date_start: datetime
    date_end: datetime | None = None
    is_cancelled: bool = False


class ODriver(_Raw):
    session_key: int
    driver_number: int
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    broadcast_name: str | None = None
    name_acronym: str | None = None
    team_name: str | None = None
    team_colour: str | None = None


class OLap(_Raw):
    session_key: int
    driver_number: int
    lap_number: int
    lap_duration: float | None = None
    duration_sector_1: float | None = None
    duration_sector_2: float | None = None
    duration_sector_3: float | None = None
    date_start: datetime | None = None
    is_pit_out_lap: bool | None = None
    i1_speed: int | None = None
    i2_speed: int | None = None
    st_speed: int | None = None


class OStint(_Raw):
    session_key: int
    driver_number: int
    stint_number: int
    compound: str | None = None
    lap_start: int | None = None
    lap_end: int | None = None
    tyre_age_at_start: int | None = None


class OPit(_Raw):
    session_key: int
    driver_number: int
    lap_number: int
    date: datetime | None = None
    lane_duration: float | None = None
    pit_duration: float | None = None  # deprecated alias of lane_duration
    stop_duration: float | None = None  # from the 2024 US GP onwards


class ORaceControl(_Raw):
    session_key: int
    date: datetime
    message: str
    category: str | None = None
    flag: str | None = None
    scope: str | None = None
    sector: int | None = None
    lap_number: int | None = None
    driver_number: int | None = None


class OWeather(_Raw):
    session_key: int
    date: datetime
    air_temperature: float | None = None
    track_temperature: float | None = None
    humidity: float | None = None
    pressure: float | None = None
    rainfall: float | None = None
    wind_speed: float | None = None
    wind_direction: int | None = None
