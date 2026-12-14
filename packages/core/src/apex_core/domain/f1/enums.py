"""Controlled vocabularies for the canonical F1 model.

Values are stored as lowercase strings in the database (VARCHAR + CHECK constraint),
so they must never be renamed without a migration.
"""

from enum import StrEnum


class SessionType(StrEnum):
    PRACTICE_1 = "practice_1"
    PRACTICE_2 = "practice_2"
    PRACTICE_3 = "practice_3"
    SPRINT_QUALIFYING = "sprint_qualifying"  # includes 2023 "Sprint Shootout"
    SPRINT = "sprint"
    QUALIFYING = "qualifying"
    RACE = "race"
    TESTING = "testing"


class SessionStatus(StrEnum):
    SCHEDULED = "scheduled"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ABANDONED = "abandoned"


class MeetingFormat(StrEnum):
    CONVENTIONAL = "conventional"
    SPRINT = "sprint"
    TESTING = "testing"


class Classification(StrEnum):
    FINISHED = "finished"
    LAPPED = "lapped"
    RETIRED = "retired"
    DISQUALIFIED = "disqualified"
    DID_NOT_START = "did_not_start"
    DID_NOT_QUALIFY = "did_not_qualify"
    NOT_CLASSIFIED = "not_classified"
    EXCLUDED = "excluded"


class Compound(StrEnum):
    SOFT = "soft"
    MEDIUM = "medium"
    HARD = "hard"
    INTERMEDIATE = "intermediate"
    WET = "wet"
    UNKNOWN = "unknown"


class MessageScope(StrEnum):
    TRACK = "track"
    SECTOR = "sector"
    DRIVER = "driver"


class NeutralisationType(StrEnum):
    SAFETY_CAR = "safety_car"
    VIRTUAL_SAFETY_CAR = "virtual_safety_car"
    RED_FLAG = "red_flag"


class QualityStatus(StrEnum):
    CONFIRMED = "confirmed"
    ESTIMATED = "estimated"
    MISSING = "missing"
    CONFLICTING = "conflicting"
    STALE = "stale"


class LicenseClass(StrEnum):
    CC_BY_NC_SA_4_0 = "cc_by_nc_sa_4_0"
    NON_COMMERCIAL_TERMS = "non_commercial_terms"
    SUBSCRIPTION_RESTRICTED = "subscription_restricted"
    INTERNAL_DERIVED = "internal_derived"
    UNKNOWN = "unknown"


class CoverageStatus(StrEnum):
    AVAILABLE = "available"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    NOT_APPLICABLE = "not_applicable"


class Dataset(StrEnum):
    RESULTS = "results"
    LAPS = "laps"
    STINTS = "stints"
    PIT_STOPS = "pit_stops"
    RACE_CONTROL = "race_control"
    WEATHER = "weather"
    TELEMETRY = "telemetry"


class EntityType(StrEnum):
    SEASON = "season"
    CIRCUIT = "circuit"
    DRIVER = "driver"
    CONSTRUCTOR = "constructor"
    MEETING = "meeting"
    SESSION = "session"


class ConflictStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    ACCEPTED = "accepted"


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
