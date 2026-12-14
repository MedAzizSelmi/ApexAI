import time

import redis
from fastapi import APIRouter, Response, status
from sqlalchemy import text

from apex_core.config import get_settings
from apex_core.infrastructure.database.session import engine

router = APIRouter(prefix="/health", tags=["health"])


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def check_database() -> dict:
    start = time.perf_counter()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return {"status": "ok", "latency_ms": _elapsed_ms(start)}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}


def check_redis() -> dict:
    start = time.perf_counter()
    try:
        client = redis.Redis.from_url(
            get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        client.ping()
        return {"status": "ok", "latency_ms": _elapsed_ms(start)}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}


@router.get("")
def liveness() -> dict:
    """The API process is running."""
    return {"status": "ok"}


@router.get("/ready")
def readiness(response: Response) -> dict:
    """The API and its dependencies are reachable."""
    checks = {"database": check_database(), "redis": check_redis()}
    healthy = all(c["status"] == "ok" for c in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if healthy else "degraded", "checks": checks}
