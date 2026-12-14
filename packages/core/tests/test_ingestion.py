"""Ingestion pipeline integration tests (APEX-015, APEX-016, APEX-017).

The batch is produced by the real Jolpica adapter against the fake server, then moved to
a test-only provider and year 2099. That keeps these tests independent of any real data
already in the database, and every test is rolled back afterwards.
"""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from apex_core.domain.f1.enums import CoverageStatus, Dataset, LicenseClass, RunStatus
from apex_core.domain.f1.schemas import SessionResultRecord
from apex_core.infrastructure.database.models import (
    ExternalId,
    F1Session,
    IngestionRun,
    Meeting,
    Provider,
    SessionDataCoverage,
    SessionEntry,
    SessionResult,
    SourceRecord,
)
from apex_core.infrastructure.database.session import engine
from apex_core.infrastructure.providers.base import AdapterBatch
from apex_core.ingestion import IngestionPipeline
from apex_core.ingestion.jobs import run_ingestion
from apex_core.ingestion.report import Outcome
from jolpica_helpers import fake_jolpica_batch
from sqlalchemy import Connection, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

TEST_PROVIDER = "apex_test"


def _retarget(value: Any) -> Any:
    """Recursively move a dumped record to the test provider and year 2099."""
    if isinstance(value, dict):
        out = {k: _retarget(v) for k, v in value.items()}
        if out.get("provider") == "jolpica":
            out["provider"] = TEST_PROVIDER
        if isinstance(out.get("external_id"), str) and out["external_id"].startswith("2023"):
            out["external_id"] = "2099" + out["external_id"][4:]
        for key in ("season", "year"):
            if out.get(key) == 2023:
                out[key] = 2099
        return out
    if isinstance(value, list):
        return [_retarget(v) for v in value]
    return value


def isolate(batch: AdapterBatch) -> AdapterBatch:
    records = [type(r).model_validate(_retarget(r.model_dump())) for r in batch.records]
    return AdapterBatch(
        provider=TEST_PROVIDER,
        responses=batch.responses,
        records=records,
        warnings=list(batch.warnings),
    )


@pytest.fixture
def connection() -> Iterator[Connection]:
    try:
        conn = engine.connect()
    except OperationalError:
        pytest.skip("PostgreSQL is not reachable")
    transaction = conn.begin()
    conn.execute(
        Provider.__table__.insert().values(
            slug=TEST_PROVIDER,
            name="Apex test provider",
            license_class=LicenseClass.INTERNAL_DERIVED.value,
        )
    )
    try:
        yield conn
    finally:
        transaction.rollback()
        conn.close()


def new_session(conn: Connection) -> Session:
    return Session(bind=conn, join_transaction_mode="create_savepoint")


@pytest.fixture
def db(connection: Connection) -> Iterator[Session]:
    session = new_session(connection)
    yield session
    session.close()


@pytest.fixture
def batch(load_fixture) -> AdapterBatch:
    return isolate(fake_jolpica_batch(load_fixture))


def count(db: Session, model, *where) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where))


def provider_id(db: Session) -> int:
    return db.scalar(select(Provider.id).where(Provider.slug == TEST_PROVIDER))


# --------------------------------------------------------------------------- first import


def test_first_ingestion_creates_everything(db, batch):
    report = IngestionPipeline(db).ingest(batch)
    created = {name: c.get("created", 0) for name, c in report.as_stats()["entities"].items()}

    assert created["season"] == 1
    assert created["meeting"] == 22
    assert created["session"] == 110
    assert created["session_result"] == 60  # 20 race + 20 qualifying + 20 sprint
    assert report.source_records_new == len(batch.responses)
    assert report.total(Outcome.SKIPPED) == 0

    pid = provider_id(db)
    assert count(db, Meeting, Meeting.source_provider_id == pid) == 22
    assert count(db, SessionResult, SessionResult.source_provider_id == pid) == 60
    assert count(db, SourceRecord, SourceRecord.provider_id == pid) == len(batch.responses)


def test_every_row_is_linked_to_its_source_response(db, batch):
    IngestionPipeline(db).ingest(batch)
    pid = provider_id(db)
    unlinked = count(
        db,
        SessionResult,
        SessionResult.source_provider_id == pid,
        SessionResult.source_record_id.is_(None),
    )
    assert unlinked == 0
    result = db.scalars(
        select(SessionResult).where(SessionResult.source_provider_id == pid)
    ).first()
    source = db.get(SourceRecord, result.source_record_id)
    assert source.provider_id == pid
    assert source.payload["MRData"]  # the exact raw response is kept


def test_external_ids_map_provider_identifiers(db, batch):
    IngestionPipeline(db).ingest(batch)
    mapped = db.scalars(
        select(ExternalId.external_id).where(
            ExternalId.provider_id == provider_id(db), ExternalId.entity_type == "session"
        )
    ).all()
    assert "2099/9/race" in mapped
    assert len(mapped) == 110


def test_results_coverage_is_recorded(db, batch):
    IngestionPipeline(db).ingest(batch)
    rows = db.execute(
        select(F1Session.type, SessionDataCoverage.status, SessionDataCoverage.record_count)
        .join(F1Session, SessionDataCoverage.session_id == F1Session.id)
        .where(
            F1Session.source_provider_id == provider_id(db),
            SessionDataCoverage.dataset == Dataset.RESULTS,
        )
    ).all()
    assert sorted((t.value, s, n) for t, s, n in rows) == [
        ("qualifying", CoverageStatus.AVAILABLE, 20),
        ("race", CoverageStatus.AVAILABLE, 20),
        ("sprint", CoverageStatus.AVAILABLE, 20),
    ]


# --------------------------------------------------------------------------- idempotency


def test_reingesting_the_same_batch_changes_nothing(connection, batch):
    with new_session(connection) as db:
        IngestionPipeline(db).ingest(batch)
        db.commit()
    with new_session(connection) as db:
        before = count(db, SessionEntry)
        report = IngestionPipeline(db).ingest(batch)
        assert report.total(Outcome.CREATED) == 0
        assert report.total(Outcome.UPDATED) == 0
        assert report.source_records_new == 0
        assert report.source_records_seen == len(batch.responses)
        assert count(db, SessionEntry) == before


def test_a_changed_value_is_one_update(connection, batch):
    with new_session(connection) as db:
        IngestionPipeline(db).ingest(batch)
        db.commit()

    target = next(
        r
        for r in batch.records
        if isinstance(r, SessionResultRecord)
        and r.session.external_id == "2099/9/race"
        and r.position == 10
    )
    corrected = target.model_copy(update={"points": Decimal("2")})
    changed = AdapterBatch(
        provider=batch.provider,
        responses=batch.responses,
        records=[corrected if r is target else r for r in batch.records],
    )
    with new_session(connection) as db:
        report = IngestionPipeline(db).ingest(changed)
        assert report.total(Outcome.UPDATED) == 1
        assert report.counts["session_result"]["updated"] == 1
        assert report.total(Outcome.CREATED) == 0


# --------------------------------------------------------------------------- robustness


def test_records_pointing_at_unknown_entities_are_skipped_with_warnings(db, batch):
    results_only = AdapterBatch(
        provider=batch.provider,
        responses=batch.responses,
        records=[r for r in batch.records if isinstance(r, SessionResultRecord)],
    )
    report = IngestionPipeline(db).ingest(results_only)
    assert report.counts["session_result"]["skipped"] == 60
    assert report.total(Outcome.CREATED) == 0
    assert any("unknown session" in w for w in report.warnings)


# --------------------------------------------------------------------------- jobs


def test_successful_job_records_a_run(connection, batch):
    result = run_ingestion(
        TEST_PROVIDER,
        "test.season",
        {"year": 2099},
        lambda: batch,
        session_factory=lambda: new_session(connection),
    )
    assert result.status is RunStatus.SUCCEEDED
    with new_session(connection) as db:
        run = db.get(IngestionRun, result.run_id)
        assert run.status is RunStatus.SUCCEEDED
        assert run.finished_at is not None
        assert run.stats["totals"]["created"] > 0
        assert run.params == {"year": 2099}


def test_failed_job_records_the_error_and_reraises(connection):
    def broken_fetch():
        raise RuntimeError("provider exploded")

    with pytest.raises(RuntimeError, match="exploded"):
        run_ingestion(
            TEST_PROVIDER,
            "test.season",
            {"year": 2099},
            broken_fetch,
            session_factory=lambda: new_session(connection),
        )
    with new_session(connection) as db:
        run = db.scalars(
            select(IngestionRun)
            .where(IngestionRun.job == "test.season")
            .order_by(IngestionRun.id.desc())
        ).first()
        assert run.status is RunStatus.FAILED
        assert run.error == "RuntimeError: provider exploded"
        assert run.finished_at is not None
