from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import APP_ENV
from app.database import get_db
from app.redis_client import redis_client

health_router = APIRouter(tags=["health"])


@health_router.get(
    "/health",
    summary="Check that the service, the database and Redis are working",
    responses={503: {"description": "The database or Redis can't be reached"}},
)
def health(db: Session = Depends(get_db)):
    database = "ok"
    try:
        db.execute(text("SELECT 1"))  # the smallest possible query
    except Exception:
        database = "error"

    redis = "ok"
    try:
        redis_client.ping()  # Redis answers PONG
    except Exception:
        redis = "error"

    if database == "ok" and redis == "ok":
        return {"status": "ok", "env": APP_ENV, "database": database, "redis": redis}

    # 503 tells Docker, load balancers and monitoring tools that this service isn't ready
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "error", "env": APP_ENV, "database": database, "redis": redis},
    )
