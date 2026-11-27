import logging

import redis
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from slowapi.errors import RateLimitExceeded
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import DEBUG
from app.errors import (
    http_exception_handler,
    rate_limit_handler,
    redis_unavailable_handler,
    unexpected_exception_handler,
    validation_exception_handler,
)
from app.middleware import log_requests
from app.rate_limit import limiter
from app.routers.admin import admin_router
from app.routers.auth import auth_router
from app.routers.health import health_router
from app.routers.redirect import redirect_router
from app.routers.stats import analytics_router, stats_router
from app.routers.urls import urls_router


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("uvicorn.access").disabled = True
    
    app = FastAPI(
        title="URL Shortener",
        description="Turn long URLs into short codes, and redirect short codes back to the original URL.",
        version="1.0.0",
        debug=DEBUG,
    )
    app.add_middleware(BaseHTTPMiddleware, dispatch=log_requests)

    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(RateLimitExceeded, rate_limit_handler)
    app.add_exception_handler(redis.exceptions.ConnectionError, redis_unavailable_handler)  # Redis is down
    app.add_exception_handler(redis.exceptions.TimeoutError, redis_unavailable_handler)  # Redis is too slow
    app.add_exception_handler(Exception, unexpected_exception_handler)

    # slowapi looks for the limiter here
    app.state.limiter = limiter

    app.include_router(health_router)
    app.include_router(auth_router)
    # stats_router before urls_router: "/urls/stats" must be checked before "/urls/{short_code}"
    app.include_router(stats_router)
    app.include_router(urls_router)
    app.include_router(analytics_router)
    app.include_router(admin_router)
    # the redirect (/{code}) catches any single-word address, so it must come last,
    # after /health and the /api/v1 routes (/docs and /openapi.json are added by FastAPI first)
    app.include_router(redirect_router)

    return app


app = create_app()
