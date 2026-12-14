"""Integration tests: the database enforces the same rules as the domain layer.

Needs a migrated PostgreSQL (`alembic upgrade head`). Skipped if the database is unreachable.
Every test runs inside a transaction that is rolled back, so nothing is left behind.
"""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from apex_core.domain.f1.enums import (
    Compound,
    LicenseClass,
    QualityStatus,
    SessionType,
)
from apex_core.infrastructure.database.models import (
    Circuit,
    Constructor,
    Driver,
    F1Session,
    Lap,
    Meeting,
    Provider,
    Season,
    SessionEntry,
    Stint,
)
from apex_core.infrastructure.database.session import engine
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Iterator[Session]:
    try:
        connection = engine.connect()
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable")
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def entry(db: Session) -> SessionEntry:
    """A minimal but complete chain: season → meeting → session → entry."""
    openf1 = db.scalars(select(Provider).where(Provider.slug == "openf1")).one()
    prov = {"source_provider_id": openf1.id, "license_class": LicenseClass.CC_BY_NC_SA_4_0}

    season = Season(year=2099, **prov)
    circuit = Circuit(slug="test-circuit", name="Test Circuit", **prov)
    meeting = Meeting(
        season=season, circuit=circuit, round=1, slug="2099-test-gp", name="Test GP", **prov
    )
    race = F1Session(meeting=meeting, type=SessionType.RACE, name="Race", **prov)
    driver = Driver(
        slug="test-driver", given_name="Test", family_name="Driver", full_name="Test Driver", **prov
    )
    team = Constructor(slug="test-team", name="Test Team", **prov)
    entry = SessionEntry(session=race, driver=driver, constructor=team, car_number=99, **prov)
    db.add(entry)
    db.flush()
    return entry


def _prov(entry: SessionEntry) -> dict:
    return {"source_provider_id": entry.source_provider_id, "license_class": entry.license_class}


def test_providers_are_seeded(db: Session):
    slugs = set(db.scalars(select(Provider.slug)))
    assert {"jolpica", "openf1", "fastf1", "apex"} <= slugs


def test_provenance_defaults_are_applied(db: Session, entry: SessionEntry):
    db.refresh(entry)
    assert entry.quality_status is QualityStatus.CONFIRMED
    assert entry.schema_version == 1
    assert entry.ingested_at is not None


def test_full_chain_round_trips(db: Session, entry: SessionEntry):
    db.add(Lap(entry=entry, lap_number=1, lap_time_ms=81_234, **_prov(entry)))
    db.add(
        Stint(
            entry=entry,
            stint_number=1,
            compound=Compound.SOFT,
            lap_start=1,
            lap_end=18,
            **_prov(entry),
        )
    )
    db.flush()
    db.expire_all()
    loaded = db.get(SessionEntry, entry.id)
    assert loaded.session.meeting.season.year == 2099
    assert loaded.laps[0].lap_time_ms == 81_234
    assert loaded.stints[0].compound is Compound.SOFT


def test_duplicate_lap_is_rejected(db: Session, entry: SessionEntry):
    db.add(Lap(entry=entry, lap_number=5, lap_time_ms=80_000, **_prov(entry)))
    db.flush()
    with pytest.raises(IntegrityError, match="uq_laps_entry_id"), db.begin_nested():
        db.add(Lap(entry=entry, lap_number=5, lap_time_ms=80_100, **_prov(entry)))
        db.flush()


def test_database_rejects_non_positive_lap_time(db: Session, entry: SessionEntry):
    with pytest.raises(IntegrityError, match="ck_laps_lap_time_positive"), db.begin_nested():
        db.add(Lap(entry=entry, lap_number=2, lap_time_ms=0, **_prov(entry)))
        db.flush()


def test_database_rejects_inverted_stint(db: Session, entry: SessionEntry):
    with pytest.raises(IntegrityError, match="ck_stints_lap_range_valid"), db.begin_nested():
        db.add(Stint(entry=entry, stint_number=1, lap_start=20, lap_end=10, **_prov(entry)))
        db.flush()


def test_database_rejects_unknown_enum_values(db: Session, entry: SessionEntry):
    """CHECK constraints protect the data even from raw SQL that bypasses the ORM."""
    with (
        pytest.raises(IntegrityError, match="ck_session_entries_quality_status"),
        db.begin_nested(),
    ):
        db.execute(
            text("UPDATE session_entries SET quality_status = 'probably_fine' WHERE id = :id"),
            {"id": entry.id},
        )


def test_deleting_a_session_cascades_to_its_timing_data(db: Session, entry: SessionEntry):
    db.add(Lap(entry=entry, lap_number=1, lap_time_ms=81_000, **_prov(entry)))
    db.flush()
    session_id, entry_id = entry.session_id, entry.id
    db.execute(text("DELETE FROM sessions WHERE id = :id"), {"id": session_id})
    remaining = db.execute(text("SELECT count(*) FROM laps WHERE entry_id = :id"), {"id": entry_id})
    assert remaining.scalar_one() == 0


def test_timestamps_are_stored_with_timezone(db: Session, entry: SessionEntry):
    lap = Lap(
        entry=entry,
        lap_number=3,
        lap_time_ms=80_500,
        started_at=datetime(2099, 5, 24, 13, 0, tzinfo=UTC),
        **_prov(entry),
    )
    db.add(lap)
    db.flush()
    db.refresh(lap)
    assert lap.started_at.utcoffset() is not None
