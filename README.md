<p align="center">
  <img src="assets/header.svg" alt="FastAPI Production Template banner" width="100%">
</p>

# FastAPI Production Template

A small, opinionated FastAPI service you can clone and build on. It ships with
the operational pieces most services need on day one: a layered project
structure, health probes, structured JSON logs with request IDs, Prometheus
metrics that stay correct under multiple workers, consistent error responses,
security headers, and a container image that runs as a non-root user.

> **Status:** the behavior described here was checked on a deployed container
> (see [What has been verified](#what-has-been-verified)). The sample `/items`
> endpoint is a placeholder for your own domain code.

## Contents

- [Quick start](#quick-start)
- [Endpoints](#endpoints)
- [Responses and errors](#responses-and-errors)
- [Configuration](#configuration)
- [Scaling](#scaling)
- [Project structure](#project-structure)
- [Observability](#observability)
- [Security notes: read before exposing the service](#security-notes-read-before-exposing-the-service)
- [Testing and code quality](#testing-and-code-quality)
- [Deployment and CI](#deployment-and-ci)
- [What has been verified](#what-has-been-verified)
- [Known limitations](#known-limitations)
- [License](#license)
- [Further reading](#further-reading)

## Quick start

### Run locally

```bash
python -m venv .venv
. .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
cp .env.example .env          # optional for local runs
uvicorn app.main:app --reload
```

Open <http://localhost:8000/docs> for the interactive API documentation.

Gunicorn does not run on Windows, so use Uvicorn directly (as above) or Docker
for a production-like setup.

### Run in Docker

```bash
cp .env.example .env
sh scripts/ci-build.sh latest       # builds the image
sh scripts/deploy.sh latest         # starts the container and waits until it is healthy
curl -i http://localhost:8005/livez
```

The container always listens on port 8000 internally. `HOST_PORT` in `.env`
(default 8005) is the port published on the host. `deploy.sh` needs an explicit
image tag, stops the old container gracefully, and rolls back to the previous
image if the new one does not become healthy. More detail, including updates and
rollbacks, is in [DEPLOYMENT.md](DEPLOYMENT.md).

### Build your own service from it

Follow [QUICKSTART.md](QUICKSTART.md): rename the project, add your first
endpoint, register readiness checks and run the quality gates.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Service name and version |
| GET | `/livez` | Liveness: the process is up. Never checks dependencies. Used by the container health check |
| GET | `/readyz` | Readiness: `200` when every registered check passes, otherwise `503` |
| GET | `/healthz` | Detailed status for dashboards: service, version, environment, checks. Always `200`; read `status` (`healthy` or `degraded`) |
| GET | `/metrics` | Prometheus metrics (can be disabled) |
| GET | `/docs`, `/redoc`, `/openapi.json` | API documentation (can be disabled) |
| POST | `/items` | Sample domain endpoint. Replace it with your own |

## Responses and errors

Every response carries these headers:

| Header | Value |
|---|---|
| `X-Request-ID` | The caller's ID if it matches `[A-Za-z0-9._-]{1,64}`, otherwise a new UUID |
| `X-Process-Time` | Time spent handling the request, in seconds |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Content-Security-Policy` | `default-src 'none'; frame-ancestors 'none'` (not sent for `/docs` and `/redoc`, which load assets from a CDN) |
| `Strict-Transport-Security` | Only when `ENABLE_HSTS=true` |

All errors, including 404, validation failures and unhandled exceptions, use
the same envelope and include the request ID, so a client can quote it when
reporting a problem:

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "request_id": "546e1835-06fa-48f0-a4ba-6f0e611c6ac2",
    "details": [
      {"loc": ["body", "price"], "msg": "Input should be greater than 0", "type": "greater_than"}
    ]
  }
}
```

`code` is `NOT_FOUND`, `VALIDATION_ERROR`, `INTERNAL_SERVER_ERROR` and so on
(derived from the HTTP status for other errors). Validation details contain the
location, message and type only; the submitted input is never echoed back.
Unhandled exceptions return a generic message and are logged with a stack trace
on the server.

## Configuration

Settings come from environment variables. For local runs the application also
reads a `.env` file.

> **Keep values in `.env` free of spaces and quotes.** The same file is read by
> the application and by `docker run --env-file`, which keeps quotes as part of
> the value. The deploy script reads its own settings from the file without
> executing it.

### Application

| Variable | Default | Description |
|---|---|---|
| `APP_NAME` | `fastapi-production-template` | Service name shown in `/`, `/healthz` and the API docs |
| `APP_VERSION` | `1.0.0` | Version shown in `/`, `/healthz` and the API docs |
| `ENVIRONMENT` | `production` | Free-form label shown by `/healthz` |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warning`, `error` or `critical` (any case). Anything else stops the startup with an error |
| `ROOT_PATH` | empty | Path prefix when served behind a reverse proxy, e.g. `/api` |
| `ALLOWED_ORIGINS` | empty | Comma-separated browser origins allowed to call the API. Empty means none |
| `ENABLE_DOCS` | `true` | Serve `/docs`, `/redoc` and `/openapi.json` |
| `ENABLE_METRICS` | `true` | Serve `/metrics` and collect metrics |
| `ENABLE_HSTS` | `false` | Send `Strict-Transport-Security`. Enable only when served over HTTPS |

### Gunicorn (optional)

| Variable | Default | Description |
|---|---|---|
| `BIND_HOST` | `0.0.0.0` | Address to bind |
| `PORT` | `8000` | Port to bind inside the container |
| `WEB_CONCURRENCY` | CPU limit of the container, minimum 2 (with no CPU limit: the host's core count, but at most 4) | Number of worker processes: a whole number of at least 1. An empty value means the default; anything else stops the container with a message |
| `MAX_REQUESTS` | `1000` | Requests a worker handles before it is recycled |
| `MAX_REQUESTS_JITTER` | `100` | Random spread added to `MAX_REQUESTS` so workers do not restart together |
| `GUNICORN_TIMEOUT` | `60` | Seconds before an unresponsive worker is killed |
| `GUNICORN_GRACEFUL_TIMEOUT` | `30` | Seconds workers get to finish on shutdown |
| `GUNICORN_KEEPALIVE` | `5` | Seconds to keep idle connections open |
| `PROMETHEUS_MULTIPROC_DIR` | `/tmp/prometheus_multiproc` | Where workers write their metric files. Must be writable and dedicated to this purpose: the `*.db` files in it are deleted at every start |
| `FORWARDED_ALLOW_IPS` | loopback only | Addresses trusted to set `X-Forwarded-For` and `X-Forwarded-Proto` (read by Gunicorn and Uvicorn). Needed behind a proxy; see [PRODUCTION.md](PRODUCTION.md) |

### Deployment only

Read by `scripts/deploy.sh` and the CI example, not by the application:

| Variable | Default | Description |
|---|---|---|
| `HOST_PORT` | `8005` | Port published on the host |
| `DOCKER_CPUS` | `2.0` | CPU limit for the container |
| `DOCKER_MEMORY` | `1g` | Memory limit for the container |
| `STOP_TIMEOUT` | `GUNICORN_GRACEFUL_TIMEOUT` + 5 | Seconds the old container gets to finish in-flight requests when it is replaced |
| `LOG_MAX_SIZE` | `10m` | Container log file size at which Docker rotates it |
| `LOG_MAX_FILES` | `3` | Rotated log files to keep |

### Scaling

The "2 CPUs / 1 GB" of the example deployment are just defaults:

- **Bigger container:** raise `DOCKER_CPUS` and `DOCKER_MEMORY` in `.env` and run
  `sh scripts/deploy.sh <tag>` again. The worker count follows the container's
  CPU limit automatically (one worker per CPU, minimum two). Set
  `WEB_CONCURRENCY` only if you want to override it.
- **More containers:** the service is stateless, so run several instances behind
  a load balancer, using `/readyz` for routing and `/livez` for restarts.

Details, verification commands and Kubernetes notes are in
[DEPLOYMENT.md](DEPLOYMENT.md#scaling).

## Project structure

```text
.
├── app/
│   ├── main.py                # create_app(): wires everything together
│   ├── api/                   # YOUR domain code
│   │   ├── router.py          #   sample /items endpoint (replace)
│   │   └── schemas.py         #   sample request/response models (replace)
│   └── core/                  # infrastructure; change deliberately
│       ├── config.py          #   Settings (pydantic-settings)
│       ├── exceptions.py      #   error envelope and handlers
│       ├── health_router.py   #   /livez /readyz /healthz and register_check()
│       ├── logging.py         #   JSON logs and request-ID context
│       ├── metrics.py         #   Prometheus, multiprocess aware
│       ├── middleware.py      #   request ID, timing, security headers
│       └── schemas.py         #   error and health models
├── tests/                     # pytest suite
├── scripts/                   # ci-test.sh, ci-build.sh, deploy.sh
├── gunicorn.conf.py           # workers, logging, metrics directory
├── entrypoint.sh              # starts Gunicorn
├── healthcheck.py             # container health check
├── Dockerfile                 # multi-stage build, non-root runtime
├── requirements.in / .txt     # runtime dependencies (source / pinned)
├── requirements-dev.in / .txt # development and CI dependencies
├── .env.example               # all settings with comments
├── .gitlab-ci.yml             # CI example for GitLab
├── .github/workflows/ci.yml   # CI example for GitHub Actions
├── DEPLOYMENT.md              # manual and automated deployment
└── QUICKSTART.md              # turn the template into your service
```

The split is deliberate: `app/core` holds what every service needs and should
rarely change, while `app/api` is where your own routers, schemas and logic
live. The extension points that do not require editing `core` are
`register_check()` for readiness checks, settings in `.env`, and the router
list in `create_app()`.

## Observability

### Logs

Every log line, including Gunicorn's startup messages and Uvicorn's access
lines, is one JSON object on stdout, ready for Loki, Elasticsearch or any log
shipper:

```json
{"timestamp": "2026-11-28T09:13:10.760170+00:00", "level": "INFO", "logger": "uvicorn.access", "message": "127.0.0.1:59770 - \"GET /livez HTTP/1.1\" 200", "request_id": "331f3b7c-425e-4447-b2ea-b9f692c6537d", "process_id": 7}
```

The `request_id` matches the `X-Request-ID` response header and the
`request_id` in error bodies, so one request can be followed from the client
through the logs.

### Metrics

`/metrics` exposes Prometheus metrics such as `http_requests_total` and
`http_request_duration_seconds`, labeled by handler, method and status class.
The probes and `/metrics` itself are excluded so health checks do not skew
latency statistics.

Gunicorn runs several worker processes, and each would normally report only its
own counters. The template enables Prometheus multiprocess mode, so a scrape
returns the totals for the whole service. The workers are run by the
`uvicorn-worker` package, which replaces Uvicorn's deprecated built-in worker
class. Prometheus scrape configuration:

```yaml
scrape_configs:
  - job_name: fastapi-production-template
    metrics_path: /metrics
    static_configs:
      - targets: ["your-host:8005"]
```

### Health probes and readiness checks

Out of the box `/readyz` reports ready because the template has no
dependencies. Register your own checks and it starts returning `503` when any
of them fails:

```python
from app.core.health_router import register_check

async def database_ok() -> bool:
    return await db.ping()          # your dependency

register_check("database", database_ok)
```

Each check has a 2-second timeout; a check that raises, times out or returns
`False` is reported as `failing`.

## Security notes: read before exposing the service

> **Attention:** the defaults are chosen so the template works out of the box
> when you first try it. Review the points below before putting the service on a
> network you do not fully trust.

### 1. Operational endpoints are public by default

`/docs`, `/redoc`, `/openapi.json`, `/metrics`, `/healthz` and `/readyz` answer
anyone who can reach the port. `/healthz` reveals the service name, version and
environment, and `/metrics` reveals traffic patterns.

- Set `ENABLE_DOCS=false` to remove `/docs`, `/redoc` and `/openapi.json`.
- Set `ENABLE_METRICS=false` to remove `/metrics`, or keep it and restrict it at
  the firewall or reverse proxy so only your monitoring system can scrape it.
- Restrict `/healthz` and `/readyz` the same way if they should not be public.
  `/livez` only returns `{"status": "alive"}`.
- With `ENVIRONMENT=production` and the docs enabled, the service logs a warning
  at every start, so this default is never left on by accident.

### 2. Cross-origin browser requests are blocked by default

`ALLOWED_ORIGINS` is empty, so a web page served from another origin cannot call
the API. Server-to-server calls, `curl`, and same-origin pages (including the
built-in Swagger UI) are not affected.

To allow a front-end, set a comma-separated list of origins:
`ALLOWED_ORIGINS=https://app.example.com,https://admin.example.com`

Allowed origins may use `GET`, `POST`, `PUT`, `PATCH`, `DELETE` and `OPTIONS`
and send the headers `Authorization`, `Content-Type` and `X-Request-ID`. Those
lists are `CORS_METHODS` and `CORS_HEADERS` in `app/main.py`: add to them if your
front-end needs more, otherwise its preflight request is rejected. `X-Request-ID`
is also exposed to the browser, so front-end code can read it. Listing `*` as an
origin is possible, but the service logs a warning because it lets any website
call the API.

Credentials (cookies) are not allowed cross-origin. If you need that, change
the CORS settings in `create_app()` deliberately.

### 3. HSTS only over HTTPS

`ENABLE_HSTS` is off by default. Turn it on only when the service is reached
over HTTPS (directly or behind a TLS-terminating proxy), because browsers
remember the header and refuse plain HTTP afterwards.

### Also worth knowing

- The container runs as a non-root user, and the deploy script starts it with
  `no-new-privileges`.
- Every response includes `server: uvicorn`. It is harmless, but you may want to
  hide it at the reverse proxy.
- What the template does **not** include (authentication, rate limiting,
  request-size limits, TLS, a database layer) is listed in
  [PRODUCTION.md](PRODUCTION.md), together with the traps of running several
  workers: in-memory state, connection pools and blocking calls.
- To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Testing and code quality

```bash
pip install -r requirements-dev.txt
black --check .
flake8 .
pytest --cov=app --cov-report=term-missing
```

The suite covers the probes, readiness checks (including check timeouts),
headers, request-ID handling, error envelopes (including the 500 path), CORS,
metrics, `gunicorn.conf.py` and the sample endpoint. `tests/conftest.py` pins the
configuration so results do not depend on a local `.env`.

Behavior that depends on configuration is tested on apps of their own:
`create_app(Settings(...))` builds an app with docs off, HSTS on or an allowed
origin, without touching the shared app. Set `ENABLE_METRICS=False` for such
apps: Prometheus metrics live in a process-wide registry and cannot be
registered twice. See `tests/test_app_settings.py` for examples.

Runtime and development dependencies are pinned. To change them, edit the `.in`
files and recompile (compiling with `uv` and `--universal` keeps the pins valid
on both Linux and Windows):

```bash
pip install uv
uv pip compile requirements.in --universal --python-version 3.12 -o requirements.txt
uv pip compile requirements-dev.in --universal --python-version 3.12 -c requirements.txt -o requirements-dev.txt
```

## Deployment and CI

`scripts/ci-test.sh`, `scripts/ci-build.sh` and `scripts/deploy.sh` run on any
Linux host with Docker, and everything works without any CI at all. See
[DEPLOYMENT.md](DEPLOYMENT.md) for manual deployment (with or without Git on the
server, or by shipping the image), updates, rollbacks and scaling, and
[PRODUCTION.md](PRODUCTION.md) before real traffic arrives.

> **The pipelines in this repository are examples.**
> `.gitlab-ci.yml` was written for one specific setup: a GitLab runner using the
> shell executor on a Linux server with Docker. The GitHub Actions workflow
> covers test and build only. Adapt both to your own infrastructure (other CI,
> a container registry, Kubernetes, and so on).

## What has been verified

On a deployed container (Docker, `--cpus=2`, Gunicorn with two Uvicorn workers):

- The container reports healthy through its health check.
- Gunicorn's own startup messages and Uvicorn's access lines are JSON, and the
  access lines carry the request ID.
- The worker count matched the container's CPU limit (two workers with
  `--cpus=2`) and is not derived from the host's core count.
- Responses carry the security headers listed above; `/docs` is not blocked.
- 404 and 422 responses use the error envelope, and the body's `request_id`
  equals the `X-Request-ID` header; a caller-supplied ID is preserved.
- `/metrics` totals are consistent across scrapes, with requests served by both
  workers aggregated into one count, and probes excluded.

Also checked on that server:

- `deploy.sh` replaced the container gracefully (stop timeout of 35 s and log
  rotation of 10 MB x 3 files, as reported by `docker inspect`) and, on a spare
  container, rolled a deliberately broken image back to the previous release.
- Invalid configuration stops the container with a clear message and exit code 1:
  an unknown `LOG_LEVEL`, and a `WEB_CONCURRENCY` that is not a number. An empty
  `WEB_CONCURRENCY` no longer crashes Gunicorn.
- `/docs` is exempt from the strict CSP, and a CORS preflight from an origin that
  is not allowed is rejected with 400.
- With a CPU limit of 2, 600 requests at `MAX_REQUESTS=50` (about ten worker
  recycles) left six metric files, all named after worker slots 0 and 1, and the
  request counter always equalled the number of requests that were answered.

The automated test suite additionally covers the unhandled-exception path,
CORS (rejected and allowed origins), invalid request IDs, readiness failures and
timeouts, the opt-in HSTS header, disabled docs and metrics, and the validation
of settings.

## Known limitations

- The `/items` endpoint is a demonstration: it stores nothing and always returns
  `id` 101. Its `float` price is for illustration only; use `Decimal` for money.
- No dependency checks are registered by default, so `/readyz` is always ready
  until you add some.
- The deploy script replaces the container in place, which means a few seconds
  of downtime per release (it stops the old container gracefully and rolls back
  if the new one does not become healthy). Use a proxy or orchestrator with
  rolling updates if that matters.
- The container's own health check writes an access-log line every 15 seconds.
- Gunicorn does not run on Windows; use Uvicorn directly for local development.
- Recycling workers (`MAX_REQUESTS`) can drop a request: a connection that a
  retiring worker has accepted but not started to serve may be closed without a
  response (curl reports exit code 52). In a test with a recycle every 50
  requests it happened to roughly 1 request in 750; at the default of 1000
  requests per worker it is far rarer. Let your proxy retry idempotent requests,
  or set `MAX_REQUESTS=0` to turn recycling off. See
  [PRODUCTION.md](PRODUCTION.md#8-upkeep-known-limitations-to-plan-for).
- Metric files are named after a small worker "slot" instead of the process ID,
  so recycling workers does not make the metrics directory grow. That replaces an
  internal setting of `prometheus-client` (`values.ValueClass`): re-run the test
  suite whenever you upgrade that library. Details in
  [PRODUCTION.md](PRODUCTION.md#8-upkeep-known-limitations-to-plan-for).

## License

Released under the MIT License. See [LICENSE](LICENSE).

## Further reading

- [FastAPI: Deployment](https://fastapi.tiangolo.com/deployment/)
- [Uvicorn: Deployment](https://www.uvicorn.org/deployment/)
- [Gunicorn](https://gunicorn.org/)
