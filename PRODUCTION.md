# Running in production

The [README](README.md) describes what the template does. This page covers what
it does **not** do, and the traps that appear once the service meets real
traffic, real data and a reverse proxy. Read it before the go-live checklist in
[QUICKSTART.md](QUICKSTART.md).

## Contents

1. [State lives per worker and per instance](#1-state-lives-per-worker-and-per-instance)
2. [Databases and connection pools](#2-databases-and-connection-pools)
3. [Blocking code and the event loop](#3-blocking-code-and-the-event-loop)
4. [What the template does not include](#4-what-the-template-does-not-include)
5. [Behind a reverse proxy](#5-behind-a-reverse-proxy)
6. [Secrets](#6-secrets)
7. [Supply chain and image hardening](#7-supply-chain-and-image-hardening)
8. [Upkeep: known limitations to plan for](#8-upkeep-known-limitations-to-plan-for)

## 1. State lives per worker and per instance

Gunicorn starts several worker processes, and each one imports the application
and has its own memory. With several containers behind a load balancer, there are
several more. "Stateless service" therefore has a precise meaning: **nothing that
must be shared may live in process memory.**

| Kind of data | Works? | What to do |
|---|---|---|
| Read-only data loaded at startup (lookup tables, configuration files, a model) | Yes | Every worker loads its own copy, so memory is workers x size. Size the container for it. |
| Counters, sessions, rate-limit state, caches that change | No | Each worker sees only its own copy. Use a shared store (Redis, the database). |
| A "refresh" endpoint that reloads an in-memory cache | **Trap** | The request reaches **one** worker. The others, and every other instance, keep serving the old data. |

If you need a refreshable cache, pick a mechanism that reaches every worker:

- a short time-to-live, so each worker reloads on its own;
- a version stamp in a shared store that each worker compares periodically;
- a pub/sub channel (for example Redis) that tells every worker to reload;
- or simply redeploying, when the data changes rarely.

Whichever you choose, a refresh must keep serving the last valid data if the
reload fails, and `/readyz` should report a worker as not ready until its first
load has succeeded.

## 2. Databases and connection pools

Each worker opens its own pool (see the `lifespan` example in QUICKSTART). The
number of connections the database sees is:

```text
workers x instances x (pool size + overflow)   must stay below   the database's connection limit
```

For example, 4 workers x 3 instances x 10 connections is 120 connections, and a
rolling update briefly runs old and new containers side by side. If the total is
too high, shrink the pools or put a pooler (PgBouncer or similar) in front.

Also:

- Open connections in `lifespan`, never at import time, so a failure is reported
  at startup instead of breaking the import.
- Run database migrations as a separate step before deploying. If every worker
  of every instance migrated at startup, they would race each other.

## 3. Blocking code and the event loop

An `async def` handler runs on an event loop shared by every request in that
worker. A blocking call inside it (a synchronous database driver, `requests`,
`time.sleep`, heavy computation) stops **all** requests on that worker until it
returns, including its health checks.

- Inside `async def`, use async libraries (an async HTTP client, an async
  database driver).
- For code that has to block, declare the handler with plain `def`: FastAPI runs
  it in a thread pool.
- Heavy computation belongs in a background worker or queue, not in a request.

Gunicorn's worker heartbeat runs on the same loop. A loop blocked for longer
than `GUNICORN_TIMEOUT` (60 s by default) gets the worker killed and restarted,
and the requests it was serving are lost.

## 4. What the template does not include

| Missing | Why it matters | Where to add it |
|---|---|---|
| Authentication and authorization | Every endpoint is public. | FastAPI dependencies (`Depends`) in `app/api/`, or at the proxy or API gateway. |
| Rate limiting | Nothing stops abuse or a client stuck in a retry loop. | The proxy (nginx `limit_req`), or a library backed by a shared store. |
| Request body size limit | The application reads JSON bodies into memory, and no limit is configured. | The proxy (nginx `client_max_body_size`). |
| TLS | The container speaks plain HTTP. | Terminate it at the proxy or load balancer. |
| Database layer and migrations | The template stores nothing. | Choose an ORM and a migration tool; see section 2. |
| Tracing | No distributed tracing. | OpenTelemetry. |
| Alerts and dashboards | Metrics are exposed, but nothing consumes them. | Prometheus alert rules and Grafana dashboards. |

## 5. Behind a reverse proxy

Most production setups put nginx, Traefik or a cloud load balancer in front of
the container. Things to set up there:

- **TLS.** Terminate it at the proxy and turn on `ENABLE_HSTS=true` only then.
- **Path prefix.** If the proxy serves the app under `/api`, set `ROOT_PATH=/api`.
- **Client IP and scheme.** Uvicorn only trusts `X-Forwarded-For` and
  `X-Forwarded-Proto` from trusted addresses, and by default that is the loopback
  address only. In Docker the proxy reaches the container from the bridge gateway
  (often `172.17.0.1`), so the access log shows the proxy's address instead of the
  client's. Set `FORWARDED_ALLOW_IPS` to the proxy's address. Use `*` only when
  the container is reachable **only** through the proxy: otherwise any client can
  forge these headers.

  To find the gateway address and to check that it works:

  ```bash
  docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}'
  curl -H "X-Forwarded-For: 203.0.113.9" http://localhost:8005/livez
  docker logs --tail 2 <container>     # the access line should show 203.0.113.9
  ```

  Behavior can differ between Gunicorn and Uvicorn versions, so run that check
  after setting the variable and after upgrades.
- **Limits.** Set the maximum body size, timeouts (keep the proxy's read timeout
  at or above `GUNICORN_TIMEOUT`) and rate limits at the proxy.
- **Restrict operational endpoints.** `/metrics`, `/healthz`, `/readyz` and the
  API docs should not be public. Example for nginx (not tested with this
  template; adapt it):

  ```nginx
  location = /metrics {
      allow 10.0.0.0/8;      # your Prometheus server's network
      deny all;
      proxy_pass http://api;
  }
  ```
- **The `server: uvicorn` header.** nginx replaces it with its own `Server`
  header by default, and `server_tokens off;` hides the version.

## 6. Secrets

- Never put secrets in `.env.example`, in the repository or in the image.
- Values passed with `--env-file` are visible to anyone who can run
  `docker inspect` on the host, and to the process itself in its environment.
- Better options: a GitLab CI/CD variable of type **File** (see DEPLOYMENT.md)
  with restricted permissions, or your platform's secret store (Kubernetes
  secrets, Docker secrets, a vault) mounted as files. `pydantic-settings` can
  read files from a directory through its `secrets_dir` option.
- Do not log settings objects, and rotate a secret that has ever been committed.

## 7. Supply chain and image hardening

- **Pins.** Python dependencies are pinned in `requirements.txt`. The base image
  (`python:3.12-slim`) is not: pin it to a patch version or a digest, and let a
  bot propose updates. `.github/dependabot.yml` does this on GitHub (pip, Docker
  and GitHub Actions); on GitLab use Renovate.
- **Scanning.** The pipeline does not scan. Consider `pip-audit -r requirements.txt`
  for dependencies and an image scanner such as Trivy or Grype.
- **Optional runtime hardening.** The service writes only to `/tmp` (metric
  files) and `/dev/shm` (Gunicorn's heartbeat). That should allow
  `--read-only --tmpfs /tmp --cap-drop ALL` on `docker run`. This has **not** been
  tested with the template: try it on a spare container first, and check
  `docker logs` and `/metrics` afterwards.

## 8. Upkeep: known limitations to plan for

**Metric files and worker slots.** In multiprocess mode every worker writes its
own metric files, and the counters of a worker that has been recycled have to be
kept: deleting them would make the service's totals go backwards. By default
`prometheus_client` names the files after the process ID, so every recycled
worker used to leave a new set behind. A test with `MAX_REQUESTS=50` produced 66
files from 600 requests.

The template now names the files after a small **slot** number instead (see
`pre_fork` and `post_fork` in `gunicorn.conf.py`). The replacement for a recycled
worker takes the slot, and with it the files, of the worker it replaces and keeps
counting from the same totals. The directory therefore holds one file per metric
type per slot, however often workers restart; it can briefly hold a few more
while old and new workers overlap, for example during a reload. To watch it:

```bash
docker exec <container> sh -c 'ls /tmp/prometheus_multiproc | wc -l'
```

Expect a small, stable number: one file per metric type per worker at most. To
check the effect on a spare container, repeat the experiment that motivated the
change: `--cpus=2 -e MAX_REQUESTS=50 -e MAX_REQUESTS_JITTER=0`, then 600
requests. Always give that container a CPU limit: without one it sees every core
of the host. That is what happened in the original runs (32 workers on a 32-core
server); the template now caps that fallback at 4 workers. There, the 66 files before the
change (13 counter, 40 histogram, 13 summary) became 44 after it (6 counter, 32
histogram, 6 summary) while the request counter still read 600.0. The 32
histogram files are simply the 32 workers; the recycled workers added none. With
a limit of 2 you should see six files or fewer.

Two things to know:

- `prometheus_client` documents that the identifier may be any function that
  returns distinct values for processes running at the same time, and the slots
  guarantee that. Replacing `values.ValueClass` is, however, an internal
  interface of the library. `tests/test_gunicorn_conf.py` exercises it against
  the real library, so run the suite whenever you upgrade `prometheus-client`.
- If you ever have to back the change out, remove the `pre_fork`, `post_fork`
  and `child_exit` hooks and set `MAX_REQUESTS=0` (no recycling, so no growth,
  but also no protection against slow memory leaks).

**Recycling can drop a request.** With `MAX_REQUESTS` set, a worker retires
after that many requests. A connection it has already accepted, but has not
started to serve, can be closed without any response: curl reports exit code 52
("empty reply from server"). That fits how Uvicorn shuts a worker down, but it
was inferred from the behavior and not verified in the source.

It was measured on the server with `--cpus=2`, `MAX_REQUESTS=50` and a single
client sending 600 requests per run, 15 runs in all (about ten recycles per run):

| Image | Runs with a lost request | Requests lost |
|---|---|---|
| Current image | 2 of 5 | 3 of 3000 |
| Current image, metrics off | 2 of 5 | 2 of 3000 |
| Image from before the slot change and the `uvicorn-worker` switch | 4 of 5 | 7 of 3000 |

All three lose requests, so this comes from request-count recycling, not from
the slots or the worker class. The samples are too small to rank the images
against each other. The request counter equalled the number of answered requests
in every run, so metrics stay exact.

Overall that is roughly one lost request in 750 with a recycle every 50 requests,
or about one per twelve recycles. At the default of 1000 requests per worker a
service recycles about once per thousand requests, which works out to
something like one lost request in ten thousand or more for a client like this
one. Concurrent traffic has more connections in flight at the moment a worker
retires, so measure with your own load. Your options:

- let the reverse proxy retry idempotent requests on connection errors (for
  nginx, see `proxy_next_upstream`); clients should handle a dropped connection
  anyway;
- raise `MAX_REQUESTS`, which makes recycles proportionally rarer;
- set `MAX_REQUESTS=0` to turn recycling off, trading the dropped requests for
  no protection against slow memory leaks.

**Gunicorn worker class.** The template uses `uvicorn_worker.UvicornWorker` from
the separate `uvicorn-worker` package, which replaces Uvicorn's deprecated
`uvicorn.workers` module. It is an extra dependency with its own minimum Uvicorn
version, so keep it updated together with Uvicorn.
