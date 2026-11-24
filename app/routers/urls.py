from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError

from app.dependencies import get_current_user, get_shortener_service, get_tag_repository, get_url_repository
from app.models import Click, User
from app.repositories import TagRepository, URLRepository, clean_tag_names
from app.routers.helpers import (
    API_PREFIX,
    CONFLICT,
    NOT_FOUND,
    NOT_LOGGED_IN,
    TIER_LIMIT,
    get_own_url_or_404,
    hide_ip,
    raise_already_shortened,
    raise_conflict_from_database,
    to_url_response,
)
from app.schemas import (
    CityCount,
    CountryCount,
    DayClicks,
    ErrorResponse,
    IPAddressCount,
    ReferrerCount,
    ShortenRequest,
    StatsResponse,
    TagCount,
    TopURL,
    URLResponse,
    URLUpdate,
    UserAgentCount,
    ValidationErrorResponse,
)
from app.services import (
    AliasTakenError,
    DuplicateURLError,
    TierLimitError,
    UrlShortenerService,
    alias_is_available,
    check_can_add_active_link,
    check_can_use_alias,
    is_live,
)

# how many rows each "clicks per ..." statistics list shows
TOP = 10

# ---------- /api/v1/urls ----------

urls_router = APIRouter(prefix=f"{API_PREFIX}/urls", tags=["urls"])


@urls_router.post(
    "",
    response_model=URLResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a short URL",
    description=(
        "Login required. Send a long URL and get back a unique 6-character short code and a "
        "ready-to-share short link. Optional: tags, a custom alias, a title, a description, a favicon "
        "and an expiry date. The link belongs to you. Free accounts can have at most 10 active links "
        "and cannot use a custom alias."
    ),
    responses={
        **NOT_LOGGED_IN,
        **TIER_LIMIT,
        **CONFLICT,
        422: {"model": ValidationErrorResponse, "description": "One of the fields is not valid"},
    },
)
def create_short_url(
    body: ShortenRequest,
    current_user: User = Depends(get_current_user),
    service: UrlShortenerService = Depends(get_shortener_service),
) -> URLResponse:
    details = body.model_dump(include={"custom_alias", "title", "description", "favicon", "expires_at"})
    try:
        url = service.shorten(
            user=current_user, original_url=str(body.url), tag_names=body.tags, details=details
        )
    except DuplicateURLError as error:
        raise_already_shortened(error.existing)
    except TierLimitError as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(error))
    except AliasTakenError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This custom alias is already used")
    except IntegrityError as error:
        # two requests at the same moment: the database rule refused the second one
        raise_conflict_from_database(error)
    return to_url_response(url)


@urls_router.get(
    "",
    response_model=list[URLResponse],
    summary="List your URLs",
    description=(
        "Login required. Returns only your own links, newest first, one page at a time. "
        "Add ?tag=books to list only the links with that tag."
    ),
    responses={**NOT_LOGGED_IN},
)
def list_urls(
    limit: int = Query(default=20, ge=1, le=100, description="How many links per page"),
    offset: int = Query(default=0, ge=0, description="How many links to skip"),
    tag: str | None = Query(default=None, min_length=1, max_length=50, description="Only links with this tag"),
    current_user: User = Depends(get_current_user),
    urls: URLRepository = Depends(get_url_repository),
) -> list[URLResponse]:
    tag_name = None
    if tag is not None:
        # tidy it like saved tags are tidied: " Books " -> "books"
        tag_name = tag.strip().lower()
    page = urls.list_for_user(user_id=current_user.id, limit=limit, offset=offset, tag=tag_name)
    return [to_url_response(url) for url in page]


def visitor_lists(urls: URLRepository, user_id: int | None = None, url_id: int | None = None) -> dict:
    # The 5 "top 10 visitors by ..." lists, for all of a user's links (user_id) or for one link (url_id)
    return {
        "clicks_per_ip_address": [
            IPAddressCount(ip_address=hide_ip(row.value), clicks=row.clicks)
            for row in urls.clicks_grouped_by(user_id, Click.ip_address, limit=TOP, url_id=url_id)
        ],
        "clicks_per_user_agent": [
            UserAgentCount(user_agent=row.value or "Unknown", clicks=row.clicks)
            for row in urls.clicks_grouped_by(user_id, Click.user_agent, limit=TOP, url_id=url_id)
        ],
        "clicks_per_country": [
            CountryCount(country=row.value or "Unknown", clicks=row.clicks)
            for row in urls.clicks_grouped_by(user_id, Click.country, limit=TOP, url_id=url_id)
        ],
        "clicks_per_city": [
            CityCount(city=row.city or "Unknown", country=row.country or "Unknown", clicks=row.clicks)
            for row in urls.clicks_per_city(user_id, limit=TOP, url_id=url_id)
        ],
        "clicks_per_referrer": [
            ReferrerCount(referrer=row.value or "Direct", clicks=row.clicks)
            for row in urls.clicks_grouped_by(user_id, Click.referrer, limit=TOP, url_id=url_id)
        ],
    }


# /stats must be declared before /{short_code}, or "stats" would be read as a short code
@urls_router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Statistics about your URLs",
    description=(
        "Login required. Totals across all your links: how many links and clicks you have, "
        "your 5 most clicked links, clicks per day for the last 7 days and how many links use each tag. "
        "Premium and admin accounts also get the top 10 visitors' IP addresses (partly hidden), "
        "user agents, countries, cities and referrers; for free accounts these are null."
    ),
    responses={**NOT_LOGGED_IN},
)
def get_stats(
    current_user: User = Depends(get_current_user),
    urls: URLRepository = Depends(get_url_repository),
) -> StatsResponse:
    user_id = current_user.id
    detailed = current_user.tier != "free"

    details = {}
    if detailed:
        details = visitor_lists(urls, user_id=user_id)

    return StatsResponse(
        total_urls=urls.count_urls(user_id),
        total_clicks=urls.count_clicks(user_id),
        top_urls=[
            TopURL(short_code=row.short_code, original_url=row.original_url, clicks=row.clicks)
            for row in urls.top_urls(user_id, limit=5)
        ],
        clicks_last_7_days=[DayClicks(day=row.day, clicks=row.clicks) for row in urls.clicks_per_day(user_id, days=7)],
        urls_per_tag=[TagCount(tag=row.name, urls=row.urls) for row in urls.urls_per_tag(user_id)],
        detailed_analytics=detailed,
        **details,
    )


@urls_router.get(
    "/{short_code}",
    response_model=URLResponse,
    summary="Get one of your URLs",
    description="Login required. Use the link's short code (or its custom alias). Returns 404 if it does not exist or is not yours.",
    responses={**NOT_LOGGED_IN, **NOT_FOUND},
)
def get_url(
    short_code: str,
    current_user: User = Depends(get_current_user),
    urls: URLRepository = Depends(get_url_repository),
) -> URLResponse:
    url = get_own_url_or_404(urls, current_user, short_code)
    return to_url_response(url)


# The same function answers both PUT (what the spec asks for) and PATCH:
# in both cases only the fields you send are changed.
@urls_router.put(
    "/{short_code}",
    response_model=URLResponse,
    summary="Update one of your URLs",
    description=(
        "Login required. Send only what you want to change. Leave a field out to keep it. "
        "Send null to clear an optional field (custom_alias, title, description, favicon, expires_at). "
        "Send is_active false to switch the link off. "
        "If nothing you sent differs from the current values, the answer is 400. "
        "PUT and PATCH behave the same."
    ),
    responses={
        400: {"model": ErrorResponse, "description": "Nothing was sent, or nothing would change"},
        **NOT_LOGGED_IN,
        **TIER_LIMIT,
        **NOT_FOUND,
        **CONFLICT,
    },
)
@urls_router.patch(
    "/{short_code}",
    response_model=URLResponse,
    summary="Update one of your URLs (same as PUT)",
    responses={
        400: {"model": ErrorResponse, "description": "Nothing was sent, or nothing would change"},
        **NOT_LOGGED_IN,
        **TIER_LIMIT,
        **NOT_FOUND,
        **CONFLICT,
    },
)
def update_url(
    short_code: str,
    body: URLUpdate,
    current_user: User = Depends(get_current_user),
    urls: URLRepository = Depends(get_url_repository),
    tags: TagRepository = Depends(get_tag_repository),
) -> URLResponse:
    url = get_own_url_or_404(urls, current_user, short_code)

    if not body.model_fields_set:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Send at least one field to update")

    # only the fields the user actually sent (exclude_unset), e.g. {"title": "New", "expires_at": None}
    sent = body.model_dump(exclude_unset=True, exclude={"url", "tags"})
    if "url" in body.model_fields_set:
        sent["original_url"] = str(body.url)

    # keep only the fields whose value really differs from what is stored now
    changes = {}
    for field_name, value in sent.items():
        if getattr(url, field_name) != value:
            changes[field_name] = value

    # tags: compare the tidied names, in any order
    tags_changed = False
    if "tags" in body.model_fields_set:
        current_names = sorted(tag.name for tag in url.tags)
        tags_changed = sorted(clean_tag_names(body.tags)) != current_names

    if not changes and not tags_changed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nothing to update: the values you sent are the same as the current ones",
        )

    # tier rules: setting an alias is premium-only (removing one, with null, is always allowed),
    # and a link that comes back to life (switched on again, or expiry removed/extended) counts
    # towards the free limit of active links
    new_alias = changes.get("custom_alias")
    live_now = is_live(url.is_active, url.expires_at)
    live_after = is_live(changes.get("is_active", url.is_active), changes.get("expires_at", url.expires_at))
    try:
        if new_alias is not None:
            check_can_use_alias(current_user)
        if not live_now and live_after:
            check_can_add_active_link(urls, current_user)
    except TierLimitError as error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(error))

    if new_alias is not None and not alias_is_available(urls, new_alias):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This custom alias is already used")

    new_tags = None
    if tags_changed:
        new_tags = tags.get_or_create(body.tags)

    if "original_url" in changes:
        existing = urls.get_user_link_for_url(url.user_id, changes["original_url"])
        if existing is not None:
            raise_already_shortened(existing)

    try:
        url = urls.update(url, changes=changes, tags=new_tags)
    except IntegrityError as error:
        # two requests at the same moment: the database rule refused the second one
        raise_conflict_from_database(error)
    return to_url_response(url)


@urls_router.delete(
    "/{short_code}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Switch off (or delete) one of your URLs",
    description=(
        "Login required. By default the link is switched off (is_active becomes false): it stops "
        "redirecting (410) but keeps its history, and can be switched back on with PUT/PATCH. "
        "Add ?permanent=true to delete it for good, together with its clicks."
    ),
    responses={
        400: {"model": ErrorResponse, "description": "The link is already switched off"},
        **NOT_LOGGED_IN,
        **NOT_FOUND,
    },
)
def delete_url(
    short_code: str,
    permanent: bool = Query(default=False, description="true deletes the link and its clicks for good"),
    current_user: User = Depends(get_current_user),
    urls: URLRepository = Depends(get_url_repository),
) -> Response:
    url = get_own_url_or_404(urls, current_user, short_code)

    if permanent:
        urls.delete(url)
    elif not url.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This link is already switched off")
    else:
        urls.update(url, changes={"is_active": False}, tags=None)

    return Response(status_code=status.HTTP_204_NO_CONTENT)
