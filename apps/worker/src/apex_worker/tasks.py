from datetime import UTC, datetime

from apex_core.infrastructure.providers.http import ProviderUnavailableError
from apex_core.ingestion.jobs import ingest_jolpica

from apex_worker.celery_app import app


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
    stats = result.report.as_stats() if result.report else {}
    return {
        "run_id": result.run_id,
        "status": result.status.value,
        "totals": stats.get("totals", {}),
        "warnings": len(result.report.warnings) if result.report else 0,
    }
