from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query

from app.dependencies import get_current_user, get_url_repository, require_premium
from app.models import Click, User
from app.repositories import URLRepository
from app.routers.helpers import API_PREFIX, NOT_FOUND, NOT_LOGGED_IN, get_own_url_or_404, hide_ip
from app.schemas import (
    CityCount,
    CountryCount,
    DayClicks,
    ErrorResponse,
    IPAddressCount,
    LinkAnalyticsResponse,
    ReferrerCount,
    StatsResponse,
    TagCount,
    TopURL,
    UserAgentCount,
)

# how many rows each "clicks per ..." statistics list shows
TOP = 10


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


# ---------- /api/v1/urls/stats: totals for all your links ----------
# Its address starts with /api/v1/urls, like the routes in urls.py.
# main.py must include stats_router BEFORE urls_router: otherwise /urls/{short_code}
# is checked first and reads "stats" as a short code (-> 404 "URL not found").

stats_router = APIRouter(prefix=f"{API_PREFIX}/urls", tags=["urls"])


@stats_router.get(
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
            for row in urls.popular_urls(user_id, limit=5)
        ],
        clicks_last_7_days=[DayClicks(day=row.day, clicks=row.clicks) for row in urls.clicks_per_day(user_id, days=7)],
        urls_per_tag=[TagCount(tag=row.name, urls=row.urls) for row in urls.urls_per_tag(user_id)],
        detailed_analytics=detailed,
        **details,
    )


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
