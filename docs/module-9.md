# Module 9: Microservices — what was built, and how to test it

Module 9 turns the URL shortener from one app into a small **system of services**.
A new, separate **URL preview service** visits a link's page and reads its title,
description and favicon. The main app talks to it **only over HTTP**, copes when
it is slow or down (**timeouts, retries with exponential backoff**), and stops
calling websites that keep failing (**circuit breaker**). **CORS** lets a browser
frontend such as React call the API.

> **How to read this document.** Each feature gets: **What** it is, **Why** it
> matters (with an everyday analogy), **How** it works in this codebase, and a
> **Test it yourself** walkthrough you can run against the running containers.
> Commands are for **PowerShell** on Windows.

The commands assume the stack is up. If it isn't:

```powershell
docker compose up -d --build
docker compose exec api alembic upgrade head
```

You should see **six** containers: `api`, `worker`, `beat`, `preview`, `redis`, `db`.

```powershell
docker compose ps --format "table {{.Service}}\t{{.Status}}\t{{.Ports}}"
```

---

## The big picture: who does what now

```
user ──POST /api/v1/urls──> api ── saves link ──> 201 (title: null)
                             │
                             └── queue "fetch_link_preview" ──> Redis ──> worker
                                                                            │
                                       circuit breaker open for this site? ─┤ yes → skip
                                                                            │ no
                                        GET http://preview:8000/preview?url=...
                                                                            │
                                                     preview ──> the website (reads HTML)
                                                                            │
                                  worker saves title / description / favicon (≈1 s later)
```

| Service | Job | Knows about |
|---|---|---|
| `api` | the public API, redirects | Postgres, Redis |
| `worker` | slow work: visits, **previews** | Postgres, Redis, **preview (HTTP)** |
| `preview` | reads web pages | only the websites: no database, no Redis, no shared code |

**Analogy.** The preview service is a **scout**. The main app never visits a
website itself; it radios the scout ("what's at this address?") and writes down
the answer. If the scout doesn't pick up, the main app tries again later, and it
keeps a notebook of addresses where nobody ever answers.

---

## 1. The preview service (a separate microservice)

**What.** A tiny FastAPI app in [preview_service/](../preview_service/) with one
endpoint, `GET /preview?url=...`. It has its own `requirements.txt` (fastapi,
httpx, beautifulsoup4), its own `Dockerfile` and its own container.

**Why.** Visiting random websites is slow and risky: they can hang, be huge, or
be down. In its own container, a bad website can't slow down login or redirects,
and the service can be restarted or scaled alone. It is also the definition of a
microservice: small, one job, independently deployable, reached over the network.

**How** ([preview_service/main.py](../preview_service/main.py)):

| Step | Code |
|---|---|
| visit the page (5 s limit, follow redirects) | `httpx.get(str(url), timeout=5, follow_redirects=True)` |
| site down, too slow, or an error page | **502 Bad Gateway** ("the site behind me failed") |
| read the HTML | `BeautifulSoup(response.text, "html.parser")` |
| title | the text of `<title>` |
| description | `<meta name="description" content="...">` |
| favicon | `<link rel="icon" href="...">`, made absolute with `urljoin`; default `/favicon.ico` |
| not a web address | **422** (FastAPI's `HttpUrl` check) |
| leads inside a private network | **422** (SSRF protection, below) |

**SSRF protection.** A service that visits any address could be tricked into
visiting *our own* machines: `redis:6379`, `db:5432`, `localhost`, or a cloud
server's secret metadata at `169.254.169.254`. Like a delivery driver who checks
the real street address on the map, not just the name on the parcel, the service:

1. looks up where the name **really** points (`resolve`) and refuses any address
   that isn't public (`ip.is_global`);
2. follows redirects **itself**, at most 5, checking every new address the same way;
3. allows only `http` and `https`.

**How the others find it.** Inside Docker Compose, a service name is a hostname:
the api and worker reach it at `http://preview:8000`. That address comes from the
setting `PREVIEW_SERVICE_URL`, never from the code, because on the laptop it is
`http://127.0.0.1:8001` instead.

### Test it yourself

```powershell
# 1. Ask it directly (port 8001 is open in development only)
curl.exe -s "http://localhost:8001/preview?url=https://example.com"
#    -> {"title":"Example Domain","description":null,"favicon":"data:,"}
#       (example.com really declares an empty icon, "data:,")

# 2. A website that doesn't exist
curl.exe -s -o NUL -w "%{http_code}`n" "http://localhost:8001/preview?url=https://this-site-does-not-exist-xyz.com"
#    -> 502

# 3. Not a web address
curl.exe -s -o NUL -w "%{http_code}`n" "http://localhost:8001/preview?url=hello"
#    -> 422

# 4. SSRF: our own containers, localhost, and a public name that points to 127.0.0.1
foreach ($u in "http://redis:6379/", "http://localhost:8000/health", "http://localtest.me/", "http://169.254.169.254/") {
  curl.exe -s "http://localhost:8001/preview?url=$u"; ""
}
#    -> {"detail":"This address points inside a private network"}   (x4, status 422)

# 5. The important one: the main app's container reaches it BY NAME
docker compose exec api python -c "import httpx; print(httpx.get('http://preview:8000/preview', params={'url': 'https://github.com'}, timeout=10).json())"
#    -> {'title': 'GitHub · ...', 'description': "Join the world's ...", 'favicon': 'https://github.githubassets.com/favicons/favicon.png'}
```

Or open **http://localhost:8001/docs** and use "Try it out" on `/preview`.

---

## 2. Storing the preview when a link is created

**What.** When you create a link, the api answers `201` straight away and queues
a Celery task. The worker calls the preview service and saves the result into the
link's `title`, `description` and `favicon`.

**Why.** A restaurant: the waiter takes your order, says "coming right up" and
serves other tables, instead of standing at yours until the kitchen is done.
Creating a link stays fast even when the website is slow.

**How:**

| Piece | File |
|---|---|
| queue the task after the link is saved | [app/routers/urls.py](../app/routers/urls.py) `queue_preview(url.id, url.original_url)` |
| the task | [app/tasks.py](../app/tasks.py) `fetch_link_preview` |
| the HTTP call (timeout 8 s) | [app/preview_client.py](../app/preview_client.py) `fetch_preview` |
| save, **only the fields the user left empty** | [app/repositories.py](../app/repositories.py) `save_preview` |

`save_preview` locks the row (the owner might be editing it at that moment), cuts
values to the column sizes (some sites have very long titles), and does nothing if
the link was deleted before the preview arrived.

### Test it yourself

```powershell
# 1. Register and log in
$email = "preview$(Get-Random)@mail.com"
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/auth/register `
  -ContentType "application/json" `
  -Body (@{email=$email; password="secret123"} | ConvertTo-Json) | Out-Null
$login = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/auth/login `
  -ContentType "application/x-www-form-urlencoded" `
  -Body "username=$email&password=secret123"
$h = @{ Authorization = "Bearer $($login.access_token)" }

# 2. Create a link: the answer comes back at once, without a title yet
$link = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://github.com"} | ConvertTo-Json)
$link.title
#    -> (empty)

# 3. Two seconds later, it has been filled in
Start-Sleep 2
Invoke-RestMethod http://127.0.0.1:8000/api/v1/urls/$($link.short_code) -Headers $h |
  Select-Object title, description, favicon
#    -> title "GitHub · Change is constant. ..."
#       Windows PowerShell 5.1 may print "Â·" instead of "·": it decodes the answer
#       as Latin-1. The database has the right character (Swagger shows it correctly).

# 4. Your own title wins: only the empty fields are filled
$mine = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://www.python.org"; title="My own title"} | ConvertTo-Json)
Start-Sleep 2
Invoke-RestMethod http://127.0.0.1:8000/api/v1/urls/$($mine.short_code) -Headers $h |
  Select-Object title, description
#    -> title "My own title", description from python.org

# 5. The worker's log
docker compose logs worker --since 1m | Select-String "preview"
#    -> "Saved preview for link 25 (task ...)"
```

---

## 3. Retries with exponential backoff

**What.** If a preview fails for a reason that may be temporary, the task tries
again after **2 s, then 4 s, then 8 s**, then gives up quietly. The link always
works; at worst it has no preview.

**Why.** Calling a friend who doesn't pick up: you don't redial 50 times in a
row, you wait a bit longer each time, and eventually you stop. Waiting longer
each time also gives a struggling website room to recover.

**How.** [app/preview_client.py](../app/preview_client.py) sorts failures:

| What happened | Result | Retried? |
|---|---|---|
| preview service unreachable or too slow | `PreviewUnavailable` | yes |
| preview service answered 5xx | `PreviewUnavailable` | yes |
| the website was down (502) | `WebsiteDown` (a kind of `PreviewUnavailable`) | yes, and it counts for the circuit breaker |
| 422, not a web address | `None` | no: it can never work |

[app/tasks.py](../app/tasks.py) `fetch_link_preview`:

```python
wait_seconds = 2 ** (self.request.retries + 1)  # retries 0, 1, 2 -> wait 2, 4, 8 seconds
raise self.retry(countdown=wait_seconds)
```

`self.retry` puts the task **back in the queue with a timer**, so the worker is
free to record visits while it waits. A `time.sleep()` would block one of its two
slots. After `PREVIEW_MAX_RETRIES = 3` retries it logs a warning and stops.

### Test it yourself

```powershell
# 1. Stop the preview service, then create a link (uses $h from section 2)
docker compose stop preview
$r = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://www.wikipedia.org"} | ConvertTo-Json)
$r.short_code
#    -> 201 as usual: creating a link doesn't depend on the preview service

# 2. Watch the worker retry, waiting longer each time, then give up (~45 s)
Start-Sleep 45
docker compose logs worker --since 1m | Select-String "link $($r.id)"
#    -> Preview for link 26 failed (preview service unreachable: ...), trying again in 2s
#    -> Preview for link 26 failed (...), trying again in 4s
#    -> Preview for link 26 failed (...), trying again in 8s
#    -> Gave up on the preview for link 26 after 3 retries: ...

# 3. Now the happy ending: create another link, and bring the service back quickly
$r = Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://www.mozilla.org"} | ConvertTo-Json)
Start-Sleep 3
docker compose start preview
Start-Sleep 20
docker compose logs worker --since 1m | Select-String "link $($r.id)"
#    -> ... trying again in 2s
#    -> ... trying again in 4s
#    -> Saved preview for link 27 (task ...)
```

The gaps in the log are longer than 2/4/8 s: each failed attempt also spends a
few seconds trying to reach the stopped container before the wait starts.

---

## 4. Circuit breaker (bonus)

**What.** If one **website** fails 5 times in a row, the worker stops calling it
for 5 minutes. After that, one test call decides: success → back to normal,
failure → another 5 minutes.

**Why.** The circuit breaker in your house: when something keeps shorting out,
the breaker trips and cuts the power, instead of letting you fry things over and
over. Without it, 100 links to a dead website would mean 400 wasted calls.

**How** ([app/circuit_breaker.py](../app/circuit_breaker.py), used by
`fetch_link_preview`):

| State | When | Task behaviour |
|---|---|---|
| 🟢 closed | normal | call the site, `record_failure` / `record_success` |
| 🔴 open | 5 failures in a row for that domain | `is_open` → skip: no call, no retry |
| 🟡 half-open | the 5 minutes are up | one call goes through; success closes it, failure trips it again at once |

Two Redis keys per domain (in Redis so **all** workers share them):

| Key | Value | Expires |
|---|---|---|
| `breaker:failures:<domain>` | failures in a row | 10 min after the last failure |
| `breaker:open:<domain>` | `1` = tripped | after 5 min, which is how half-open happens on its own |

- **One breaker per domain**: a dead `brokensite.com` never stops previews for `github.com`.
- **Only the website's own failures count** (`WebsiteDown`, a 502). If the preview
  **service** is down, that's not the website's fault.
- **Fail open**: if Redis is down, the breaker lets calls through.

### Test it yourself

```powershell
# 1. Start clean for a dead domain
$dead = "this-site-does-not-exist-xyz.com"
docker compose exec redis redis-cli DEL "breaker:failures:$dead" "breaker:open:$dead"

# 2. Two links to the dead site: 2 links x up to 4 tries = enough to trip the breaker
foreach ($p in "a", "b") {
  Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
    -Headers $h -ContentType "application/json" `
    -Body (@{url="https://$dead/$p"} | ConvertTo-Json) | Out-Null
}
Start-Sleep 30

# 3. A third link to the same site is skipped at once; GitHub still works
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://$dead/c"} | ConvertTo-Json) | Out-Null
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/v1/urls `
  -Headers $h -ContentType "application/json" `
  -Body (@{url="https://github.com/python"} | ConvertTo-Json) | Out-Null
Start-Sleep 5
docker compose logs worker --since 1m | Select-String "OPEN|Skipped|Saved"
#    -> Circuit breaker OPEN for this-site-does-not-exist-xyz.com after 5 failures: no calls for 300s
#    -> Skipped the preview for link 30: circuit breaker open for this-site-does-not-exist-xyz.com
#    -> Saved preview for link 31 (task ...)        <- github.com, unaffected

# 4. Look at the breaker in Redis
docker compose exec redis redis-cli TTL "breaker:open:$dead"
#    -> about 280 (seconds left before half-open)
docker compose exec redis redis-cli GET "breaker:failures:$dead"
#    -> 5 or more
```

"OPEN" may appear twice (after 5 and after 6 failures): the two worker slots
were failing at the same moment. Both lines are correct.

---

## 5. API gateway concepts: versioning and CORS

**Versioning.** Every API route is under `/api/v1/...` (`API_PREFIX` on each
router), so a future `v2` can live next to it without breaking anyone, and a
gateway or reverse proxy can route by prefix. Short links stay at the root
(`/{code}`) to stay short.

**CORS.** A browser refuses to let a page on one address (React on
`http://localhost:5173`) read answers from another address (our API on `:8000`)
unless the API says that origin is allowed. Like a club with a guest list: the
browser is the bouncer, and the API hands it the list.

**How** ([app/main.py](../app/main.py), `CORSMiddleware`):

| Setting | Value |
|---|---|
| `allow_origins` | `CORS_ORIGINS`, default `http://localhost:3000,http://localhost:5173` (set your real frontend in production, never `*`) |
| `allow_methods` | `GET, POST, PUT, PATCH, DELETE` |
| `allow_headers` | `Authorization, Content-Type` (the JWT is in `Authorization`) |
| `allow_credentials` | `False` (Bearer tokens, not cookies) |

### Test it yourself

```powershell
# 1. The browser's "may I?" question (preflight) from an allowed origin
curl.exe -s -o NUL -D - -X OPTIONS http://localhost:8000/api/v1/urls `
  -H "Origin: http://localhost:5173" `
  -H "Access-Control-Request-Method: POST" `
  -H "Access-Control-Request-Headers: authorization,content-type"
#    -> HTTP/1.1 200 OK
#    -> access-control-allow-origin: http://localhost:5173
#    -> access-control-allow-methods: GET, POST, PUT, PATCH, DELETE

# 2. The same question from a stranger
curl.exe -s -o NUL -D - -X OPTIONS http://localhost:8000/api/v1/urls `
  -H "Origin: http://evil.example" `
  -H "Access-Control-Request-Method: POST"
#    -> HTTP/1.1 400 Bad Request, and no access-control-allow-origin header

# 3. A normal request from an allowed origin carries the header too
curl.exe -s -o NUL -D - http://localhost:8000/health -H "Origin: http://localhost:5173"
#    -> access-control-allow-origin: http://localhost:5173
```

From React, call the API as usual; the browser does the preflight for you:

```js
const response = await fetch("http://localhost:8000/api/v1/urls", {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${accessToken}` },
  body: JSON.stringify({ url: "https://github.com" }),
});
```

---

## 6. Bonus from module 8: rate limits shared through Redis

**What.** The login and register rate limits (5 per minute per visitor) now keep
their counts in Redis instead of each worker's memory.

**Why.** Production runs 4 Gunicorn workers. With counts in memory, each worker
counted on its own, so a visitor could really try 4 × 5 = 20 times a minute, and
a restart reset everything.

**How.** [app/rate_limit.py](../app/rate_limit.py) passes
`storage_uri=RATE_LIMIT_STORAGE_URL` to slowapi. Docker Compose sets
`redis://redis:6379/0`; tests and the laptop use `memory://`. If Redis goes down,
`in_memory_fallback_enabled=True` keeps login working.

### Test it yourself

```powershell
# 1. Six bad logins: the 6th is refused
1..6 | ForEach-Object {
  curl.exe -s -o NUL -w "%{http_code}`n" -X POST http://localhost:8000/api/v1/auth/login `
    -d "username=nobody@example.com&password=wrong"
}
#    -> 401 401 401 401 401 429

# 2. The count lives in Redis...
docker compose exec redis redis-cli --scan --pattern "LIMITS*"
#    -> LIMITS:LIMITER/172.18.0.1//api/v1/auth/login/5/1/minute

# 3. ...so restarting the api does NOT reset it (within the same minute)
docker compose restart api
Start-Sleep 7
curl.exe -s -o NUL -w "%{http_code}`n" -X POST http://localhost:8000/api/v1/auth/login `
  -d "username=nobody@example.com&password=wrong"
#    -> 429
```

---

## Automated tests

```powershell
.venv\Scripts\python -m pytest -q
#    -> 45 passed, 5 skipped   (the skipped ones need TEST_DATABASE_URL)
```

| File | What it proves |
|---|---|
| [tests/test_preview_service.py](../tests/test_preview_service.py) | reads title/description/favicon, defaults, 502 when the site fails, 422 for a non-URL; SSRF: private addresses, private redirects, other schemes refused, public redirects followed, too many redirects |
| [tests/test_preview_retries.py](../tests/test_preview_retries.py) | which failures are retried; waits of 2, 4, 8 s; gives up after 3 retries; no retry for 422; saves on success |
| [tests/test_circuit_breaker.py](../tests/test_circuit_breaker.py) | trips at 5, one breaker per domain, success resets, half-open, Redis down = fail open, and how the task uses it |

They replace the network, Redis and the database with small fakes, so they run in
about a second, with no containers, and in GitHub Actions too.

---

## Where everything lives (quick map)

| Piece | File |
|---|---|
| The preview service | [preview_service/main.py](../preview_service/main.py), its [Dockerfile](../preview_service/Dockerfile) and [requirements.txt](../preview_service/requirements.txt) |
| HTTP client, failure kinds (`PreviewUnavailable`, `WebsiteDown`) | [app/preview_client.py](../app/preview_client.py) |
| The task: breaker check, retries, saving | [app/tasks.py](../app/tasks.py) `fetch_link_preview`, `queue_preview` |
| Saving only the empty fields | [app/repositories.py](../app/repositories.py) `save_preview` |
| Queued after a link is created | [app/routers/urls.py](../app/routers/urls.py) `create_short_url` |
| Circuit breaker | [app/circuit_breaker.py](../app/circuit_breaker.py) |
| CORS | [app/main.py](../app/main.py) |
| Shared rate limits | [app/rate_limit.py](../app/rate_limit.py) |
| Settings (`PREVIEW_SERVICE_URL`, `CORS_ORIGINS`, `RATE_LIMIT_STORAGE_URL`) | [app/config.py](../app/config.py), `.env.example` |
| The `preview` container (dev, prod) | [docker-compose.yml](../docker-compose.yml), [docker-compose.prod.yml](../docker-compose.prod.yml) |

---

## Honest limits (what this does *not* do)

- **DNS rebinding, the last SSRF gap.** The service checks where a name points,
  then httpx looks the name up again to connect. A hostile DNS server could answer
  "public" the first time and "private" a split second later. Closing it fully
  means connecting to the exact IP that was checked. The service holds no secrets
  and only returns a title, description and icon, which limits the damage.
- **Previews are fetched once**, at creation. Changing a link's URL doesn't
  fetch a new one, and a preview that gave up is not tried again later.
- **Pages built by JavaScript**, or that block non-browser clients, can give an
  empty or wrong preview: the service reads the HTML the server sends.
- **The breaker's numbers are fixed in code** (5 failures, 5 minutes). Real
  systems often make them settings and add a little randomness ("jitter") to
  retry waits so many workers don't retry at the exact same moment.
