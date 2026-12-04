import logging

import httpx

from app.config import PREVIEW_SERVICE_URL

logger = logging.getLogger(__name__)

# The preview service gives a website up to 5 seconds,
# so we wait a little longer than that for its answer.
PREVIEW_TIMEOUT_SECONDS = 8


def fetch_preview(url: str) -> dict | None:
    """Ask the preview service for a page's title, description and favicon.

    Returns None if anything goes wrong: a preview is a nice extra, never a reason to fail.
    """
    try:
        response = httpx.get(
            f"{PREVIEW_SERVICE_URL}/preview",
            params={"url": url},  # httpx adds "?url=..." and escapes special characters
            timeout=PREVIEW_TIMEOUT_SECONDS,
        )
        response.raise_for_status()  # a 502 or 422 from the preview service counts as a failure
        return response.json()
    except httpx.HTTPError as error:
        logger.warning("Preview unavailable for %s: %s", url, error)
        return None
