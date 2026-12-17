"""Raw Jolpica response shapes ("validate" step of the ingestion pipeline).

These mirror the provider's JSON, including its naming, and ignore unknown fields so that
a provider adding a field doesn't break ingestion. Mapping to canonical records happens
separately in mapper.py.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

# Ways Jolpica/Ergast data says "no value": empty, the MySQL null marker, and (seen in
# live 1961-63 results, for cars without a recorded number) the literal text "None".
_NULL_MARKERS = {"", "\\n", "none", "null"}


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and value.strip().lower() in _NULL_MARKERS else value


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


Points = Annotated[Decimal, BeforeValidator(_blank_to_none)]


class JDriverStanding(_Raw):
    # position is absent when a driver was excluded (Schumacher 1997: positionText "D")
    position: OptInt = None
    position_text: OptStr = Field(default=None, alias="positionText")
    points: Points
    wins: OptInt = None
    driver: JDriver = Field(alias="Driver")
    constructors: list[JConstructor] = Field(default_factory=list, alias="Constructors")


class JConstructorStanding(_Raw):
    position: OptInt = None
    position_text: OptStr = Field(default=None, alias="positionText")
    points: Points
    wins: OptInt = None
    constructor: JConstructor = Field(alias="Constructor")


class JStandingsList(_Raw):
    season: int
    round: int
    driver_standings: list[JDriverStanding] = Field(default_factory=list, alias="DriverStandings")
    constructor_standings: list[JConstructorStanding] = Field(
        default_factory=list, alias="ConstructorStandings"
    )


class JStandingsTable(_Raw):
    lists: list[JStandingsList] = Field(default_factory=list, alias="StandingsLists")


_STANDING_MODELS: dict[str, type[BaseModel]] = {
    "DriverStandings": JDriverStanding,
    "ConstructorStandings": JConstructorStanding,
}


_ROW_MODELS: dict[str, type[BaseModel]] = {
    "Results": JResult,
    "QualifyingResults": JQualifyingResult,
    "SprintResults": JResult,
}


def _first_error(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first["loc"])
    return f"{where}: {first['msg']} (got {first.get('input')!r})"


class JMRData(_Raw):
    """The envelope around every Ergast-compatible response. Pagination is by *row*.

    Races and result rows are validated one by one: a malformed row is dropped with a
    warning instead of failing the whole page (and with it, the whole season).
    """

    limit: int
    offset: int
    total: int
    race_table: JRaceTable | None = Field(default=None, alias="RaceTable")
    standings_table: JStandingsTable | None = Field(default=None, alias="StandingsTable")
    warnings: list[str] = Field(default_factory=list, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _validate_standings_rows(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("StandingsTable"), dict):
            return data
        warnings = list(data.get("warnings") or [])
        lists = []
        for raw in data["StandingsTable"].get("StandingsLists") or []:
            if not isinstance(raw, dict):
                continue
            where = f"{raw.get('season')} round {raw.get('round')} standings"
            shell = {k: v for k, v in raw.items() if k not in _STANDING_MODELS}
            for key, model in _STANDING_MODELS.items():
                kept = []
                for index, row in enumerate(raw.get(key) or []):
                    try:
                        kept.append(model.model_validate(row))
                    except ValidationError as exc:
                        who = None
                        if isinstance(row, dict):
                            who = (row.get("Driver") or {}).get("driverId") or (
                                row.get("Constructor") or {}
                            ).get("constructorId")
                        warnings.append(
                            f"{where} {key} row {index} ({who or 'unknown'}) "
                            f"rejected ({_first_error(exc)})"
                        )
                shell[key] = kept
            try:
                lists.append(JStandingsList.model_validate(shell))
            except ValidationError as exc:
                warnings.append(f"{where}: rejected ({_first_error(exc)})")
        return {
            **data,
            "StandingsTable": {**data["StandingsTable"], "StandingsLists": lists},
            "warnings": warnings,
        }

    @model_validator(mode="before")
    @classmethod
    def _validate_rows_individually(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("RaceTable"), dict):
            return data
        warnings: list[str] = []
        races: list[JRace] = []
        for index, race in enumerate(data["RaceTable"].get("Races") or []):
            if not isinstance(race, dict):
                warnings.append(f"jolpica race #{index} rejected (not an object)")
                continue
            where = f"{race.get('season')} round {race.get('round')}"
            shell = {k: v for k, v in race.items() if k not in _ROW_MODELS}
            for key, model in _ROW_MODELS.items():
                if key not in race:
                    continue
                kept = []
                for row_index, row in enumerate(race.get(key) or []):
                    try:
                        kept.append(model.model_validate(row))
                    except ValidationError as exc:
                        driver = (
                            (row.get("Driver") or {}).get("driverId")
                            if isinstance(row, dict)
                            else None
                        )
                        warnings.append(
                            f"{where} {key} row {row_index} ({driver or 'unknown driver'}) "
                            f"rejected ({_first_error(exc)})"
                        )
                shell[key] = kept
            try:
                races.append(JRace.model_validate(shell))
            except ValidationError as exc:
                warnings.append(f"{where}: race rejected ({_first_error(exc)})")
        return {**data, "RaceTable": {**data["RaceTable"], "Races": races}, "warnings": warnings}

    @property
    def races(self) -> list[JRace]:
        return self.race_table.races if self.race_table else []

    @property
    def standings(self) -> list[JStandingsList]:
        return self.standings_table.lists if self.standings_table else []
