from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse

from app.dependencies import get_shortener_service
from app.routers.helpers import visitor_ip
from app.schemas import ErrorResponse
from app.services import UrlShortenerService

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
