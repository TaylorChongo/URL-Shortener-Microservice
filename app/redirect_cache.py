import json
import logging
from datetime import datetime, timezone

import redis

from app.config import REDIRECT_CACHE_SECONDS
from app.models import URL
from app.redis_client import redis_client

logger = logging.getLogger(__name__)

# The redirect cache: "url:<code>" -> {"id": 7, "original_url": "https://..."}
# Only links that work (active, not expired) are saved.
# The cache only makes redirects faster, so when Redis is down we just use the database ("fail open").


def cache_key(code: str) -> str:
    return f"url:{code}"


def get_cached_link(code: str) -> dict | None:
    """Return {"id", "original_url"} if the code is in the cache, otherwise None."""
    try:
        value = redis_client.get(cache_key(code))
    except redis.RedisError as error:
        logger.warning("Redirect cache unavailable, using the database: %s", error)
        return None

    if value is None:
        return None
    return json.loads(value)  # the text '{"id": 7, ...}' back into a dict


def cache_link(code: str, url: URL) -> None:
    """Save a working link in the cache, for at most REDIRECT_CACHE_SECONDS."""
    seconds = REDIRECT_CACHE_SECONDS
    if url.expires_at is not None:
        # never keep it past its expiry date: Redis forgets it exactly when the link stops working
        seconds_left = int((url.expires_at - datetime.now(timezone.utc)).total_seconds())
        seconds = min(seconds, seconds_left)
    if seconds <= 0:
        return

    value = json.dumps({"id": url.id, "original_url": url.original_url})  # Redis stores text
    try:
        redis_client.set(cache_key(code), value, ex=seconds)
    except redis.RedisError as error:
        logger.warning("Redirect cache unavailable, link not cached: %s", error)


def forget_link(codes: list[str | None]) -> None:
    """Remove a link from the cache (its short code and its custom alias), after it changed."""
    keys = []
    for code in codes:
        if code is not None:
            keys.append(cache_key(code))

    try:
        redis_client.delete(*keys)
    except redis.RedisError as error:
        # the old version may stay in the cache until its TTL ends (at most REDIRECT_CACHE_SECONDS)
        logger.error("Could not remove %s from the redirect cache: %s", keys, error)
