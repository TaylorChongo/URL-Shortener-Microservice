import httpx
import pytest
from fastapi.testclient import TestClient

from preview_service import main as preview_service

client = TestClient(preview_service.app)


def fake_website(monkeypatch, html: str, final_url: str = "https://example.com/blog") -> None:
    """Replace the real internet: every page the service visits answers with this HTML."""

    def fake_get(url, timeout, follow_redirects):
        return httpx.Response(200, text=html, request=httpx.Request("GET", final_url))

    monkeypatch.setattr(preview_service.httpx, "get", fake_get)


def test_reads_title_description_and_favicon(monkeypatch):
    fake_website(
        monkeypatch,
        """<html><head>
            <title>  My Blog  </title>
            <meta name="description" content="Notes about Python">
            <link rel="icon" href="/img/logo.png">
        </head></html>""",
    )

    response = client.get("/preview", params={"url": "https://example.com/blog"})

    assert response.status_code == 200
    assert response.json() == {
        "title": "My Blog",  # spaces removed
        "description": "Notes about Python",
        "favicon": "https://example.com/img/logo.png",  # relative path made complete
    }


def test_missing_fields_are_null_and_favicon_has_a_default(monkeypatch):
    fake_website(monkeypatch, "<html><head></head><body>Hello</body></html>")

    response = client.get("/preview", params={"url": "https://example.com/blog"})

    assert response.json() == {
        "title": None,
        "description": None,
        "favicon": "https://example.com/favicon.ico",
    }


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("too slow")])
def test_website_down_gives_502(monkeypatch, error):
    def broken_get(url, timeout, follow_redirects):
        raise error

    monkeypatch.setattr(preview_service.httpx, "get", broken_get)

    response = client.get("/preview", params={"url": "https://example.com"})

    assert response.status_code == 502


def test_website_error_page_gives_502(monkeypatch):
    def not_found(url, timeout, follow_redirects):
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr(preview_service.httpx, "get", not_found)

    response = client.get("/preview", params={"url": "https://example.com/missing"})

    assert response.status_code == 502


def test_not_a_web_address_gives_422():
    response = client.get("/preview", params={"url": "hello"})

    assert response.status_code == 422
