import ipaddress

from fastapi import HTTPException, Request, status
from sqlalchemy.exc import IntegrityError

from app.config import BASE_URL
from app.models import URL, User
from app.repositories import URLRepository
from app.schemas import ErrorResponse, URLResponse

API_PREFIX = "/api/v1"

# error answers shown in the Swagger docs, shared by several routes
NOT_LOGGED_IN = {401: {"model": ErrorResponse, "description": "You are not logged in"}}
NOT_FOUND = {404: {"model": ErrorResponse, "description": "No link with this short code belongs to you"}}
CONFLICT = {409: {"model": ErrorResponse, "description": "This custom alias is already used, or you already shortened this URL"}}
TIER_LIMIT = {403: {"model": ErrorResponse, "description": "Free accounts: at most 10 active links, and no custom alias"}}


def short_link(code: str) -> str:
    # short links live at the root of the site: http://127.0.0.1:8000/aB3xY9
    return f"{BASE_URL}/{code}"


def to_url_response(url: URL) -> URLResponse:
    alias_url = None
    if url.custom_alias is not None:
        alias_url = short_link(url.custom_alias)

    return URLResponse(
        id=url.id,
        short_code=url.short_code,
        short_url=short_link(url.short_code),
        original_url=url.original_url,
        custom_alias=url.custom_alias,
        alias_url=alias_url,
        title=url.title,
        description=url.description,
        favicon=url.favicon,
        tags=[tag.name for tag in url.tags],
        click_count=url.click_count,
        is_active=url.is_active,
        expires_at=url.expires_at,
        created_at=url.created_at,
    )


def raise_already_shortened(existing: URL) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"You already shortened this URL: {short_link(existing.short_code)}",
    )


def raise_conflict_from_database(error: IntegrityError) -> None:
    # the error text names the database rule that refused the save
    message = str(error.orig)
    if "uq_urls_user_id_original_url" in message:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="You already shortened this URL")
    if "ix_urls_custom_alias" in message:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This custom alias is already used")
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The request conflicts with existing data")


def hide_ip(ip_address) -> str:
    # The full IP stays in the database; stats only show part of it, to protect the visitor.
    # IPv4: 196.216.180.1 -> 196.216.180.xxx    IPv6: keep the first 4 groups only
    ip = ipaddress.ip_address(str(ip_address))
    if ip.version == 4:
        parts = str(ip).split(".")
        return ".".join(parts[:3]) + ".xxx"
    groups = ip.exploded.split(":")
    return ":".join(groups[:4]) + ":xxxx:xxxx:xxxx:xxxx"


def visitor_ip(request: Request) -> str:
    # the clicks.ip_address column only accepts real IP addresses,
    # so anything else (missing, or a name like "testclient") is saved as 0.0.0.0
    if request.client is None:
        return "0.0.0.0"
    try:
        ipaddress.ip_address(request.client.host)
    except ValueError:
        return "0.0.0.0"
    return request.client.host


def get_own_url_or_404(
    urls: URLRepository, user: User, short_code: str, for_update: bool = False
) -> URL:
    # Admins may reach any user's link. Everyone else only finds their own:
    # someone else's link looks exactly like a link that does not exist (404).
    if user.tier == "admin":
        url = urls.get_by_code(short_code, for_update=for_update)
    else:
        url = urls.get_for_user(user_id=user.id, code=short_code, for_update=for_update)
    if url is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="URL not found")
    return url
