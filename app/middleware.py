import logging
import time

from fastapi import Request

logger = logging.getLogger(__name__)

# security events worth a closer look: rejected tokens and forbidden access (401/403),
# and visitors who hit the rate limit (429)
_SECURITY_STATUSES = {401, 403, 429}


async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000

    extra = {
        "method": request.method,
        "path": request.url.path,
        "status_code": response.status_code,
        "duration_ms": round(duration_ms, 1),
        "client_ip": request.client.host if request.client else None,
    }

    if response.status_code >= 500:
        logger.error("request failed", extra=extra)
    elif response.status_code in _SECURITY_STATUSES:
        logger.warning("security event: request refused", extra=extra)
    else:
        logger.info("request", extra=extra)

    return response
