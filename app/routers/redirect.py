from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse

from app.dependencies import get_url_repository
from app.redirect_cache import cache_link, get_cached_link
from app.repositories import URLRepository
from app.routers.helpers import visitor_ip
from app.schemas import ErrorResponse
from app.tasks import queue_click

# ---------- /{short_code}: the public redirect ----------
# Registered last in main.py, so it never hides /docs, /health or /api/... addresses.

redirect_router = APIRouter(tags=["redirect"])


@redirect_router.get(
    "/{code}",
    response_class=RedirectResponse,
    status_code=status.HTTP_302_FOUND,
    summary="Redirect to the original URL",
    description=(
        "Public, no login. Looks up the short code (or custom alias) in the Redis cache first, then in "
        "the database (and caches it), queues the visit for the background worker to record, and "
        "redirects to the original URL. Open the short link in your browser's address bar to test it: "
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
    urls: URLRepository = Depends(get_url_repository),
) -> RedirectResponse:
    # 1. Redis first: only working links are in the cache, so a hit can redirect straight away
    cached = get_cached_link(code)

    if cached is not None:
        url_id = cached["id"]
        original_url = cached["original_url"]
    else:
        # 2. Not in the cache: ask the repository for a live link
        url = urls.active_urls(code)
        if url is None:
            if urls.expired_urls(code) is not None:
                raise HTTPException(status_code=status.HTTP_410_GONE, detail="This short link has expired")
            existing = urls.get_by_code(code)
            if existing is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Short URL not found")
            if not existing.is_active:
                raise HTTPException(status_code=status.HTTP_410_GONE, detail="This short link has been switched off")
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="This short link has expired")

        # 3. It works: save it in the cache for the next visits
        cache_link(code, url)
        url_id = url.id
        original_url = url.original_url

    # 4. Write-behind: the visit is queued for the worker, so the redirect never
    #    waits for the click row, the counter update or the IP location lookup
    queue_click(
        url_id,
        ip_address=visitor_ip(request),
        user_agent=request.headers.get("user-agent", ""),
        referrer=request.headers.get("referer"),
    )
    return RedirectResponse(url=original_url, status_code=status.HTTP_302_FOUND)
