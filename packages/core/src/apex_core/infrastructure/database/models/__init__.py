"""All ORM models. Importing this package registers every table on Base.metadata,
which Alembic's env.py relies on for autogenerate."""

from apex_core.infrastructure.database.models.events import F1Session, Meeting, SessionEntry
from apex_core.infrastructure.database.models.platform import (
    DataConflict,
    ExternalId,
    IngestionRun,
    SessionDataCoverage,
    SourceRecord,
)
from apex_core.infrastructure.database.models.reference import (
    Circuit,
    Constructor,
    Driver,
    Provider,
    Season,
)
from apex_core.infrastructure.database.models.results import (
    ConstructorStanding,
    DriverStanding,
    SessionResult,
)
from apex_core.infrastructure.database.models.timing import (
    Lap,
    Neutralisation,
    PitStop,
    RaceControlMessage,
    Stint,
    WeatherSample,
)

__all__ = [
    "Circuit",
    "Constructor",
    "ConstructorStanding",
    "DataConflict",
    "Driver",
    "DriverStanding",
    "ExternalId",
    "F1Session",
    "IngestionRun",
    "Lap",
    "Meeting",
    "Neutralisation",
    "PitStop",
    "Provider",
    "RaceControlMessage",
    "Season",
    "SessionDataCoverage",
    "SessionEntry",
    "SessionResult",
    "SourceRecord",
    "Stint",
    "WeatherSample",
]
