#!/bin/sh
# Start (or replace) the container on the Docker host this script runs on.
#
# Usage:  sh scripts/deploy.sh <image-tag>
#
# In order, it:
#   1. reads the settings file WITHOUT executing it (no `source`)
#   2. checks the image exists, pulling it if needed, BEFORE touching the running
#      container, so a mistyped tag costs no downtime
#   3. stops the old container gracefully, so in-flight requests can finish
#   4. starts the new one with CPU/memory limits and log rotation
#   5. waits until it is healthy; if it stops, crash-loops or never becomes
#      healthy, rolls back to the previous image and exits non-zero
#
# Settings (environment variable > settings file > default):
#   HOST_PORT      port published on the host                 (8005)
#   DOCKER_CPUS    CPU limit                                   (2.0)
#   DOCKER_MEMORY  memory limit                                (1g)
#   LOG_MAX_SIZE   rotate container logs at this size          (10m)
#   LOG_MAX_FILES  rotated log files to keep                   (3)
#   STOP_TIMEOUT   seconds the old container gets to finish    (graceful timeout + 5)
#
# Other environment variables:
#   IMAGE_NAME        image to run (default: fastapi-production-template). May
#                     include a registry path, e.g. registry.example.com/team/app
#   CONTAINER_NAME    container name (default: last path segment of IMAGE_NAME).
#                     Set it to run several instances on one host.
#   ENV_FILE          settings file (default: .env)
#   REQUIRE_ENV_FILE  1 = fail instead of creating the file from .env.example
#   ROLLBACK          0 = do not roll back to the previous image on failure
#   HEALTH_RETRIES    health polls of POLL_INTERVAL seconds each (20 x 3 s)
set -eu

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

IMAGE_NAME="${IMAGE_NAME:-fastapi-production-template}"
CONTAINER_NAME="${CONTAINER_NAME:-$(basename "$IMAGE_NAME")}"
TAG="${1:-}"
if [ -z "$TAG" ]; then
  fail "missing image tag. Usage: sh scripts/deploy.sh <image-tag>"
fi
IMAGE="$IMAGE_NAME:$TAG"

ENV_FILE="${ENV_FILE:-.env}"
ROLLBACK="${ROLLBACK:-1}"
REQUIRE_ENV_FILE="${REQUIRE_ENV_FILE:-0}"
HEALTH_RETRIES="${HEALTH_RETRIES:-20}"
POLL_INTERVAL="${POLL_INTERVAL:-3}"

# ---------------------------------------------------------------------------
# 1. Settings: read, never execute
# ---------------------------------------------------------------------------
if [ ! -f "$ENV_FILE" ]; then
  if [ "$REQUIRE_ENV_FILE" = "1" ]; then
    fail "settings file $ENV_FILE not found (REQUIRE_ENV_FILE=1)"
  fi
  echo "WARNING: $ENV_FILE not found, creating it from .env.example (defaults only)"
  cp .env.example "$ENV_FILE"
fi

# Value of KEY in the settings file. The last assignment wins, like with
# `docker run --env-file`. Carriage returns from Windows editors are dropped.
env_value() {
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '\r'
}

# setting KEY ENVIRONMENT_VALUE DEFAULT: environment > settings file > default
setting() {
  if [ -n "$2" ]; then
    echo "$2"
    return 0
  fi
  value=$(env_value "$1")
  echo "${value:-$3}"
}

HOST_PORT=$(setting HOST_PORT "${HOST_PORT:-}" 8005)
DOCKER_CPUS=$(setting DOCKER_CPUS "${DOCKER_CPUS:-}" 2.0)
DOCKER_MEMORY=$(setting DOCKER_MEMORY "${DOCKER_MEMORY:-}" 1g)
LOG_MAX_SIZE=$(setting LOG_MAX_SIZE "${LOG_MAX_SIZE:-}" 10m)
LOG_MAX_FILES=$(setting LOG_MAX_FILES "${LOG_MAX_FILES:-}" 3)

# The stop timeout has to exceed Gunicorn's graceful timeout, otherwise Docker
# would kill workers that are still finishing requests.
GRACEFUL=$(env_value GUNICORN_GRACEFUL_TIMEOUT)
GRACEFUL="${GRACEFUL:-30}"
case "$GRACEFUL" in '' | *[!0-9]*) fail "GUNICORN_GRACEFUL_TIMEOUT must be a number, got '$GRACEFUL'" ;; esac
STOP_TIMEOUT=$(setting STOP_TIMEOUT "${STOP_TIMEOUT:-}" "$((GRACEFUL + 5))")

# Clear messages here beat a cryptic `docker run` error later.
case "$HOST_PORT" in '' | *[!0-9]*) fail "HOST_PORT must be a number, got '$HOST_PORT'" ;; esac
case "$DOCKER_CPUS" in '' | *[!0-9.]*) fail "DOCKER_CPUS must be a number like 2.0, got '$DOCKER_CPUS'" ;; esac
case "$LOG_MAX_FILES" in '' | *[!0-9]*) fail "LOG_MAX_FILES must be a number, got '$LOG_MAX_FILES'" ;; esac
case "$STOP_TIMEOUT" in '' | *[!0-9]*) fail "STOP_TIMEOUT must be a number, got '$STOP_TIMEOUT'" ;; esac
echo "$DOCKER_MEMORY" | grep -Eiq '^[0-9]+[bkmg]?$' ||
  fail "DOCKER_MEMORY must look like 512m or 2g, got '$DOCKER_MEMORY'"
echo "$LOG_MAX_SIZE" | grep -Eiq '^[0-9]+[kmg]?$' ||
  fail "LOG_MAX_SIZE must look like 10m, got '$LOG_MAX_SIZE'"

# ---------------------------------------------------------------------------
# 2. The image must exist before anything is stopped
# ---------------------------------------------------------------------------
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "Image $IMAGE not found locally, trying to pull it..."
  docker pull "$IMAGE" ||
    fail "image $IMAGE does not exist locally and could not be pulled. Build it first: sh scripts/ci-build.sh $TAG"
fi

# Docker's default log driver never rotates: logs grow until the disk is full.
# The rotation options only exist for the json-file and local drivers.
LOG_DRIVER=$(docker info -f '{{.LoggingDriver}}' 2>/dev/null || echo unknown)
LOG_OPTS=""
case "$LOG_DRIVER" in
  json-file | local)
    LOG_OPTS="--log-opt max-size=$LOG_MAX_SIZE --log-opt max-file=$LOG_MAX_FILES"
    ;;
  *)
    echo "Note: log driver '$LOG_DRIVER' is not rotated by this script; configure rotation on the Docker daemon."
    ;;
esac

start_container() {
  # $LOG_OPTS is intentionally unquoted: it expands to separate arguments.
  # shellcheck disable=SC2086
  docker run -d --name "$CONTAINER_NAME" --restart unless-stopped \
    --security-opt no-new-privileges:true \
    --stop-timeout "$STOP_TIMEOUT" \
    --cpus="$DOCKER_CPUS" --memory="$DOCKER_MEMORY" \
    $LOG_OPTS \
    --env-file "$ENV_FILE" \
    -p "$HOST_PORT:8000" \
    "$1" >/dev/null
}

wait_healthy() {
  tries=0
  unverifiable=0
  while [ "$tries" -lt "$HEALTH_RETRIES" ]; do
    state=$(docker container inspect -f '{{.State.Status}}' "$CONTAINER_NAME" 2>/dev/null || echo missing)
    restarts=$(docker container inspect -f '{{.RestartCount}}' "$CONTAINER_NAME" 2>/dev/null || echo 0)

    case "$state" in
      exited | dead | missing)
        echo "Container is '$state': it stopped during startup."
        return 1
        ;;
    esac
    if [ "${restarts:-0}" -gt 0 ]; then
      echo "Container restarted $restarts time(s): it is crash-looping."
      return 1
    fi

    # Images without a HEALTHCHECK have no .State.Health at all.
    health=$(docker container inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || echo none)
    case "$health" in
      healthy) return 0 ;;
      unhealthy)
        echo "The health check reports unhealthy."
        return 1
        ;;
      none)
        unverifiable=$((unverifiable + 1))
        if [ "$unverifiable" -ge 3 ]; then
          echo "WARNING: the image defines no health check; the container is running but its health cannot be verified."
          return 0
        fi
        ;;
    esac

    tries=$((tries + 1))
    sleep "$POLL_INTERVAL"
  done
  echo "Timed out waiting for the container to become healthy."
  return 1
}

# ---------------------------------------------------------------------------
# 3. Stop the old container gracefully, remembering what it ran
# ---------------------------------------------------------------------------
PREVIOUS_IMAGE=""
if docker container inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
  PREVIOUS_IMAGE=$(docker container inspect -f '{{.Config.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)
  echo "Stopping $CONTAINER_NAME (up to ${STOP_TIMEOUT}s for in-flight requests)..."
  docker stop --time "$STOP_TIMEOUT" "$CONTAINER_NAME" >/dev/null || true
  docker rm -f "$CONTAINER_NAME" >/dev/null || true
fi

# ---------------------------------------------------------------------------
# 4 and 5. Start the new container and wait for it
# ---------------------------------------------------------------------------
echo "Starting $CONTAINER_NAME from $IMAGE (cpus=$DOCKER_CPUS, memory=$DOCKER_MEMORY, host port $HOST_PORT)"
if start_container "$IMAGE" && wait_healthy; then
  echo "Deployment healthy: http://localhost:$HOST_PORT/livez"
  exit 0
fi

echo "Deployment of $IMAGE failed. Last logs:"
docker logs --tail 50 "$CONTAINER_NAME" 2>&1 || true

if [ "$ROLLBACK" = "1" ] && [ -n "$PREVIOUS_IMAGE" ] && [ "$PREVIOUS_IMAGE" != "$IMAGE" ]; then
  echo "Rolling back to $PREVIOUS_IMAGE ..."
  docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
  if start_container "$PREVIOUS_IMAGE" && wait_healthy; then
    echo "Rollback succeeded: $PREVIOUS_IMAGE is running. The new version was NOT deployed."
  else
    echo "Rollback failed as well: manual intervention is needed."
  fi
fi
exit 1
