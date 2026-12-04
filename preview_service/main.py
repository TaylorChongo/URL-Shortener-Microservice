from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException
from pydantic import HttpUrl

app = FastAPI(title="URL Preview Service")


@app.get("/preview")
def preview(url: HttpUrl) -> dict:
    """Visit the page and return its title, description and favicon."""
    # 1. visit the page
    try:
        response = httpx.get(str(url), timeout=5, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError:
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
