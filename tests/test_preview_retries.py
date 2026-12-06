from contextlib import nullcontext

import httpx
import pytest
from celery.exceptions import Retry

from app import preview_client, tasks
from app.preview_client import PreviewUnavailable, WebsiteDown

# ---------- the client: which failures are worth a retry? ----------


def preview_service_answers(monkeypatch, status_code: int, body=None) -> None:
    def fake_get(url, params, timeout):
        return httpx.Response(status_code, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(preview_client.httpx, "get", fake_get)


def test_client_returns_the_preview(monkeypatch):
    preview_service_answers(monkeypatch, 200, {"title": "GitHub", "description": None, "favicon": None})

    assert preview_client.fetch_preview("https://github.com")["title"] == "GitHub"


def test_client_gives_none_for_a_bad_address(monkeypatch):
    preview_service_answers(monkeypatch, 422, {"detail": "not a URL"})

    assert preview_client.fetch_preview("hello") is None  # retrying could never help


def test_client_raises_website_down_for_502(monkeypatch):
    preview_service_answers(monkeypatch, 502, {"detail": "Could not fetch the page"})

    with pytest.raises(WebsiteDown):
        preview_client.fetch_preview("https://brokensite.test")


def test_client_service_trouble_is_temporary_but_not_the_websites_fault(monkeypatch):
    preview_service_answers(monkeypatch, 503)

    with pytest.raises(PreviewUnavailable) as caught:
        preview_client.fetch_preview("https://github.com")
    assert not isinstance(caught.value, WebsiteDown)


def test_client_service_unreachable_is_temporary(monkeypatch):
    def refused(url, params, timeout):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(preview_client.httpx, "get", refused)

    with pytest.raises(PreviewUnavailable):
        preview_client.fetch_preview("https://github.com")


# ---------- the task: retry, wait longer each time, then give up ----------


class FakeURLs:
    """Stands in for URLRepository: remembers the previews it was asked to save."""

    saved = []

    def __init__(self, session) -> None:
        pass

    def save_preview(self, url_id, preview):
        FakeURLs.saved.append((url_id, preview))


@pytest.fixture
def task_world(monkeypatch):
    """No database, no Redis: the task talks to fakes, and we record its retries."""
    FakeURLs.saved = []
    retries_asked = []

    def fake_retry(countdown):
        retries_asked.append(countdown)
        return Retry()  # the task does "raise self.retry(...)", like the real one

    monkeypatch.setattr(tasks, "SessionLocal", nullcontext)
    monkeypatch.setattr(tasks, "URLRepository", FakeURLs)
    monkeypatch.setattr(tasks.circuit_breaker, "is_open", lambda url: False)
    monkeypatch.setattr(tasks.circuit_breaker, "record_failure", lambda url: None)
    monkeypatch.setattr(tasks.circuit_breaker, "record_success", lambda url: None)
    monkeypatch.setattr(tasks.fetch_link_preview, "retry", fake_retry)
    return retries_asked


def run_task(retries_so_far: int) -> None:
    """Run the task as if Celery had already retried it retries_so_far times."""
    tasks.fetch_link_preview.push_request(retries=retries_so_far)
    try:
        tasks.fetch_link_preview.run(7, "https://github.com")
    finally:
        tasks.fetch_link_preview.pop_request()


def preview_fails(monkeypatch) -> None:
    def failing(url):
        raise PreviewUnavailable("preview service unreachable")

    monkeypatch.setattr(tasks, "fetch_preview", failing)


@pytest.mark.parametrize("retries_so_far, expected_wait", [(0, 2), (1, 4), (2, 8)])
def test_task_retries_with_exponential_backoff(monkeypatch, task_world, retries_so_far, expected_wait):
    preview_fails(monkeypatch)

    with pytest.raises(Retry):
        run_task(retries_so_far)

    assert task_world == [expected_wait]
    assert FakeURLs.saved == []


def test_task_gives_up_gracefully_after_the_last_retry(monkeypatch, task_world):
    preview_fails(monkeypatch)

    run_task(retries_so_far=tasks.PREVIEW_MAX_RETRIES)  # no exception: it just stops

    assert task_world == []  # no more retries
    assert FakeURLs.saved == []  # the link stays, without a preview


def test_task_does_not_retry_a_bad_address(monkeypatch, task_world):
    monkeypatch.setattr(tasks, "fetch_preview", lambda url: None)

    run_task(retries_so_far=0)

    assert task_world == []
    assert FakeURLs.saved == []


def test_task_saves_the_preview(monkeypatch, task_world):
    preview = {"title": "GitHub", "description": "Code", "favicon": None}
    monkeypatch.setattr(tasks, "fetch_preview", lambda url: preview)

    run_task(retries_so_far=0)

    assert task_world == []
    assert FakeURLs.saved == [(7, preview)]
