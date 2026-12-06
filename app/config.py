from decouple import Csv, config

APP_ENV = config("APP_ENV", default="development")
DEBUG = config("DEBUG", default=False, cast=bool)
BASE_URL = config("BASE_URL", default="http://127.0.0.1:8000")
DATABASE_URL = config("DATABASE_URL")
# the default is for running on the laptop; Docker sets redis://redis:6379/0
REDIS_URL = config("REDIS_URL", default="redis://127.0.0.1:6380/0")
# Celery: the same Redis server carries the task queue. Database 0 is the app's
# (cache, logout list), database 1 carries task messages, database 2 task results.
CELERY_BROKER_URL = config("CELERY_BROKER_URL", default="redis://127.0.0.1:6380/1")
CELERY_RESULT_BACKEND = config("CELERY_RESULT_BACKEND", default="redis://127.0.0.1:6380/2")
# how long a short link stays in the Redis redirect cache (at most; less if the link expires sooner)
REDIRECT_CACHE_SECONDS = config("REDIRECT_CACHE_SECONDS", default=3600, cast=int)
GEOIP_DATABASE_PATH = config("GEOIP_DATABASE_PATH", default="data/dbip-city-lite.mmdb")
# where the URL preview service lives. The default is for running on the laptop;
# Docker sets http://preview:8000 ("preview" = the service name in docker-compose.yml)
PREVIEW_SERVICE_URL = config("PREVIEW_SERVICE_URL", default="http://127.0.0.1:8001")
# CORS: the websites (frontends) whose browser code may call this API, comma separated.
# The defaults are the usual React dev servers (Create React App: 3000, Vite: 5173).
CORS_ORIGINS = config("CORS_ORIGINS", default="http://localhost:3000,http://localhost:5173", cast=Csv())

# JWT: no default for the secret on purpose, the app refuses to start without one
JWT_SECRET_KEY = config("JWT_SECRET_KEY")
ACCESS_TOKEN_MINUTES = config("ACCESS_TOKEN_MINUTES", default=30, cast=int)
REFRESH_TOKEN_DAYS = config("REFRESH_TOKEN_DAYS", default=7, cast=int)

# how many login and registration attempts one address may make, e.g. "5/minute"
LOGIN_RATE_LIMIT = config("LOGIN_RATE_LIMIT", default="5/minute")
# where the rate limiter keeps its counts: "memory://" (one process) or a Redis address (shared).
# Docker sets redis://redis:6379/0; the default keeps tests and the laptop free of Redis.
RATE_LIMIT_STORAGE_URL = config("RATE_LIMIT_STORAGE_URL", default="memory://")
