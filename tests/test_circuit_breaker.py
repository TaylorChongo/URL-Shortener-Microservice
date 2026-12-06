from contextlib import nullcontext

import pytest
import redis
from celery.exceptions import Retry

from app import circuit_breaker, tasks
from app.preview_client import PreviewUnavailable, WebsiteDown

URL = "https://brokensite.test/page"


class FakeRedis:
    """A dict pretending to be Redis: just the commands the breaker uses (TTLs are ignored)."""

    def __init__(self) -> None:
        self.data = {}

    def exists(self, key):
        return 1 if key in self.data else 0

    def incr(self, key):
        self.data[key] = int(self.data.get(key, 0)) + 1
        return self.data[key]

    def expire(self, key, seconds):
        pass

    def set(self, key, value, ex=None):
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


class BrokenRedis:
    """Redis is down: every command fails."""

    def __getattr__(self, name):
        def fail(*args, **kwargs):
            raise redis.ConnectionError("Redis is down")

        return fail


@pytest.fixture
def fake_redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(circuit_breaker, "redis_client", fake)
    return fake


# ---------- the breaker on its own ----------


def test_domain_of():
    assert circuit_breaker.domain_of("https://www.github.com/login?next=/") == "www.github.com"


def test_stays_closed_below_the_threshold(fake_redis):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD - 1):
        circuit_breaker.record_failure(URL)

    assert circuit_breaker.is_open(URL) is False


def test_trips_at_the_threshold(fake_redis):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD):
        circuit_breaker.record_failure(URL)

    assert circuit_breaker.is_open(URL) is True


def test_one_breaker_per_website(fake_redis):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD):
        circuit_breaker.record_failure(URL)

    assert circuit_breaker.is_open("https://github.com") is False


def test_a_success_resets_the_count(fake_redis):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD - 1):
        circuit_breaker.record_failure(URL)
    circuit_breaker.record_success(URL)
    circuit_breaker.record_failure(URL)

    assert circuit_breaker.is_open(URL) is False  # 1 failure in a row, not 5


def test_half_open_test_call_that_fails_trips_it_again(fake_redis):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD):
        circuit_breaker.record_failure(URL)
    fake_redis.delete(circuit_breaker.open_key(URL))  # the 5 minutes are up (Redis TTL)
    assert circuit_breaker.is_open(URL) is False  # half-open: one test call may go

    circuit_breaker.record_failure(URL)  # ...and it fails

    assert circuit_breaker.is_open(URL) is True


def test_redis_down_lets_calls_through(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "redis_client", BrokenRedis())

    circuit_breaker.record_failure(URL)  # no crash
    circuit_breaker.record_success(URL)  # no crash
    assert circuit_breaker.is_open(URL) is False  # fail open


# ---------- the breaker inside the preview task ----------


class FakeURLs:
    """Stands in for URLRepository: saving a preview does nothing."""

    def __init__(self, session) -> None:
        pass

    def save_preview(self, url_id, preview):
        pass


@pytest.fixture
def task_with_breaker(monkeypatch, fake_redis):
    """The task uses the real breaker (on the fake Redis); database and retries are faked."""
    monkeypatch.setattr(tasks, "SessionLocal", nullcontext)
    monkeypatch.setattr(tasks, "URLRepository", FakeURLs)
    monkeypatch.setattr(tasks.fetch_link_preview, "retry", lambda countdown: Retry())


def run_task() -> None:
    tasks.fetch_link_preview.push_request(retries=0)
    try:
        tasks.fetch_link_preview.run(7, URL)
    finally:
        tasks.fetch_link_preview.pop_request()


def test_open_breaker_skips_the_call(monkeypatch, task_with_breaker):
    for _ in range(circuit_breaker.FAILURE_THRESHOLD):
        circuit_breaker.record_failure(URL)
    calls = []
    monkeypatch.setattr(tasks, "fetch_preview", lambda url: calls.append(url))

    run_task()  # no retry either

    assert calls == []


def test_website_down_counts_against_the_website(monkeypatch, fake_redis, task_with_breaker):
    def website_down(url):
        raise WebsiteDown("502")

    monkeypatch.setattr(tasks, "fetch_preview", website_down)

    with pytest.raises(Retry):
        run_task()

    assert fake_redis.data[circuit_breaker.failures_key(URL)] == 1


def test_preview_service_down_does_not_count_against_the_website(monkeypatch, fake_redis, task_with_breaker):
    def service_down(url):
        raise PreviewUnavailable("preview service unreachable")

    monkeypatch.setattr(tasks, "fetch_preview", service_down)

    with pytest.raises(Retry):
        run_task()

    assert circuit_breaker.failures_key(URL) not in fake_redis.data


def test_success_closes_the_breaker(monkeypatch, fake_redis, task_with_breaker):
    circuit_breaker.record_failure(URL)
    monkeypatch.setattr(tasks, "fetch_preview", lambda url: {"title": "Back", "description": None, "favicon": None})

    run_task()

    assert circuit_breaker.failures_key(URL) not in fake_redis.data
