import redis

from app.config import REDIS_URL

# One shared client for the whole app (like the engine in database.py).
# decode_responses=True gives back normal strings instead of bytes.
redis_client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
