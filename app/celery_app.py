from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging

from app.config import CELERY_BROKER_URL, CELERY_RESULT_BACKEND
from app.logging_config import configure_logging

# The Celery app: one shared object for the API (which sends tasks) and the
# worker containers (which run them). Redis is the message broker, the same
# server the cache uses, but on its own databases (see config.py).
celery_app = Celery(
    "url_shortener",
    broker=CELERY_BROKER_URL,
    backend=CELERY_RESULT_BACKEND,
    include=["app.tasks"],  # so the worker knows every task
)

celery_app.conf.update(
    timezone="UTC",
    enable_utc=True,
    # a task is not marked done until the worker finishes it, so a crash mid-task
    # gives the task back to another worker instead of losing the click
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    # don't hold a message for a task the code doesn't know (old messages after a deploy)
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
)

# The nightly schedule, run by the beat container. 3:00 AM UTC, when traffic is lowest.
celery_app.conf.beat_schedule = {
    "archive-expired-urls-nightly": {
        "task": "app.tasks.archive_expired_urls",
        "schedule": crontab(hour=3, minute=0),
    },
}


@setup_logging.connect
def _use_json_logging(**_kwargs) -> None:
    # the worker's own logs go through the same JSON format as the API's
    configure_logging()
