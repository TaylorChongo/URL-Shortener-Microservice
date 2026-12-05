import logging

import httpx

from app.config import PREVIEW_SERVICE_URL

logger = logging.getLogger(__name__)

# The preview service gives a website up to 5 seconds,
# so we wait a little longer than that for its answer.
PREVIEW_TIMEOUT_SECONDS = 8


class PreviewUnavailable(Exception):
    """A failure that may be temporary, so it is worth trying again later."""


class WebsiteDown(PreviewUnavailable):
    """The website itself failed (the preview service answered 502). Counts for the circuit breaker."""


def fetch_preview(url: str) -> dict | None:
    """Ask the preview service for a page's title, description and favicon.

    - Works: returns the preview.
    - Can never work (e.g. 422, not a real web address): returns None, retrying would not help.
    - May work later (service down, too slow, website down): raises PreviewUnavailable.
    """
    try:
        response = httpx.get(
            f"{PREVIEW_SERVICE_URL}/preview",
            params={"url": url},  # httpx adds "?url=..." and escapes special characters
            timeout=PREVIEW_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as error:
        # no answer at all: the preview service is down, restarting or too slow
        raise PreviewUnavailable(f"preview service unreachable: {error}")

    if response.status_code == 502:
        raise WebsiteDown("the website did not answer (preview service answered 502)")

    if response.status_code >= 500:
        # 500/503 = the preview service itself had trouble, not the website
        raise PreviewUnavailable(f"preview service answered {response.status_code}")

    if response.status_code != 200:
        logger.warning("No preview for %s: preview service answered %s", url, response.status_code)
        return None

    return response.json()
