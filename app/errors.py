import logging

from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"status_code": exc.status_code, "message": exc.detail},
        headers=exc.headers,
    )


def rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    # same error format as everywhere else; Retry-After = the longest wait, one full window (a minute)
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"status_code": 429, "message": f"Too many attempts ({exc.detail}): try again in a minute"},
        headers={"Retry-After": "60"},
    )


def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for error in exc.errors():
        # our own checks raise ValueError, which Pydantic shows as "Value error, <message>"
        message = error["msg"].removeprefix("Value error, ")
        errors.append({"field": error["loc"][-1], "message": message})

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"status_code": 422, "message": "Invalid input", "errors": errors},
    )


def redis_unavailable_handler(request: Request, exc: Exception) -> JSONResponse:
    # Redis is down or too slow: not a bug in our code, so 503 (try again later) instead of 500
    logger.error("Redis is unavailable: %s", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status_code": 503, "message": "Service temporarily unavailable, try again shortly"},
    )


def unexpected_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # the stack trace lands in the "exception" field of the JSON line
    logger.exception(
        "Unexpected error",
        extra={"path": request.url.path, "client_ip": request.client.host if request.client else None},
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"status_code": 500, "message": "Something went wrong on our side"},
    )
