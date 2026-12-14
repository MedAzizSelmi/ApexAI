"""Raw Jolpica response shapes ("validate" step of the ingestion pipeline).

These mirror the provider's JSON, including its naming, and ignore unknown fields so that
a provider adding a field doesn't break ingestion. Mapping to canonical records happens
separately in mapper.py.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and value.strip() in {"", "\\N"} else value


Opt = Annotated[Any, BeforeValidator(_blank_to_none)]
OptStr = Annotated[str | None, BeforeValidator(_blank_to_none)]
OptInt = Annotated[int | None, BeforeValidator(_blank_to_none)]
OptFloat = Annotated[float | None, BeforeValidator(_blank_to_none)]
OptDate = Annotated[date | None, BeforeValidator(_blank_to_none)]


class _Raw(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class JLocation(_Raw):
    lat: OptFloat = None
    long: OptFloat = None
    locality: OptStr = None
    country: OptStr = None


class JCircuit(_Raw):
    circuit_id: str = Field(alias="circuitId")
    name: str = Field(alias="circuitName")
    location: JLocation | None = Field(default=None, alias="Location")


class JDriver(_Raw):
    driver_id: str = Field(alias="driverId")
    # Caution: Jolpica stores the driver's *current* permanent number (e.g. Verstappen's
    # changed from 33 to 3 for 2026). Never use it to identify historical entries.
    permanent_number: OptInt = Field(default=None, alias="permanentNumber")
    code: OptStr = None
    given_name: str = Field(alias="givenName")
    family_name: str = Field(alias="familyName")
    date_of_birth: OptDate = Field(default=None, alias="dateOfBirth")
    nationality: OptStr = None


class JConstructor(_Raw):
    constructor_id: str = Field(alias="constructorId")
    name: str
    nationality: OptStr = None


class JTime(_Raw):
    millis: OptInt = None
    time: OptStr = None


class JSessionTime(_Raw):
    date: date
    time: OptStr = None


class JResult(_Raw):
    """A race or sprint result row."""

    number: OptInt = None
    position: OptInt = None
    position_text: str = Field(alias="positionText")
    points: Annotated[Decimal | None, BeforeValidator(_blank_to_none)] = None
    driver: JDriver = Field(alias="Driver")
    constructor: JConstructor | None = Field(default=None, alias="Constructor")
    grid: OptInt = None
    laps: OptInt = None
    status: OptStr = None
    time: JTime | None = Field(default=None, alias="Time")


class JQualifyingResult(_Raw):
    number: OptInt = None
    position: OptInt = None
    driver: JDriver = Field(alias="Driver")
    constructor: JConstructor | None = Field(default=None, alias="Constructor")
    q1: OptStr = Field(default=None, alias="Q1")
    q2: OptStr = Field(default=None, alias="Q2")
    q3: OptStr = Field(default=None, alias="Q3")


class JRace(_Raw):
    season: int
    round: int
    name: str = Field(alias="raceName")
    circuit: JCircuit = Field(alias="Circuit")
    date: date
    time: OptStr = None
    first_practice: JSessionTime | None = Field(default=None, alias="FirstPractice")
    second_practice: JSessionTime | None = Field(default=None, alias="SecondPractice")
    third_practice: JSessionTime | None = Field(default=None, alias="ThirdPractice")
    qualifying: JSessionTime | None = Field(default=None, alias="Qualifying")
    sprint_shootout: JSessionTime | None = Field(default=None, alias="SprintShootout")
    sprint_qualifying: JSessionTime | None = Field(default=None, alias="SprintQualifying")
    sprint: JSessionTime | None = Field(default=None, alias="Sprint")
    results: list[JResult] = Field(default_factory=list, alias="Results")
    qualifying_results: list[JQualifyingResult] = Field(
        default_factory=list, alias="QualifyingResults"
    )
    sprint_results: list[JResult] = Field(default_factory=list, alias="SprintResults")


class JRaceTable(_Raw):
    races: list[JRace] = Field(default_factory=list, alias="Races")


class JMRData(_Raw):
    """The envelope around every Ergast-compatible response. Pagination is by *row*."""

    limit: int
    offset: int
    total: int
    race_table: JRaceTable | None = Field(default=None, alias="RaceTable")

    @property
    def races(self) -> list[JRace]:
        return self.race_table.races if self.race_table else []
