from celery import Celery

from apex_core.config import get_settings

settings = get_settings()

app = Celery(
    "apex_worker",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["apex_worker.tasks"],
)

app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
)
