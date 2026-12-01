from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import redirect


class FakeQueue:
    """Stands in for the Celery task queue: remembers the visits sent to the worker."""

    def __init__(self) -> None:
        self.clicks = []

    def queue_click(self, url_id, ip_address, user_agent, referrer):
        self.clicks.append((url_id, ip_address, user_agent, referrer))


class FakeURLs:
    def __init__(self, active=None, expired=None, existing=None) -> None:
        self.active = active
        self.expired = expired
        self.existing = existing

    def active_urls(self, code):
        return self.active

    def expired_urls(self, code):
        return self.expired

    def get_by_code(self, code):
        return self.existing


@pytest.fixture
def fake_request(monkeypatch):
    monkeypatch.setattr(redirect, "get_cached_link", lambda code: None)
    monkeypatch.setattr(redirect, "cache_link", lambda code, url: None)
    monkeypatch.setattr(redirect, "visitor_ip", lambda request: "127.0.0.1")
    return SimpleNamespace(headers={})


def test_redirects_active_link_and_queues_click(fake_request, monkeypatch):
    queue = FakeQueue()
    monkeypatch.setattr(redirect, "queue_click", queue.queue_click)
    url = SimpleNamespace(id=1, original_url="https://example.org", is_active=True, expires_at=None)

    response = redirect.redirect_to_url("abc123", fake_request, FakeURLs(active=url))

    assert response.status_code == 302
    assert response.headers["location"] == "https://example.org"
    # the visit was handed to the background queue, with the link's id and the visitor's IP
    assert queue.clicks == [(1, "127.0.0.1", "", None)]


def test_queued_click_survives_a_cache_hit(fake_request, monkeypatch):
    """A redirect answered from the Redis cache still records the visit."""
    queue = FakeQueue()
    monkeypatch.setattr(redirect, "queue_click", queue.queue_click)
    monkeypatch.setattr(
        redirect, "get_cached_link", lambda code: {"id": 7, "original_url": "https://example.org"}
    )

    response = redirect.redirect_to_url("abc123", fake_request, FakeURLs())

    assert response.status_code == 302
    assert response.headers["location"] == "https://example.org"
    assert queue.clicks == [(7, "127.0.0.1", "", None)]


@pytest.mark.parametrize(
    ("urls", "status_code", "message"),
    [
        (FakeURLs(expired=object()), 410, "This short link has expired"),
        (FakeURLs(existing=SimpleNamespace(is_active=False)), 410, "This short link has been switched off"),
        (FakeURLs(), 404, "Short URL not found"),
    ],
)
def test_redirect_rejects_unavailable_link(fake_request, urls, status_code, message):
    with pytest.raises(HTTPException) as raised:
        redirect.redirect_to_url("abc123", fake_request, urls)

    assert raised.value.status_code == status_code
    assert raised.value.detail == message
