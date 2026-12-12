# Deployment

> **The pipeline in this repository is an example, not a requirement.**
> `.gitlab-ci.yml` was written for one specific setup: a GitLab runner using the
> *shell* executor on a Linux server that has Docker installed. Your
> infrastructure will differ (other CI, registry-based deploys, Kubernetes,
> managed platforms), so adapt it. The three scripts in `scripts/` are portable
> to any Linux host with Docker, and everything below works without any CI.

## Contents

- [What is portable and what is not](#what-is-portable-and-what-is-not)
- [Deploying without CI/CD](#deploying-without-cicd)
- [Scaling](#scaling)
- [Settings](#settings)
- [Server housekeeping](#server-housekeeping)
- [GitLab pipeline notes](#gitlab-pipeline-notes)
- [Using another CI system](#using-another-ci-system)

## What is portable and what is not

| Piece | Portable? | Notes |
|---|---|---|
| `scripts/ci-test.sh` | Yes | Runs black, flake8 and pytest inside `python:3.12-slim`. Needs Docker only. |
| `scripts/ci-build.sh` | Yes | Builds and tags the image. |
| `scripts/deploy.sh` | Same host | Replaces the container on the Docker host it runs on, after validating its inputs, and rolls back if the new container does not become healthy. For remote hosts, run it over SSH or push the image to a registry first. |
| `.gitlab-ci.yml` | No | Example wiring of the three scripts. Runner tags, branch rules and the deploy target are specific to the original environment. |

Two more options belong to the scripts: `ci-build.sh` only moves the `latest` tag
when you pass `TAG_LATEST=1`, and `ci-test.sh` runs in `python:3.12-slim` unless
you set `PYTHON_IMAGE`. If you change the Python version there, change it in the
Dockerfile and recompile the lock files for the same version.

## Deploying without CI/CD

You need a Linux host with Docker. Pick the option that matches what that host
can reach.

| Option | Use it when | The server needs |
|---|---|---|
| A. Build on the server with Git | The server can reach your Git repository | Git, Docker |
| B. Build on the server from an archive | The server cannot reach Git, but you can copy files to it | Docker |
| C. Build elsewhere, ship the image | You prefer to build once and run the same image everywhere | Docker (and a registry, or SSH) |

### Option A: build on the server with Git

```bash
# 1. Get the code
git clone <repository-url> fastapi-production-template
cd fastapi-production-template

# 2. Configure (keep values free of spaces and quotes, see .env.example)
cp .env.example .env
chmod 600 .env
nano .env

# 3. Build the image
sh scripts/ci-build.sh latest

# 4. Start (or replace) the container
sh scripts/deploy.sh latest
```

### Option B: build on the server from an archive

On your workstation, inside the repository:

```bash
git archive --format=tar.gz -o app.tar.gz HEAD
scp app.tar.gz user@server:/tmp/
```

`git archive` contains only tracked files: no `.git` folder, no `.venv`, no
`.env`. On the server:

```bash
mkdir -p ~/fastapi-production-template
tar -xzf /tmp/app.tar.gz -C ~/fastapi-production-template
cd ~/fastapi-production-template
cp .env.example .env && chmod 600 .env && nano .env
sh scripts/ci-build.sh 1.0.0
sh scripts/deploy.sh 1.0.0
rm /tmp/app.tar.gz
```

### Option C: build elsewhere, ship the image

Build once on any machine with Docker (your laptop, a build server), then run
that exact image on one or more servers.

**Through a registry:**

```bash
# Build machine
export IMAGE_NAME=registry.example.com/team/fastapi-production-template
docker login registry.example.com
sh scripts/ci-build.sh 1.0.0
docker push $IMAGE_NAME:1.0.0

# Server: only scripts/deploy.sh and a settings file are needed, not the source
docker login registry.example.com
IMAGE_NAME=registry.example.com/team/fastapi-production-template sh scripts/deploy.sh 1.0.0
```

The container name defaults to the last part of `IMAGE_NAME`
(`fastapi-production-template` here). Docker pulls the image automatically if it
is not present locally.

**Without a registry, over SSH:**

```bash
docker save fastapi-production-template:1.0.0 | gzip | ssh user@server "gunzip | docker load"
ssh user@server "cd ~/deploy && sh scripts/deploy.sh 1.0.0"
```

(`~/deploy` holds `scripts/deploy.sh`, `.env.example` and your `.env`.)

### What `deploy.sh` does

It needs an explicit image tag (`sh scripts/deploy.sh <tag>`), so it can never
deploy "whatever `latest` happens to be". In order:

1. Reads the settings file **without executing it**, so a space, a quote or `$(...)` in
   a value cannot break or hijack the deployment. Invalid values (a port that is
   not a number, a memory limit like `2 GB`) are rejected with a clear message.
2. Checks that the image exists, pulling it if it is not local, **before** touching
   the running container. A mistyped tag costs no downtime.
3. Stops the old container gracefully. In-flight requests get up to `STOP_TIMEOUT`
   seconds (default: Gunicorn's graceful timeout plus 5) instead of being killed.
4. Starts the new container with CPU and memory limits and log rotation.
5. Waits for the health check. It stops waiting early if the container exits or
   crash-loops. If the new container does not become healthy, it rolls back to the
   image the previous container was running, prints the new container's logs, and
   exits non-zero so the pipeline fails.

Optional settings, from the environment or the settings file:

| Setting | Default | Meaning |
|---|---|---|
| `STOP_TIMEOUT` | graceful timeout + 5 | Seconds the old container gets to finish requests |
| `LOG_MAX_SIZE`, `LOG_MAX_FILES` | `10m`, `3` | Log rotation (only for the `json-file` and `local` log drivers) |

Optional environment variables: `ROLLBACK=0` disables the rollback,
`REQUIRE_ENV_FILE=1` fails instead of creating the settings file from
`.env.example`, and `HEALTH_RETRIES` changes how long it waits (20 polls of 3
seconds).

### Verify

```bash
docker ps --filter name=fastapi-production-template      # STATUS: healthy
docker logs fastapi-production-template --tail 15        # one JSON object per line
curl -i http://localhost:8005/livez                      # 200 + security headers
curl -s http://localhost:8005/readyz
curl -s http://localhost:8005/metrics | head
```

Replace `8005` with the `HOST_PORT` from your `.env`. The container always
listens on 8000 internally. `deploy.sh` also waits for the container's health
check and prints the last log lines if it does not become healthy.

### Update

Use a new tag for every release, so the previous one stays available for
rollback.

```bash
# Option A
git pull
sh scripts/ci-build.sh "$(git rev-parse --short HEAD)"
sh scripts/deploy.sh "$(git rev-parse --short HEAD)"

# Options B and C: repeat the steps with a new tag, for example 1.0.1
```

The deploy replaces the container in place, so there is a few seconds of
downtime per release. To avoid it, run several instances behind a load balancer
and update them one at a time (see [Horizontal scaling](#horizontal-more-instances)).

### Roll back

A failed deployment rolls back by itself (see above). To go back to an older
release on purpose:

```bash
docker images fastapi-production-template      # list available tags
sh scripts/deploy.sh <previous-tag>
```

### Stop and remove

```bash
docker stop fastapi-production-template
docker rm fastapi-production-template          # the container only; images stay
```

The container uses `--restart unless-stopped`, so it comes back after a server
reboot unless you stopped it on purpose.

## Scaling

### Where the numbers live

The "2 CPUs" of the example deployment is a setting, not a hard-coded limit:

| What | Where to set it | Default |
|---|---|---|
| CPU limit | `DOCKER_CPUS` in `.env` (applied with `docker run --cpus`) | `2.0` |
| Memory limit | `DOCKER_MEMORY` in `.env` (applied with `docker run --memory`) | `1g` |
| Worker processes | `WEB_CONCURRENCY` in `.env` (optional) | the container's CPU limit, minimum 2 |
| Published port | `HOST_PORT` in `.env` | `8005` |

The defaults also appear as fallbacks inside `scripts/deploy.sh`. At startup,
`gunicorn.conf.py` reads the container's CPU limit and starts one worker per
CPU (never fewer than two), so **raising the CPU limit automatically raises the
number of workers**. Fractional limits are rounded up (`1.5` gives 2 workers).

Without any CPU limit (for example a hand-written `docker run`), the container
sees every core of the host. The template then starts at most 4 workers and logs
a warning when it starts, because one per core would mean 32 full copies of the
application on a 32-core server. `deploy.sh` always sets a limit. When you start
the image yourself, pass `--cpus` (a limit is respected even above 4) or set
`WEB_CONCURRENCY`.

### Vertical: more resources for one container

Edit the settings file and redeploy. No rebuild is needed, because the limits
are runtime options:

```bash
# .env
DOCKER_CPUS=4.0
DOCKER_MEMORY=2g
```

```bash
sh scripts/deploy.sh <current-tag>
```

Check the result:

```bash
docker logs fastapi-production-template | grep -c "Booting worker"     # expect 4
docker inspect -f 'cpus={{.HostConfig.NanoCpus}} memory={{.HostConfig.Memory}}' fastapi-production-template
#   cpus=4000000000 means 4 CPUs; memory is in bytes (2147483648 = 2 GiB)
docker stats --no-stream fastapi-production-template
```

Things to keep in mind:

- Every worker is a separate process with its own copy of the application, so
  memory grows with the worker count. Run `docker stats` under realistic load,
  then raise `DOCKER_MEMORY` or lower `WEB_CONCURRENCY` if usage approaches the
  limit.
- One worker per CPU is the default. Set `WEB_CONCURRENCY` explicitly only after
  measuring (for example, handlers that block or burn CPU may benefit from more
  workers, while tight memory argues for fewer).
- `--cpus` is a quota, not core pinning: the container can run on any core but
  cannot use more than its share.
- The GitLab example reads its settings from the committed `.env.example` (or
  from an `ENV_FILE` variable, see below), so change the values there and re-run
  the deploy job.

### Horizontal: more instances

The service keeps no state of its own, so you can run several copies of the same
image behind a load balancer. This holds as long as your own code keeps its state
outside the container (database, cache, object storage). In-memory state also
exists once per worker, not only once per instance, and connection pools multiply
by workers and instances: see [PRODUCTION.md](PRODUCTION.md).

**Several instances on one host.** Give each instance its own settings file
(with a different `HOST_PORT`) and container name:

```bash
cp .env .env.b && sed -i 's/^HOST_PORT=.*/HOST_PORT=8006/' .env.b
CONTAINER_NAME=fastapi-production-template-b ENV_FILE=.env.b sh scripts/deploy.sh <tag>
```

A reverse proxy then balances between them. Example for nginx (adapt to your
proxy; not part of the template):

```nginx
upstream api {
    server 127.0.0.1:8005;
    server 127.0.0.1:8006;
}
```

**Several hosts.** Push the image to a registry (Option C), run the same
settings on each host, and put a load balancer in front.

Operational notes:

- Use `/readyz` for the load balancer's health check (it returns `503` when a
  dependency check fails), and `/livez` to decide whether to restart a
  container.
- Replace instances one at a time to update without downtime.
- Each instance exposes its own `/metrics`; add every instance as a Prometheus
  target.

### Orchestrators (Kubernetes and similar)

The image works unchanged: the same environment variables, port 8000, and the
three probes. For example, in a Kubernetes container spec:

```yaml
livenessProbe:
  httpGet: { path: /livez, port: 8000 }
readinessProbe:
  httpGet: { path: /readyz, port: 8000 }
resources:
  limits: { cpu: "2", memory: 1Gi }
```

The worker count follows the CPU *limit*, because that is what the container
runtime turns into a cgroup quota. If you set only requests and no limit, the
template cannot see a quota and falls back to at most 4 workers (with a warning in
the log), so set `WEB_CONCURRENCY` explicitly in that case.

## Settings

All settings live in `.env` (see `.env.example` for descriptions). Deployment
settings (`HOST_PORT`, `DOCKER_CPUS`, `DOCKER_MEMORY`) are read by
`deploy.sh`; the rest is passed to the application. Behind a TLS-terminating
reverse proxy, also review `ENABLE_HSTS` and `ROOT_PATH`.

For the deployment settings, an environment variable of the same name takes
precedence over the file, for example `HOST_PORT=8006 sh scripts/deploy.sh <tag>`.

The application validates its settings at startup. An invalid value (an unknown
`LOG_LEVEL`, a `WEB_CONCURRENCY` that is not a number) makes the container exit
with a message that names the problem. `deploy.sh` notices the exit, prints the
container's logs and rolls back, so a bad settings file cannot take the service
down; read the printed logs to see which value to fix.

To keep settings outside the repository, point `ENV_FILE` at a file of your
choice:

```bash
ENV_FILE=/etc/fastapi-production-template.env sh scripts/deploy.sh latest
```

## Server housekeeping

Deployments leave things behind. Clean them up periodically:

```bash
docker images fastapi-production-template     # old tags accumulate, one per release
docker rmi fastapi-production-template:<old-tag>
docker image prune                            # dangling layers
docker container prune                        # stopped containers
```

Keep at least the previous tag so you can roll back.

Container logs are rotated by `deploy.sh` (10 MB, 3 files) when Docker uses its
default log driver. With another driver (journald, syslog, ...) the script says
so and leaves rotation to the Docker daemon's configuration; without any rotation
the logs grow until the disk is full.

Prometheus metric files are named after a worker slot, so recycling workers does
not make their number grow: expect a few files per metric type for each worker.
If the count keeps climbing, see
[PRODUCTION.md](PRODUCTION.md#8-upkeep-known-limitations-to-plan-for):

```bash
docker exec fastapi-production-template sh -c 'ls /tmp/prometheus_multiproc | wc -l'
```

Source and Git data on the server:

- Options B and C leave no Git data on the server at all. Option A leaves a full
  checkout, including the `.git` folder with the repository history. If the
  server should not hold that, switch to B or C.
- If you want to remove an Option A checkout, keep your settings first:
  `cp .env /etc/fastapi-production-template.env`, then run future deploys with
  `ENV_FILE=/etc/fastapi-production-template.env` and `scripts/deploy.sh` from a
  copy of the scripts, and delete the checkout.
- Delete uploaded archives (`rm /tmp/app.tar.gz`), and keep the settings file
  readable only by the deploying user (`chmod 600 .env`).

For cleaning Git files and template leftovers in a new project (the `.git`
folder, the CI example you do not use, what to do with the tests), see step 1 of
[QUICKSTART.md](QUICKSTART.md).

## GitLab pipeline notes

- Runner: shell executor on a Linux host, with the runner user in the `docker`
  group. No Python is needed on the host; tests run in a container.
- The `deploy` job runs only on the default branch and calls
  `scripts/deploy.sh` with the commit's short SHA as the tag. It sits in a
  `resource_group`, so two pipelines can never deploy at the same time.
- The build job tags images by commit only. `latest` is never retagged by the
  pipeline.
- The workspace is clean on every run, so `deploy.sh` creates `.env` from the
  committed `.env.example`. Change CPU, memory and other settings in
  `.env.example`, or supply your own file (next point).
- To keep real configuration out of the repository, create a CI/CD variable
  named `ENV_FILE` of type **File** (Settings > CI/CD > Variables) containing
  your settings. GitLab writes it to a temporary file and exports its path, which
  `deploy.sh` then uses automatically.
- Docker-in-Docker runners need changes: `ci-test.sh` bind-mounts the checkout,
  which a separate Docker daemon cannot see.

## Using another CI system

Call the same scripts from your pipeline. `.github/workflows/ci.yml` is a
complete GitHub Actions example for validate and build:

```yaml
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: sh scripts/ci-test.sh
```

Add a deploy step that fits your environment (SSH to a host, push to a
registry, `kubectl`, and so on).
