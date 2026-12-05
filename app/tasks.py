import logging

import redis.exceptions
from celery import Task
from celery.exceptions import OperationalError as CeleryOperationalError
from sqlalchemy.exc import OperationalError

from app.celery_app import celery_app
from app.database import SessionLocal
from app.geoip import find_location
from app import circuit_breaker
from app.preview_client import PreviewUnavailable, WebsiteDown, fetch_preview
from app.repositories import URLRepository

logger = logging.getLogger(__name__)

# Background tasks. They run inside the worker containers, outside any request,
# so each one opens (and closes) its own database session.


@celery_app.task(
    bind=True,
    name="app.tasks.archive_expired_urls",
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def archive_expired_urls(self: Task) -> int:
    """Nightly cleanup: stamp links whose expiry date has passed as archived.

    Runs from the beat scheduler, so the site never pays for it during the day.
    """
    with SessionLocal() as session:
        urls = URLRepository(session)
        archived = urls.archive_expired_urls()

    logger.info("Archived %d expired link(s) (task %s)", archived, self.request.id)
    return archived


@celery_app.task(
    bind=True,
    name="app.tasks.record_click",
    # the database hiccup is usually temporary: retry a few times, further apart each time
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def record_click(
    self: Task,
    url_id: int,
    ip_address: str,
    user_agent: str,
    referrer: str | None,
) -> None:
    """Write one visit (the "write-behind" part): the redirect only queues this task."""
    country, city = find_location(ip_address)

    with SessionLocal() as session:
        urls = URLRepository(session)
        urls.add_click(
            url_id,
            ip_address=ip_address,
            user_agent=user_agent,
            referrer=referrer,
            country=country,
            city=city,
        )

    logger.info("Recorded click on link %s (task %s)", url_id, self.request.id)


# how many extra tries a preview gets after the first one fails
PREVIEW_MAX_RETRIES = 3


@celery_app.task(
    bind=True,
    name="app.tasks.fetch_link_preview",
    autoretry_for=(OperationalError,),
    retry_backoff=True,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def fetch_link_preview(self: Task, url_id: int, original_url: str) -> None:
    """Ask the preview service about a new link and save the answer.

    Runs in the worker, so creating a link never waits for a slow website.
    Temporary failures are tried again after 2, 4 and 8 seconds, then we give up.
    A website that keeps failing trips its circuit breaker, and we stop calling it for a while.
    """
    if circuit_breaker.is_open(original_url):
        logger.info("Skipped the preview for link %s: circuit breaker open for %s", url_id, circuit_breaker.domain_of(original_url))
        return  # no call and no retry; the link simply has no preview

    try:
        preview = fetch_preview(original_url)
    except PreviewUnavailable as error:
        if isinstance(error, WebsiteDown):
            circuit_breaker.record_failure(original_url)  # only the website's own failures count

        if self.request.retries >= PREVIEW_MAX_RETRIES:
            # give up gracefully: the link works fine, it just has no preview
            logger.warning("Gave up on the preview for link %s after %d retries: %s", url_id, PREVIEW_MAX_RETRIES, error)
            return
        wait_seconds = 2 ** (self.request.retries + 1)  # retries 0, 1, 2 -> wait 2, 4, 8 seconds
        logger.info("Preview for link %s failed (%s), trying again in %ds", url_id, error, wait_seconds)
        # back in the queue with a timer: the worker is free to do other work while it waits
        raise self.retry(countdown=wait_seconds)

    if preview is None:
        return  # fetch_preview already logged why; the link simply has no preview

    circuit_breaker.record_success(original_url)  # the website answered: back to normal

    with SessionLocal() as session:
        urls = URLRepository(session)
        urls.save_preview(url_id, preview)

    logger.info("Saved preview for link %s (task %s)", url_id, self.request.id)


def queue_preview(url_id: int, original_url: str) -> None:
    """Send a new link to the worker for its preview. Fail open, like queue_click."""
    try:
        fetch_link_preview.delay(url_id, original_url=original_url)
    except (redis.RedisError, CeleryOperationalError) as error:
        logger.warning("No preview for link %s, Redis is down: %s", url_id, error)


def queue_click(url_id: int, ip_address: str, user_agent: str, referrer: str | None) -> None:
    """Send a visit to the worker. Called from the redirect, never awaited.

    Fail open: if Redis (the broker) is down the visitor still gets their redirect,
    the visit is simply not recorded. A missing statistic is better than a broken link.
    """
    try:
        record_click.delay(url_id, ip_address=ip_address, user_agent=user_agent, referrer=referrer)
    except (redis.RedisError, CeleryOperationalError) as error:
        logger.warning("Visit to link %s not recorded, Redis is down: %s", url_id, error)
