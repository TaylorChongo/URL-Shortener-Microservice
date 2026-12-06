import httpx
import pytest
from fastapi.testclient import TestClient

from preview_service import main as preview_service

client = TestClient(preview_service.app)

PUBLIC_IP = "93.184.215.14"


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """Replace the real DNS: every name points to a public address, unless a test says otherwise."""
    addresses = {}
    monkeypatch.setattr(preview_service, "resolve", lambda hostname: [addresses.get(hostname, PUBLIC_IP)])
    return addresses


def fake_website(monkeypatch, html: str) -> None:
    """Replace the real internet: every page the service visits answers with this HTML."""

    def fake_get(url, timeout, follow_redirects):
        return httpx.Response(200, text=html, request=httpx.Request("GET", url))

    monkeypatch.setattr(preview_service.httpx, "get", fake_get)


def fake_redirect_then_page(monkeypatch, redirect_to: str, html: str = "<title>Final</title>") -> list:
    """The first page redirects to redirect_to; the next one answers with html. Returns the visited URLs."""
    visited = []

    def fake_get(url, timeout, follow_redirects):
        visited.append(url)
        if len(visited) == 1:
            return httpx.Response(302, headers={"location": redirect_to}, request=httpx.Request("GET", url))
        return httpx.Response(200, text=html, request=httpx.Request("GET", url))

    monkeypatch.setattr(preview_service.httpx, "get", fake_get)
    return visited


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


# ---------- SSRF protection: never visit addresses inside a private network ----------


@pytest.mark.parametrize("private_ip", ["127.0.0.1", "10.0.0.5", "172.18.0.3", "169.254.169.254", "::1", "::ffff:127.0.0.1"])
def test_name_pointing_to_a_private_address_is_refused(monkeypatch, fake_dns, private_ip):
    fake_dns["sneaky.example"] = private_ip
    visited = fake_redirect_then_page(monkeypatch, "https://example.com")

    response = client.get("/preview", params={"url": "https://sneaky.example/"})

    assert response.status_code == 422
    assert visited == []  # refused BEFORE any request was sent


def test_redirect_to_a_private_address_is_refused(monkeypatch, fake_dns):
    fake_dns["internal.example"] = "10.0.0.5"
    visited = fake_redirect_then_page(monkeypatch, "http://internal.example/admin")

    response = client.get("/preview", params={"url": "https://example.com/"})

    assert response.status_code == 422
    assert visited == ["https://example.com/"]  # the public page only, never the internal one


def test_redirect_to_another_scheme_is_refused(monkeypatch):
    fake_redirect_then_page(monkeypatch, "file:///etc/passwd")

    response = client.get("/preview", params={"url": "https://example.com/"})

    assert response.status_code == 422


def test_redirect_to_a_public_address_is_followed(monkeypatch):
    visited = fake_redirect_then_page(
        monkeypatch, "/new-home", html='<title>Moved</title><link rel="icon" href="icon.png">'
    )

    response = client.get("/preview", params={"url": "https://example.com/old"})

    assert visited == ["https://example.com/old", "https://example.com/new-home"]
    assert response.json()["title"] == "Moved"
    assert response.json()["favicon"] == "https://example.com/icon.png"  # relative to the FINAL page


def test_too_many_redirects_gives_502(monkeypatch):
    def always_redirect(url, timeout, follow_redirects):
        return httpx.Response(302, headers={"location": url + "x"}, request=httpx.Request("GET", url))

    monkeypatch.setattr(preview_service.httpx, "get", always_redirect)

    response = client.get("/preview", params={"url": "https://example.com/"})

    assert response.status_code == 502
