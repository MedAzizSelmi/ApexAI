"""Ingestion jobs: fetch with an adapter, persist with the pipeline, record the run.

Each job writes an `ingestion_runs` row *before* doing any work, then updates it with
the outcome. A crash therefore leaves a visible `failed` run, never a silent gap.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import RunStatus
from apex_core.infrastructure.database.models import IngestionRun
from apex_core.infrastructure.database.session import SessionLocal
from apex_core.infrastructure.providers.base import AdapterBatch
from apex_core.infrastructure.providers.jolpica import JolpicaAdapter, JolpicaClient
from apex_core.ingestion.identity import IdentityResolver
from apex_core.ingestion.pipeline import IngestionPipeline
from apex_core.ingestion.report import IngestionReport

logger = logging.getLogger(__name__)

MAX_STORED_WARNINGS = 500


@dataclass
class JobResult:
    run_id: int
    status: RunStatus
    report: IngestionReport | None
    error: str | None = None


def run_ingestion(
    provider: str,
    job: str,
    params: dict,
    fetch: Callable[[], AdapterBatch],
    *,
    session_factory: Callable[[], Session] = SessionLocal,
) -> JobResult:
    with session_factory() as db:
        run = IngestionRun(
            provider_id=IdentityResolver(db).provider_id(provider), job=job, params=params
        )
        db.add(run)
        db.commit()
        run_id = run.id
    logger.info("ingestion run %s started: %s %s", run_id, job, params)

    report: IngestionReport | None = None
    error: str | None = None
    try:
        batch = fetch()
        with session_factory() as db, db.begin():
            report = IngestionPipeline(db).ingest(batch)
        status = RunStatus.SUCCEEDED
    except Exception as exc:  # recorded on the run row, then re-raised
        status = RunStatus.FAILED
        error = f"{type(exc).__name__}: {exc}"
        logger.exception("ingestion run %s failed", run_id)
        raise
    finally:
        with session_factory() as db:
            run = db.get(IngestionRun, run_id)
            run.status = status
            run.finished_at = datetime.now(UTC)
            run.error = error
            if report is not None:
                run.stats = report.as_stats()
                run.warnings = report.warnings[:MAX_STORED_WARNINGS]
            db.commit()
        logger.info("ingestion run %s finished: %s", run_id, status)

    return JobResult(run_id=run_id, status=status, report=report)


def ingest_jolpica(
    year: int,
    round_: int | None = None,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    client_factory: Callable[[], JolpicaClient] = JolpicaClient.create,
) -> JobResult:
    """Fetch a Jolpica season (or one round) and persist it."""

    def fetch() -> AdapterBatch:
        client = client_factory()
        try:
            return JolpicaAdapter(client).fetch_season(year, round_)
        finally:
            client.close()

    return run_ingestion(
        "jolpica",
        "jolpica.season",
        {"year": year, "round": round_},
        fetch,
        session_factory=session_factory,
    )
