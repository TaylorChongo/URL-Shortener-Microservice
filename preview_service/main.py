import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException
from pydantic import HttpUrl

app = FastAPI(title="URL Preview Service")

MAX_REDIRECTS = 5


class BlockedAddress(Exception):
    """The address points inside a private network: we must never visit it (SSRF)."""


def resolve(hostname: str) -> list[str]:
    """Every IP address a host name points to, e.g. "github.com" -> ["140.82.121.4"]."""
    answers = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    return [answer[4][0] for answer in answers]


def check_address_is_public(url: str) -> None:
    """Refuse web addresses that lead inside a private network (SSRF protection).

    We look at where the name REALLY points, so a public-looking name that
    points to 127.0.0.1 or 10.0.0.5 is refused too.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedAddress("Only http and https web addresses are allowed")

    for address in resolve(parts.hostname):
        ip = ipaddress.ip_address(address)
        if ip.version == 6 and ip.ipv4_mapped:
            ip = ip.ipv4_mapped  # "::ffff:127.0.0.1" is really 127.0.0.1
        if not ip.is_global:  # private, loopback, link-local, reserved, ...
            raise BlockedAddress("This address points inside a private network")


def fetch_page(url: str) -> httpx.Response:
    """Visit the page, following at most 5 redirects, and check every address on the way."""
    for _ in range(MAX_REDIRECTS + 1):
        check_address_is_public(url)
        response = httpx.get(url, timeout=5, follow_redirects=False)  # we follow redirects ourselves
        if not response.is_redirect:
            return response
        url = urljoin(url, response.headers["location"])  # where the redirect sends us, checked next round
    raise httpx.TooManyRedirects("Too many redirects", request=response.request)


@app.get("/preview")
def preview(url: HttpUrl) -> dict:
    """Visit the page and return its title, description and favicon."""
    # 1. visit the page
    try:
        response = fetch_page(str(url))
        response.raise_for_status()
    except BlockedAddress as error:
        raise HTTPException(status_code=422, detail=str(error))  # never retried: it can't ever work
    except (httpx.HTTPError, socket.gaierror):  # gaierror: the name doesn't exist
        raise HTTPException(status_code=502, detail="Could not fetch the page")

    # 2. read the HTML
    soup = BeautifulSoup(response.text, "html.parser")

    # 3. pick out the three things we want
    title = None
    if soup.title and soup.title.string:
        title = soup.title.string.strip()

    description = None
    meta = soup.find("meta", attrs={"name": "description"})
    if meta and meta.get("content"):
        description = meta["content"].strip()

    favicon_path = "/favicon.ico"  # most sites keep it here if the page doesn't say
    icon = soup.find("link", rel="icon")
    if icon and icon.get("href"):
        favicon_path = icon["href"]
    favicon = urljoin(str(response.url), favicon_path)  # "/favicon.ico" -> "https://site.com/favicon.ico"

    return {"title": title, "description": description, "favicon": favicon}
