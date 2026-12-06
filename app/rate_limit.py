from slowapi import Limiter
from slowapi.util import get_remote_address

from app.config import RATE_LIMIT_STORAGE_URL

# Counts requests per visitor address (the IP the app sees).
# Where the counts live:
#   - Docker: in Redis, so every worker and every api container shares one count per visitor.
#     (In memory, each worker would count on its own: 4 workers = 4x the allowed attempts.)
#   - Laptop and tests: in this process's memory ("memory://"), no Redis needed.
# If Redis goes down, the limiter falls back to memory counts instead of breaking login.
limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=RATE_LIMIT_STORAGE_URL,
    in_memory_fallback_enabled=True,
)
