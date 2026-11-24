from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse

from app.dependencies import (
    get_shortener_service,
    get_url_repository,
    get_user_repository,
    require_admin,
    require_premium,
)
from app.models import User
from app.repositories import URLRepository, UserRepository
from app.routers.helpers import API_PREFIX, NOT_FOUND, NOT_LOGGED_IN, get_own_url_or_404, visitor_ip
from app.routers.urls import visitor_lists  # moves to routers/stats.py in the next step
from app.schemas import AdminUserUpdate, DayClicks, ErrorResponse, LinkAnalyticsResponse, UserRead
from app.services import UrlShortenerService

# ---------- /api/v1/analytics (premium and admin only) ----------

analytics_router = APIRouter(prefix=f"{API_PREFIX}/analytics", tags=["analytics"])


@analytics_router.get(
    "/{short_code}",
    response_model=LinkAnalyticsResponse,
    summary="Detailed analytics for one of your links (Premium)",
    description=(
        "Premium and admin accounts only. Use the link's short code (or alias). Visits per day "
        "(oldest first, days with no visits included as 0) and the top 10 countries, cities, "
        "referrers, user agents and IP addresses (partly hidden). "
        "Locally, country and city are 'Unknown': Docker's private address has no location."
    ),
    responses={
        **NOT_LOGGED_IN,
        403: {"model": ErrorResponse, "description": "Detailed analytics are a Premium feature"},
        **NOT_FOUND,
    },
)
def link_analytics(
    short_code: str,
    days: int = Query(default=30, ge=1, le=365, description="How many days of visits per day to show"),
    current_user: User = Depends(require_premium),
    urls: URLRepository = Depends(get_url_repository),
) -> LinkAnalyticsResponse:
    url = get_own_url_or_404(urls, current_user, short_code)

    # one entry for every day of the period, so a chart has no gaps
    counts_by_day = {}
    for row in urls.clicks_per_day(None, days=days, url_id=url.id):
        counts_by_day[row.day] = row.clicks
    today = datetime.now(timezone.utc).date()
    clicks_per_day = []
    for days_ago in range(days - 1, -1, -1):
        day = today - timedelta(days=days_ago)
        clicks_per_day.append(DayClicks(day=day, clicks=counts_by_day.get(day, 0)))

    return LinkAnalyticsResponse(
        short_code=url.short_code,
        original_url=url.original_url,
        total_clicks=url.click_count,
        days=days,
        clicks_per_day=clicks_per_day,
        **visitor_lists(urls, url_id=url.id),
    )


# ---------- /api/v1/admin (admins only) ----------
# Every route in this router goes through require_admin first: not an admin -> 403.

admin_router = APIRouter(prefix=f"{API_PREFIX}/admin", tags=["admin"])
ADMINS_ONLY = {403: {"model": ErrorResponse, "description": "You are not an admin"}}


@admin_router.get(
    "/users",
    response_model=list[UserRead],
    summary="List all users (admins only)",
    responses={**NOT_LOGGED_IN, **ADMINS_ONLY},
)
def list_users(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    admin: User = Depends(require_admin),
    users: UserRepository = Depends(get_user_repository),
) -> list[UserRead]:
    return users.list_all(limit=limit, offset=offset)


@admin_router.patch(
    "/users/{user_id}",
    response_model=UserRead,
    summary="Change a user's tier or switch their account on/off (admins only)",
    description=(
        "Send tier (free, premium or admin) and/or is_active. is_premium follows the tier automatically. "
        "An admin cannot demote or disable their own account, so the system always keeps an admin."
    ),
    responses={
        400: {"model": ErrorResponse, "description": "Nothing to change, or you tried to demote/disable yourself"},
        **NOT_LOGGED_IN,
        **ADMINS_ONLY,
        404: {"model": ErrorResponse, "description": "No user with this id"},
    },
)
def update_user(
    user_id: int,
    body: AdminUserUpdate,
    admin: User = Depends(require_admin),
    users: UserRepository = Depends(get_user_repository),
) -> UserRead:
    user = users.get_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not body.model_fields_set:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Send tier and/or is_active")

    # keep only the values that really differ from what is stored now
    changes = {}
    for field_name, value in body.model_dump(exclude_unset=True).items():
        if getattr(user, field_name) != value:
            changes[field_name] = value
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nothing to update: the values you sent are the same as the current ones",
        )

    if user.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot change your own tier or disable your own account",
        )

    return users.update(user, changes)


# ---------- /{short_code}: the public redirect ----------
# Registered last in main.py, so it never hides /docs, /health or /api/... addresses.

redirect_router = APIRouter(tags=["redirect"])


@redirect_router.get(
    "/{code}",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
    summary="Redirect to the original URL",
    description=(
        "Public, no login. Looks up the short code (or custom alias), records the visit and redirects "
        "to the original URL. Open the short link in your browser's address bar to test it: "
        "Swagger's 'Try it out' cannot follow redirects to other websites."
    ),
    responses={
        302: {"description": "Redirects to the original URL"},
        404: {"model": ErrorResponse, "description": "No URL was found for this short code"},
        410: {"model": ErrorResponse, "description": "The link was switched off or has expired"},
    },
)
def redirect_to_url(
    code: str,
    request: Request,
    service: UrlShortenerService = Depends(get_shortener_service),
) -> RedirectResponse:
    url = service.find(code)
    if url is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")
    if not url.is_active:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="This short link has been switched off")
    if url.expires_at is not None and url.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="This short link has expired")

    service.record_visit(
        url,
        ip_address=visitor_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        referrer=request.headers.get("referer"),
    )
    return RedirectResponse(url=url.original_url, status_code=status.HTTP_302_FOUND)
