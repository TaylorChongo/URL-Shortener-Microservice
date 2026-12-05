import logging
from urllib.parse import urlsplit

import redis

from app.redis_client import redis_client

logger = logging.getLogger(__name__)

# A circuit breaker per website (domain), kept in Redis so every worker sees the same one.
#   closed    (normal)  -> call the website, count its failures
#   open      (tripped) -> 5 failures in a row: don't call it for 5 minutes
#   half-open (testing) -> the 5 minutes are up: the next call is a test.
#                          Success closes the breaker, one more failure trips it again.
# If Redis is down the breaker lets every call through ("fail open").

FAILURE_THRESHOLD = 5  # failures in a row that trip the breaker
OPEN_SECONDS = 300  # how long a tripped breaker stays open (5 minutes)
FAILURE_MEMORY_SECONDS = 600  # failures older than 10 minutes are forgotten


def domain_of(url: str) -> str:
    """ "https://www.github.com/login" -> "www.github.com" """
    return urlsplit(url).hostname or url


def failures_key(url: str) -> str:
    return f"breaker:failures:{domain_of(url)}"


def open_key(url: str) -> str:
    return f"breaker:open:{domain_of(url)}"


def is_open(url: str) -> bool:
    """True while the breaker for this website is tripped: don't call it."""
    try:
        return redis_client.exists(open_key(url)) == 1
    except redis.RedisError as error:
        logger.warning("Circuit breaker unavailable, letting the call through: %s", error)
        return False


def record_failure(url: str) -> None:
    """Count one failure for this website; trip the breaker when there are too many."""
    try:
        failures = redis_client.incr(failures_key(url))  # creates the key at 1 if it is new
        redis_client.expire(failures_key(url), FAILURE_MEMORY_SECONDS)
        if failures >= FAILURE_THRESHOLD:
            redis_client.set(open_key(url), "1", ex=OPEN_SECONDS)  # ex = TTL: closes again on its own
            logger.warning(
                "Circuit breaker OPEN for %s after %d failures: no calls for %ds",
                domain_of(url), failures, OPEN_SECONDS,
            )
        # We keep the count (it outlives the open key). So when the 5 minutes are up,
        # the test call's failure makes it 6, which trips the breaker again straight away.
    except redis.RedisError as error:
        logger.warning("Circuit breaker unavailable, failure not counted: %s", error)


def record_success(url: str) -> None:
    """The website answered: forget its failures (back to closed)."""
    try:
        redis_client.delete(failures_key(url))
    except redis.RedisError as error:
        logger.warning("Circuit breaker unavailable, success not recorded: %s", error)
