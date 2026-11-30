from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import redirect


class FakeService:
    def __init__(self) -> None:
        self.visits = []

    def record_visit(self, *args, **kwargs) -> None:
        self.visits.append((args, kwargs))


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


def test_redirects_active_link(fake_request):
    service = FakeService()
    url = SimpleNamespace(id=1, original_url="https://example.org", is_active=True, expires_at=None)

    response = redirect.redirect_to_url("abc123", fake_request, service, FakeURLs(active=url))

    assert response.status_code == 302
    assert response.headers["location"] == "https://example.org"
    assert service.visits[0][0][0] == 1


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
        redirect.redirect_to_url("abc123", fake_request, FakeService(), urls)

    assert raised.value.status_code == status_code
    assert raised.value.detail == message
