from datetime import UTC, datetime

import redis
from apex_core.config import get_settings
from apex_core.domain.f1.enums import SessionType
from apex_core.infrastructure.providers.http import ProviderUnavailableError
from apex_core.ingestion.backfill import Backfill, BackfillConfig, Unit
from apex_core.ingestion.jobs import ingest_jolpica, ingest_openf1

from apex_worker.celery_app import app

BACKFILL_LOCK = "apex:backfill:lock"
BACKFILL_LOCK_SECONDS = 3 * 3600  # longer than any single season takes


@app.task(name="apex.system.ping")
def ping() -> dict:
    """Smoke-test task: proves the worker receives and executes jobs."""
    return {"status": "pong", "at": datetime.now(UTC).isoformat()}


@app.task(
    name="apex.ingest.jolpica_season",
    bind=True,
    max_retries=3,
    default_retry_delay=600,  # provider outages are usually minutes, not seconds
    acks_late=True,  # if the worker dies mid-import, the job is redelivered
)
def ingest_jolpica_season(self, year: int, round_: int | None = None) -> dict:
    """Fetch and persist one Jolpica season (or round). Safe to retry: ingestion is idempotent."""
    try:
        result = ingest_jolpica(year, round_)
    except ProviderUnavailableError as exc:
        raise self.retry(exc=exc) from exc
    return _summary(result)


@app.task(
    name="apex.ingest.openf1_season",
    bind=True,
    max_retries=3,
    default_retry_delay=600,
    acks_late=True,
)
def ingest_openf1_season(
    self, year: int, round_: int | None = None, sessions: list[str] | None = None
) -> dict:
    """Fetch and persist OpenF1 timing data. Ingest the Jolpica season first."""
    session_types = [SessionType(s) for s in (sessions or ["race"])]
    try:
        result = ingest_openf1(year, round_, sessions=session_types)
    except ProviderUnavailableError as exc:
        raise self.retry(exc=exc) from exc
    return _summary(result)


def _summary(result) -> dict:
    stats = result.report.as_stats() if result.report else {}
    return {
        "run_id": result.run_id,
        "status": result.status.value,
        "totals": stats.get("totals", {}),
        "identity": stats.get("identity", {}),
        "warnings": len(result.report.warnings) if result.report else 0,
    }


@app.task(name="apex.ingest.backfill_step", bind=True, acks_late=False)
def backfill_step(
    self,
    config: dict,
    max_units: int | None = None,
    failed: list[list] | None = None,
    done_count: int = 0,
) -> dict:
    """Run ONE unit of the historical import, then schedule the next step.

    One short task per season instead of one multi-hour task: nothing is lost if the
    worker restarts, and the Redis broker never redelivers a long-running task. A lock
    guarantees a single importer at a time even if `run --celery` is started twice.
    """
    lock = redis.Redis.from_url(get_settings().redis_url).lock(
        BACKFILL_LOCK, timeout=BACKFILL_LOCK_SECONDS, blocking=False
    )
    if not lock.acquire():
        return {"status": "another importer is running; not started"}

    failed_units = {Unit(provider, year) for provider, year in (failed or [])}
    try:
        backfill = Backfill(BackfillConfig.from_dict(config))
        pending = backfill.pending(failed_units)
        if not pending or (max_units is not None and done_count >= max_units):
            return {"status": "complete", "units_run": done_count, "failed": failed or []}
        unit = pending[0]
        try:
            backfill.run_unit(unit)
        except Exception:  # the run row already records the error; move on
            failed_units.add(unit)
    finally:
        lock.release()

    backfill_step.apply_async(
        kwargs={
            "config": config,
            "max_units": max_units,
            "failed": [[u.provider, u.year] for u in sorted(failed_units)],
            "done_count": done_count + 1,
        }
    )
    return {"status": "continuing", "unit": str(unit), "units_run": done_count + 1}
