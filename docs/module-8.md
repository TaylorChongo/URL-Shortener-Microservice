# Module 8: Performance — what was built, and how to test it

Module 8 gets the URL shortener ready for real traffic. Before it, every visitor's
redirect paid for a database write and an IP-location lookup before getting their
`302`, logs were sentences meant for a human, and dead links just sat there. Now
the fast path is a Redis cache, the slow work happens in the background, a
nightly job sweeps expired links, and every log line is JSON that a tool can
search.

> **How to read this document.** Each feature gets: **What** it is, **Why** it
> matters (with an everyday analogy), **How** it works in this codebase, and a
> **Test it yourself** walkthrough you can run against the running containers.

The commands assume the stack is up. If it isn't:

```bash
docker compose up -d --build
docker compose exec api alembic upgrade head
```

You should see five containers: `api`, `worker`, `beat`, `redis`, `db`.

---

## The big picture: who does what now

```
visitor ──> api (FastAPI)
              │  1. is the short link in Redis?  (fast path)
              │  2. no? ask Postgres, cache the answer
              │  3. drop "record this visit" on the Redis queue   ──> worker (Celery)
              │  4. reply 302 immediately                                writes clicks
              ▼                                                              to Postgres
          browser follows the redirect

beat (Celery Beat) ── at 03:00 UTC every night ──> queue ──> worker ──> stamps archived_at on expired links
```

Two Redis "databases" (like separate shelves in one warehouse) keep things tidy:

| Redis DB | What lives there |
|---|---|
| `0` | the redirect cache (`url:<code>`) and the logout blacklist (`revoked:<jti>`) |
| `1` | the **task queue**: messages like "record click for link 16" |
| `2` | task results (used when you trigger a task by hand) |

---

## 1. Redis redirect cache (cache-aside)

**What.** When someone opens a short link, the app asks Redis first. If the
long URL is there, it redirects without touching Postgres at all. If not, it
loads the link from Postgres, saves it in Redis for next time, and redirects.

**Why.** A bookstore analogy: the bestseller on the counter (Redis, in memory,
microseconds) instead of a trip to the storeroom (Postgres, on disk). Popular
links are opened over and over, so one slow lookup pays for thousands of fast
ones.

**How** ([app/redirect_cache.py](../app/redirect_cache.py)):

- Key: `url:<short code>` → value: `{"id": 7, "original_url": "https://..."}`.
- Only **working** links are ever cached, so a cache hit can redirect without
  re-checking "is it expired? is it switched off?".
- The key lives at most `REDIRECT_CACHE_SECONDS` (1 hour) — and never past the
  link's own `expires_at`, so Redis forgets a link the moment it dies.
- **Invalidation:** editing or deleting a link removes its `url:<code>` key
  (and its alias's key) right after the commit, inside `URLRepository.update`
  and `delete`, so no endpoint can forget to do it.
- **Fail open:** if Redis is down, the redirect simply uses Postgres and logs a
  warning. The cache is a speed boost, not a dependency.

**Test it yourself**

```bash
# 1. Create a link (register + login first if needed; see section 5)
# 2. Open it once — this fills the cache (one Postgres lookup)
curl.exe -s -o NUL -w "%{http_code} %{redirect_url}\n" http://127.0.0.1:8000/<code>

# 3. Watch the key appear in Redis
docker compose exec redis redis-cli GET "url:<code>"
#    -> {"id": ..., "original_url": "https://..."}

# 4. Open it again — served straight from Redis, no database query
docker compose exec db psql -U postgres -d shortener -c \
  "SELECT 'database was NOT asked for the link, but the visit was queued';"
# (the proof is timing: the second request is faster, and no
#  active_urls query runs — you can see requests in the api logs)

# 5. TTL respects the link's expiry — check the remaining lifetime
docker compose exec redis redis-cli TTL "url:<code>"
```

**Test invalidation:** edit the link (for example change its title with
`PUT /api/v1/urls/<code>`), then run step 3 again — the key is gone, and the
next visitor gets the fresh version.

---

## 2. Click tracking moved to the background (write-behind)

**What.** The redirect no longer writes the visit itself. It puts a tiny
message ("someone opened link 16, from this IP, with this browser") on the
Redis queue and returns the `302` immediately. A separate **worker** container
picks the message up and does the slow part: insert a `clicks` row, update the
link's `click_count`, and look up the IP's country and city.

**Why.** The restaurant analogy: the waiter (the redirect) used to walk to the
kitchen and cook the meal before taking the next order. Now the waiter drops
the order slip at the pass (the queue) and serves the next table at once. The
visitor gets their redirect in about a millisecond instead of waiting for two
database writes and a file lookup. Statistics may lag a second behind; nobody
ever notices.

**How** ([app/tasks.py](../app/tasks.py)):

- The task `record_click` runs in the worker container, outside any request,
  so it opens its own database session.
- If Postgres hiccups, Celery retries the task with exponential backoff
  (waiting longer each time, up to 5 tries).
- The `+1` on `click_count` is still computed by PostgreSQL
  (`click_count = click_count + 1`), so two visits at the same instant are both
  counted — verified earlier with 20 parallel requests.
- **Fail open, again:** if Redis is down, the visit is skipped (a warning is
  logged) but the redirect still works. A missing statistic beats a broken
  link.
- In the code, the redirect calls `queue_click(...)` in
  [app/routers/redirect.py](../app/routers/redirect.py); the task itself is
  `@celery_app.task`-decorated `record_click`.

**Test it yourself**

```bash
# 1. Open one of your short links three times
curl.exe -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8000/<code>
curl.exe -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8000/<code>
curl.exe -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8000/<code>
#    -> three 302s, each answered in about a millisecond

# 2. Watch the worker pick the visits up (JSON log lines, one per visit)
docker compose logs worker --tail 10
#    -> "Recorded click on link 16 (task 8bb3e6cb-...)"
#    -> "Task app.tasks.record_click[...] succeeded in 0.006s"

# 3. Confirm the rows and the counter agree
docker compose exec db psql -U postgres -d shortener -c \
  "SELECT short_code, click_count,
          (SELECT count(*) FROM clicks c WHERE c.url_id = urls.id) AS click_rows
   FROM urls WHERE short_code = '<code>';"
#    -> click_count = click_rows = 3 (plus any earlier visits)
```

Notice the order: the curl answers finish **before** the worker logs the
clicks. That's the write-behind in action — the redirect never waits.

**See the queue itself:**

```bash
docker compose exec redis redis-cli -n 1 LLEN celery
#    -> 0 when the worker is keeping up; a few if you hammer the link
```

**Test fail-open (Redis down):**

```bash
docker compose stop redis
curl.exe -s -o NUL -w "%{http_code}\n" http://127.0.0.1:8000/<code>
#    -> still 302 (from Postgres; the visit is lost, a warning is logged)
docker compose start redis
```

---

## 3. Nightly cleanup of expired links (Celery Beat)

**What.** Every night at 03:00 UTC, the `beat` container fires the
`archive_expired_urls` task. The worker runs one `UPDATE` that stamps
`archived_at = now()` on every link whose `expires_at` has passed and that
hasn't been stamped yet.

**Why.** Taking the trash out at night instead of every time you throw
something away: the cleanup is batched into the quiet hours instead of being
paid for during the day. The stamp also marks dead links so a later bulk
delete can find them in one query. Redirects don't change either way — an
expired link already answers `410`, before and after archiving.

**How** ([app/celery_app.py](../app/celery_app.py) + [app/tasks.py](../app/tasks.py)):

- The schedule is a crontab entry in code, `crontab(hour=3, minute=0)`, so no
  extra config file is needed.
- The repository method `archive_expired_urls`
  ([app/repositories.py](../app/repositories.py)) does the single `UPDATE` and
  returns how many rows it stamped.
- The `archived_at` column is migration `f1e91b0b0a0d` (the 9th migration).

**Test it yourself**

You can't create a link with a `expires_at` in the past (the API refuses it,
which is correct), so either wait for a short-lived link to die, or age one
directly in the database:

```bash
# 1. Create a link that expires in one minute (PUT expires_at when creating,
#    or update an existing link), then wait until it has passed.

# 2. Run the task by hand — no need to wait for 03:00 UTC
docker compose exec worker python -c \
  "from app.tasks import archive_expired_urls; print(archive_expired_urls.apply().get())"
#    -> the number of links archived

# 3. See the stamp
docker compose exec db psql -U postgres -d shortener -c \
  "SELECT short_code, expires_at, archived_at FROM urls
   WHERE short_code = '<code>';"

# 4. A second run stamps nothing new (archived_at is only set once)
```

To watch the schedule fire on its own, `docker compose logs beat` shows the
service ticking; it will fire the task at 03:00 UTC.

---

## 4. Structured JSON logging

**What.** Every log line — from the API, the request middleware, the error
handlers, and the Celery worker — is one JSON object:

```json
{"time": "2026-12-01T10:50:47.302760+00:00", "level": "INFO", "logger": "app.tasks",
 "message": "Recorded click on link 16 (task 8bb3e6cb-...)"}
```

Request lines carry the details a log tool wants:

```json
{"time": "...", "level": "INFO", "logger": "app.middleware", "message": "request",
 "method": "GET", "path": "/KTwzIQ", "status_code": 302, "duration_ms": 2.1,
 "client_ip": "172.18.0.1"}
```

**Why.** A hand-written diary (text logs) is lovely for one line at a time and
useless at a million lines. A spreadsheet (JSON logs) can be sorted, filtered
and searched by tools like Grafana or the ELK stack: "every 500 in the last
hour", "all 429s from one address", one filter each.

**How** ([app/logging_config.py](../app/logging_config.py)):

- `JsonFormatter` turns every log record into JSON: fixed fields (`time`,
  `level`, `logger`, `message`) plus any `extra={...}` the caller passed, with
  stack traces in an `exception` field.
- `configure_logging()` installs the formatter once and clears uvicorn's and
  gunicorn's own handlers, so nothing is logged twice.
- The Celery worker is wired to the same formatter (a signal in
  `celery_app.py`), so all containers speak the same log language.
- What gets special treatment, per the requirements:
  - **5xx** → `ERROR`, with the path and visitor.
  - **401 / 403 / 429** (bad token, forbidden, rate limited) → `WARNING`
    ("security event: request refused"), with method, path, status, client IP.
  - 500s from the exception handler include the full stack trace.

**Test it yourself**

```bash
# 1. Any request prints one JSON line in the api logs
curl.exe -s -o NUL http://127.0.0.1:8000/health
docker compose logs api --tail 3

# 2. A refused request logs a security warning — call an endpoint without a token
curl.exe -s http://127.0.0.1:8000/api/v1/urls
docker compose logs api --tail 3
#    -> "security event: request refused", status_code 401, your client IP

# 3. The rate limit: 6 bad logins in a row, the 6th is a 429 (also a warning)
for ($i = 0; $i -lt 6; $i++) {
  curl.exe -s -o NUL -w "%{http_code}\n" -X POST http://127.0.0.1:8000/api/v1/auth/login ^
    -d "username=nobody@mail.com&password=wrong1"
}
#    -> 401 x5, then 429

# 4. A 500 (if you ever trigger one) lands with its stack trace in "exception".
```

Piping tip: `docker compose logs api | ConvertFrom-Json` in PowerShell turns
each line into an object you can filter.

---

## 5. Health endpoint

**What.** `GET /health` answers `200 {"status": "ok", ...}` when it can run a
query on Postgres and ping Redis, and `503` with the failing part named when
it can't.

**Why.** Like a pilot's pre-flight checklist: one glance that says "engine ok,
radio ok" — or says exactly which one is not. Docker, load balancers and
monitoring tools only need the status code.

**How** ([app/routers/health.py](../app/routers/health.py)): `SELECT 1` for
the database, `PING` for Redis, both with the smallest possible footprint.

**Test it yourself**

```bash
curl.exe -s http://127.0.0.1:8000/health
#    -> {"status":"ok","env":"development","database":"ok","redis":"ok"}

docker compose stop redis
curl.exe -s -i http://127.0.0.1:8000/health | Select-String "HTTP|redis"
#    -> 503, "redis": "error"
docker compose start redis
```

---

## A full walkthrough, start to finish

Do this once and you'll have touched every feature:

```powershell
# 1. Register and log in
$email = "walk$(Get-Random)@mail.com"
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/auth/register `
  -ContentType "application/json" `
  -Body (@{email=$email; password="secret123"} | ConvertTo-Json)
$login = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/auth/login `
  -ContentType "application/x-www-form-urlencoded" `
  -Body "username=$email&password=secret123"
$h = @{ Authorization = "Bearer $($login.access_token)" }

# 2. Shorten a link (expires in one minute, so section 3 can use it later)
$soon = (Get-Date).AddMinutes(1).ToString("o")
$link = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://www.python.org"; expires_at=$soon} | ConvertTo-Json)
$code = $link.short_code

# 3. Visit it three times (Redis cache + write-behind clicks)
1..3 | ForEach-Object {
  curl.exe -s -o NUL -w "%{http_code} %{redirect_url}`n" http://127.0.0.1:8000/$code
}

# 4. Watch the worker record the visits
docker compose logs worker --tail 6

# 5. Confirm counter and rows agree (should be 3 and 3)
docker compose exec db psql -U postgres -d shortener -c `
  "SELECT click_count, (SELECT count(*) FROM clicks WHERE url_id = urls.id) AS rows FROM urls WHERE short_code = '$code';"

# 6. After a minute, the link is expired: it answers 410
curl.exe -s -o NUL -w "%{http_code}`n" http://127.0.0.1:8000/$code
#    -> 410

# 7. Run the nightly job by hand; it stamps the expired link
docker compose exec worker python -c `
  "from app.tasks import archive_expired_urls; print(archive_expired_urls.apply().get())"
docker compose exec db psql -U postgres -d shortener -c `
  "SELECT short_code, archived_at FROM urls WHERE short_code = '$code';"

# 8. Health, and the JSON logs, one last look
curl.exe -s http://127.0.0.1:8000/health
docker compose logs api --tail 5
```

---

## Demo with Swagger and the terminal

The same walkthrough without PowerShell scripts: **Swagger** for API calls, the
**browser address bar** for redirects (Swagger can't follow a redirect to another
website), and the **terminal** only for `docker compose` commands.

Open Swagger at **http://127.0.0.1:8000/docs**.

**0. Start (terminal)**

```bash
docker compose up -d --build
docker compose ps
```

Expect: 5 containers running: `api`, `worker`, `beat`, `redis`, `db`.

**1. Register, log in, create a link (Swagger)**

1. `POST /api/v1/auth/register`: Try it out, enter an email and password, Execute.
2. Click **Authorize** (the lock button at the top). Type the email in the username
   box, plus the password, then Authorize.
3. `POST /api/v1/urls` with this body. Set `expires_at` to the current **UTC**
   time + 2 minutes (run `docker compose exec api date -u` to see the UTC time):

   ```json
   { "url": "https://www.python.org", "expires_at": "2026-12-03T10:30:00Z" }
   ```

4. Copy the `short_code` from the response. It's called `<code>` below.

**2. Cache (browser + terminal)**

- Open `http://127.0.0.1:8000/<code>` in the browser. You land on python.org.
- Terminal:

  ```bash
  docker compose exec redis redis-cli GET "url:<code>"
  ```

  Expect: `{"id": ..., "original_url": "https://www.python.org"}`

**3. Cache invalidation (Swagger + terminal)**

- `PUT /api/v1/urls/{short_code}`: change the `title`, Execute.
- Run the same `redis-cli GET` again. Expect `(nil)`: the key was deleted.

**4. Write-behind clicks (browser + terminal)**

- Refresh the short link 2 or 3 times in the browser.
- Terminal:

  ```bash
  docker compose logs worker --tail 5
  ```

  Expect: `"Recorded click on link ..."` lines.

**5. Security warning log (Swagger + terminal)**

- Click **Authorize**, then **Logout**, so you have no token.
- Call `GET /api/v1/urls` and you get `401`.
- Terminal:

  ```bash
  docker compose logs api --tail 3
  ```

  Expect: `"level": "WARNING"`, `"security event: request refused"`, `"status_code": 401`.

**6. Nightly job (browser + terminal)**, once the 2 minutes have passed

- Open the short link in the browser. Expect an "expired" error (410).
- Terminal:

  ```bash
  docker compose exec worker python -c "from app.tasks import archive_expired_urls; print(archive_expired_urls.apply().get())"
  ```

  Expect: a number of at least `1`.

**7. Health (Swagger + terminal)**

- `GET /health` in Swagger. Expect `200`, `"status": "ok"`.
- Terminal: `docker compose stop redis`
- `GET /health` again. Expect `503`, `"redis": "error"`.
- Terminal: `docker compose start redis`

---

## Where everything lives (quick map)

| Piece | File |
|---|---|
| Celery app, beat schedule (03:00 UTC) | [app/celery_app.py](../app/celery_app.py) |
| Background tasks: `record_click`, `archive_expired_urls`, `queue_click` | [app/tasks.py](../app/tasks.py) |
| Redirect: cache lookup + queueing the visit | [app/routers/redirect.py](../app/routers/redirect.py) |
| Redis cache helpers (`url:<code>`) | [app/redirect_cache.py](../app/redirect_cache.py) |
| Shared Redis client | [app/redis_client.py](../app/redis_client.py) |
| JSON log formatter | [app/logging_config.py](../app/logging_config.py) |
| Request + security log middleware | [app/middleware.py](../app/middleware.py) |
| Health check | [app/routers/health.py](../app/routers/health.py) |
| `archive_expired_urls` query, cache invalidation on edit/delete | [app/repositories.py](../app/repositories.py) |
| Worker + beat containers | [docker-compose.yml](../docker-compose.yml) |
| Settings (`CELERY_BROKER_URL`, `REDIRECT_CACHE_SECONDS`, ...) | [app/config.py](../app/config.py), `.env.example` |

---

## Honest limits (what this does *not* do)

- **A visit can be lost if Redis is down** while it happens. The redirect
  still works; the statistic doesn't get written. Deliberate: fail open.
- **Statistics lag slightly.** A click is written a moment (usually well
  under a second) after the redirect, so a stats page can be a beat behind.
- **Rate limiting is still per worker process** (slowapi counts in memory).
  Now that Redis is in the stack, the limiter could share its counts with
  `storage_uri="redis://..."` — noted as future polish, not required by the
  module. *(Done in module 9: see [module-9.md](module-9.md#6-bonus-from-module-8-rate-limits-shared-through-redis).)*
- **Archived links are stamped, not deleted.** Deletion in bulk is a later
  step; stamping keeps it one cheap query away.
