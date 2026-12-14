from datetime import UTC, datetime

from apex_worker.celery_app import app


@app.task(name="apex.system.ping")
def ping() -> dict:
    """Smoke-test task: proves the worker receives and executes jobs."""
    return {"status": "pong", "at": datetime.now(UTC).isoformat()}
