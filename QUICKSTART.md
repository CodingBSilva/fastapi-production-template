# Quickstart: turn the template into your service

This guide takes you from a fresh copy of the template to a deployed service of
your own. For what the template provides, see [README.md](README.md). For
deployment details, see [DEPLOYMENT.md](DEPLOYMENT.md).

## Contents

1. [Create your project](#1-create-your-project)
2. [Rename it](#2-rename-it)
3. [Set up your environment](#3-set-up-your-environment)
4. [Know the boundaries](#4-know-the-boundaries)
5. [Add your first endpoint](#5-add-your-first-endpoint)
6. [Add a readiness check](#6-add-a-readiness-check)
7. [Add a setting](#7-add-a-setting)
8. [Add a dependency](#8-add-a-dependency)
9. [Run the quality gates](#9-run-the-quality-gates)
10. [Build and run in Docker](#10-build-and-run-in-docker)
11. [Before you go live](#11-before-you-go-live)

## 1. Create your project

If the template is on a platform that supports repository templates (for
example GitHub's "Use this template" button), use it. Otherwise copy it and
start a fresh history:

```bash
git clone <template-repository-url> my-service
cd my-service
rm -rf .git                 # Windows PowerShell: Remove-Item -Recurse -Force .git
git init
```

### Clean up what you do not need

| Item | Action | Why |
|---|---|---|
| `.git/` | Remove (as above), then `git init` | Start with your own history instead of the template's |
| `.gitlab-ci.yml` **or** `.github/` | Keep the one for your platform, delete the other | Both are examples; you rarely need both |
| `.gitattributes` | **Keep** | Forces Unix line endings on shell scripts and Python files. Without it, a Windows checkout can break `entrypoint.sh` inside the image |
| `.gitignore`, `.dockerignore` | **Keep** | They keep secrets, caches and test files out of Git and out of the image |
| `assets/header.svg` | Replace | It is the template's banner |
| `LICENSE` | Review | MIT. Keep it, or replace the file and its copyright line with your own license |
| `.venv/`, `.pytest_cache/`, `.coverage`, `.cache/`, `__pycache__/` | Delete freely | Git ignores them and they are regenerated |

```bash
# using GitHub, so the GitLab example is not needed:
rm -f .gitlab-ci.yml
# using GitLab, so the GitHub example is not needed:
rm -rf .github

git add -A
git commit -m "Initial commit from the FastAPI Production Template"
```

PowerShell: `Remove-Item .gitlab-ci.yml` and `Remove-Item -Recurse -Force .github`.

### The tests: keep them

Do not delete the `tests/` folder. The pipelines run `pytest` (it fails when no
tests are collected), and these tests protect the infrastructure you inherit:

| File | Keep? | Notes |
|---|---|---|
| `tests/conftest.py` | Keep | Pins the configuration so results do not depend on your `.env` |
| `tests/test_core.py` | Keep | Settings, request IDs and JSON logging |
| `tests/test_edge_cases.py` | Keep | HSTS, WebSocket pass-through, error codes, multiprocess metrics |
| `tests/test_main.py` | Keep, minus the sample | Probes, headers, error envelopes, CORS and metrics stay. Remove only the last section, "SAMPLE DOMAIN ENDPOINT", when you delete the sample `/items` endpoint |

The tests are not copied into the Docker image (`.dockerignore` excludes them).

## 2. Rename it

Find every place that still carries the template's name:

```bash
git grep -n "fastapi-production-template"
```

The ones that matter:

| Where | What to change |
|---|---|
| `app/core/config.py` | Default of `APP_NAME` |
| `.env.example` | `APP_NAME` |
| `tests/test_main.py` | Two assertions on the default service name |
| `.gitlab-ci.yml` | `IMAGE_NAME` |
| `scripts/ci-build.sh`, `scripts/deploy.sh` | Default of `IMAGE_NAME` |
| `README.md`, `DEPLOYMENT.md` | Project name and commands |
| `assets/header.svg` | The banner. Replace it or edit its text |

## 3. Set up your environment

```bash
python -m venv .venv
. .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
cp .env.example .env
```

Keep values in `.env` free of spaces and quotes: the application and `docker run
--env-file` read the same file, and Docker keeps quotes as part of the value.

Run the service with auto-reload:

```bash
uvicorn app.main:app --reload
```

Open <http://localhost:8000/docs>.

## 4. Know the boundaries

| Folder | Role | Guideline |
|---|---|---|
| `app/core/` | Infrastructure: settings, logging, request IDs, security headers, error handling, health probes, metrics | Rarely changes. If you edit it, update the tests that cover it |
| `app/api/` | Your domain: routers, schemas, business logic | This is where you work |
| `app/main.py` | `create_app()` wires both together | Add your routers and startup registrations here |

You can extend the service without editing `core`:

- Readiness checks: `register_check()` (step 6)
- Configuration: new settings in `.env` (step 7)
- Cross-origin access: `ALLOWED_ORIGINS` in `.env`

## 5. Add your first endpoint

The template ships a sample `/items` endpoint in `app/api/router.py` and
`app/api/schemas.py`. Use it as a pattern, then delete it (and its tests in
`tests/test_main.py`) once your own endpoints exist.

### Schemas: `app/api/orders_schemas.py`

```python
from pydantic import BaseModel, Field


class OrderRequest(BaseModel):
    customer: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0)


class OrderResponse(BaseModel):
    id: int
    customer: str
    quantity: int
    status: str = "created"
```

### Router: `app/api/orders.py`

```python
from fastapi import APIRouter, status

from app.api.orders_schemas import OrderRequest, OrderResponse

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderRequest):
    # Call your service or database here.
    return OrderResponse(id=1, customer=payload.customer, quantity=payload.quantity)
```

Use `""` (not `"/"`) as the route path when the router has a prefix. With `"/"`
the endpoint becomes `/orders/`, and a request to `/orders` gets a redirect.

### Register it in `app/main.py`

```python
from app.api.orders import router as orders_router

# inside create_app(), next to the existing include_router calls:
app.include_router(orders_router)
```

### Keep `async def` handlers free of blocking calls

An `async def` handler shares one event loop with every other request in its
worker. A blocking call inside it freezes all of them, health checks included,
and a loop blocked for longer than `GUNICORN_TIMEOUT` gets the worker killed.

```python
# Wrong: a synchronous call inside async def blocks the whole worker
@router.get("/report")
async def report():
    return requests.get(REPORT_URL).json()


# Right, option 1: use an async client inside async def
@router.get("/report")
async def report():
    response = await http_client.get(REPORT_URL)   # created in lifespan, see step 6
    return response.json()


# Right, option 2: a plain def; FastAPI runs it in a thread pool
@router.get("/report")
def report():
    return requests.get(REPORT_URL).json()
```

[PRODUCTION.md](PRODUCTION.md) has the details.

### Test it: `tests/test_orders.py`

```python
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_create_order():
    response = client.post("/orders", json={"customer": "Ana", "quantity": 2})
    assert response.status_code == 201
    assert response.json()["status"] == "created"


def test_create_order_rejects_zero_quantity():
    response = client.post("/orders", json={"customer": "Ana", "quantity": 0})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
```

Errors use the template's envelope (`{"error": {...}}`), not FastAPI's default
`{"detail": ...}`.

Validation errors never repeat the submitted value, **unless you put it in the
message yourself**. A validator that raises `ValueError(f"bad token {value}")`
sends that text back to the client, so keep such messages free of the input.

To test behavior that depends on configuration, build an app of its own instead
of using the shared one:

```python
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def test_docs_can_be_disabled():
    # ENABLE_METRICS=False: Prometheus metrics cannot be registered twice
    app = create_app(Settings(ENABLE_DOCS=False, ENABLE_METRICS=False))
    assert TestClient(app).get("/docs").status_code == 404
```

## 6. Add a readiness check

When your service depends on a database, cache or another API, let `/readyz`
report it. A failing check makes `/readyz` return `503`, so a load balancer
stops sending traffic, while `/livez` stays `200` so the container is not
restarted for a dependency outage.

```python
# app/api/checks.py
async def database_ok() -> bool:
    return await db.ping()      # your own dependency
```

```python
# app/main.py, inside create_app()
from app.api.checks import database_ok
from app.core.health_router import register_check

register_check("database", database_ok)
```

Each check has a 2-second timeout. A check that raises, times out or returns
`False` is reported as `failing` in both `/readyz` and `/healthz`.

### Open and close resources with `lifespan`

Database pools, HTTP clients and similar resources need to be opened when a
worker starts and closed when it stops. FastAPI's `lifespan` is the place for
that. In `app/main.py`:

```python
from contextlib import asynccontextmanager


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Runs once per worker process, before the first request.
    app.state.db = await create_pool(...)           # your own resource
    register_check("database", app.state.db.ping)   # readiness (see above)
    yield
    # Runs when the worker is told to stop, within GUNICORN_GRACEFUL_TIMEOUT.
    await app.state.db.close()


# then pass it where the application is created, inside create_app():
app = FastAPI(..., lifespan=lifespan)
```

Every worker opens its own pool, so the number of database connections is
workers x instances x pool size. Keep that below the database's limit; see
[PRODUCTION.md](PRODUCTION.md).

## 7. Add a setting

1. Add a field to `Settings` in `app/core/config.py`:

   ```python
   PAYMENTS_URL: str = "http://localhost:9000"
   ```

2. Document it in `.env.example` (no spaces or quotes in values).
3. Use it through the shared instance:

   ```python
   from app.core.config import settings

   settings.PAYMENTS_URL
   ```

Settings are validated when the service starts: a wrong value (an unknown
`LOG_LEVEL`, a `WEB_CONCURRENCY` that is not a number) stops it with a message
that names the problem, instead of being silently ignored. Give your own
settings types such as `Literal[...]` or `int` so they get the same treatment.

Do not put secrets in `.env.example`. In the GitLab pipeline example you can
supply real values as a CI/CD variable of type **File** named `ENV_FILE`; see
[DEPLOYMENT.md](DEPLOYMENT.md).

## 8. Add a dependency

Dependencies are pinned. Edit the `.in` file and recompile instead of editing
the `.txt` files by hand:

```bash
# add the package to requirements.in (runtime) or requirements-dev.in (tests/tools)
pip install uv
uv pip compile requirements.in --universal --python-version 3.12 -o requirements.txt
uv pip compile requirements-dev.in --universal --python-version 3.12 -c requirements.txt -o requirements-dev.txt
pip install -r requirements-dev.txt
```

`requirements.txt` is what the Docker image installs, so it must not contain
test or lint tools.

## 9. Run the quality gates

```bash
black .                          # format
flake8 .                         # lint
pytest --cov=app --cov-report=term-missing
```

The pipelines run the same checks with `sh scripts/ci-test.sh`, inside a
Python 3.12 container so results do not depend on the CI host.

## 10. Build and run in Docker

```bash
cp .env.example .env             # if you have not already
sh scripts/ci-build.sh latest
sh scripts/deploy.sh latest
curl -i http://localhost:8005/livez
docker logs fastapi-production-template --tail 15     # use your own IMAGE_NAME
```

`deploy.sh` needs an explicit image tag. It stops the old container gracefully,
waits for the new one's health check, and rolls back to the previous image if it
does not become healthy. See [DEPLOYMENT.md](DEPLOYMENT.md) for updates,
rollbacks and using your own CI.

More CPU or memory is a settings change (`DOCKER_CPUS`, `DOCKER_MEMORY` in
`.env`), and the worker count follows the CPU limit automatically. Running
more instances is covered in
[Scaling](DEPLOYMENT.md#scaling).

## 11. Before you go live

- [ ] Replace or delete the sample `/items` endpoint and its tests.
- [ ] Set `ENVIRONMENT`, `APP_NAME` and `APP_VERSION` in your deployment settings.
- [ ] Decide on `ENABLE_DOCS` and `ENABLE_METRICS` for production, and restrict
      `/metrics`, `/healthz` and `/readyz` at the network level if they should
      not be public.
- [ ] Set `ALLOWED_ORIGINS` if a browser front-end on another origin will call
      the API.
- [ ] Set `ENABLE_HSTS=true` only if the service is served over HTTPS.
- [ ] Register readiness checks for every real dependency.
- [ ] Review the CI example: runner tags, branch rules and the deploy target are
      specific to the setup it was written for.
- [ ] Delete the CI example you do not use.
- [ ] Size CPU and memory for your traffic (see [Scaling](DEPLOYMENT.md#scaling)).
- [ ] Start the service and read the log for warnings (docs enabled in
      production, a `*` origin in `ALLOWED_ORIGINS`).
- [ ] Check that `LICENSE` (copyright holder and terms) fits your project.
