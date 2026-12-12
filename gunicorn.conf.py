"""
Gunicorn configuration: process model, container-aware sizing, JSON logging.

Gunicorn is the process manager (it starts, monitors and recycles workers);
each worker runs the application with Uvicorn, which provides the async server.
Every setting can be overridden with an environment variable, so the same image
runs unchanged on a laptop, a small server or an orchestrator.
"""

import math
import os
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# Gunicorn loads this file before it imports the application, so `app` is not
# importable yet. The imports below are needed to configure logging and read the
# application's own settings.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pydantic import ValidationError  # noqa: E402

from app.core.logging import JSONFormatter, RequestIdFilter  # noqa: E402

try:
    # The application's Settings are the single source of truth: parsing
    # LOG_LEVEL and ENABLE_METRICS here by hand once disagreed with the app on
    # values such as "y". An invalid setting now stops the server right here.
    from app.core.config import settings  # noqa: E402
except ValidationError as exc:
    sys.exit(f"Invalid configuration, the server was not started:\n{exc}")


def _int_env(name: str, default: int, minimum: int = 0) -> int:
    # An empty value (a commented-out line left as `NAME=`) means "use the
    # default"; anything else must be a valid integer, with a message that names
    # the variable instead of a bare traceback. (WEB_CONCURRENCY is special:
    # Gunicorn parses it before this file is loaded, so entrypoint.sh checks it.)
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        sys.exit(f"Invalid configuration: {name} must be an integer, got {raw!r}")
    if value < minimum:
        sys.exit(
            f"Invalid configuration: {name} must be at least {minimum}, got {value}"
        )
    return value


# With no CPU limit a container sees every core of its host, and one worker per
# core would be far too many on a big server (32 full copies of the application).
# This cap only applies to that fallback: an explicit limit (--cpus, a Kubernetes
# limit) or WEB_CONCURRENCY always wins.
UNLIMITED_WORKER_CAP = 4


def _cpu_quota() -> int | None:
    """
    The CPU limit of this container, or None when it has none.

    multiprocessing.cpu_count() reports the host's cores even inside a container
    started with --cpus=N: on a 32-core host a 2-CPU container would start 65
    workers inside a 1 GB memory limit. The cgroup quota is the real limit.
    """
    try:  # cgroup v2 (current Docker and Kubernetes): "<quota> <period>" or "max"
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            return max(1, math.ceil(int(quota) / int(period)))
    except (OSError, ValueError):
        pass

    try:  # cgroup v1 (older hosts)
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if quota > 0:  # -1 means "no limit"
            return max(1, math.ceil(quota / period))
    except (OSError, ValueError):
        pass

    return None


def _visible_cpus() -> int:
    """The CPUs this process may run on: the host's cores, if nothing restricts it."""
    # sched_getaffinity does not exist on macOS and Windows, hence the fallback.
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


def _default_workers() -> tuple[int, str | None]:
    """
    The worker count to use when WEB_CONCURRENCY is not set.

    The second value is a warning to log when the CPU count had to be guessed.
    """
    quota = _cpu_quota()
    if quota is not None:
        return max(2, quota), None

    visible = _visible_cpus()
    if visible <= UNLIMITED_WORKER_CAP:
        return max(2, visible), None

    note = (
        f"No CPU limit detected and {visible} CPUs are visible: starting "
        f"{UNLIMITED_WORKER_CAP} workers. Run the container with --cpus, or set "
        "WEB_CONCURRENCY, to choose."
    )
    return UNLIMITED_WORKER_CAP, note


# -----------------------------------------------------------------------------
# Network binding
# -----------------------------------------------------------------------------
# The container always listens on 8000; the port published on the host is a
# deployment setting (HOST_PORT), not something the application knows about.
bind = f"{os.getenv('BIND_HOST', '0.0.0.0')}:{os.getenv('PORT', '8000')}"

# -----------------------------------------------------------------------------
# Workers
# -----------------------------------------------------------------------------
# The usual 2*CPUs+1 rule of thumb is for synchronous workers that block on
# every request. Uvicorn workers are async and serve many requests at once, so
# one per CPU is the starting point (minimum two, so a crashing or recycling
# worker never leaves the service without one). Raise WEB_CONCURRENCY only after
# measuring: every worker is a full copy of the application in memory.
_default_count, _worker_note = _default_workers()
if os.getenv("WEB_CONCURRENCY", "").strip():
    _worker_note = None  # an explicit choice needs no warning
workers = _int_env("WEB_CONCURRENCY", _default_count, minimum=1)
# The `uvicorn-worker` package: Uvicorn deprecated its built-in uvicorn.workers
# module in favor of it.
worker_class = "uvicorn_worker.UvicornWorker"

# Gunicorn's worker heartbeat uses a temp file. On overlay filesystems that can
# stall and get healthy workers killed; /dev/shm lives in RAM.
if os.path.isdir("/dev/shm"):
    worker_tmp_dir = "/dev/shm"

# Recycle workers after N requests (with jitter so they do not all restart at
# once) to contain slow memory leaks in the application or its libraries.
# 0 disables recycling. A replacement worker reuses the metric files of the one
# it replaces (see the Prometheus section below), so recycling does not make the
# metrics directory grow.
max_requests = _int_env("MAX_REQUESTS", 1000)
max_requests_jitter = _int_env("MAX_REQUESTS_JITTER", 100)

# timeout kills a worker that stopped responding; graceful_timeout is how long
# workers get to finish in-flight requests when the container is stopped.
timeout = _int_env("GUNICORN_TIMEOUT", 60)
graceful_timeout = _int_env("GUNICORN_GRACEFUL_TIMEOUT", 30)
keepalive = _int_env("GUNICORN_KEEPALIVE", 5)

# Newer Gunicorn versions open a control socket for the `gunicornc` admin tool.
# This template does not use it, and the unprivileged container user has no
# writable home directory to create it in, which logged "Control server error:
# Permission denied" at every start. To keep the feature, set
# control_socket = "/tmp/gunicorn.ctl" instead.
control_socket_disable = True

# -----------------------------------------------------------------------------
# Logging: JSON on stdout for the Gunicorn master and its workers alike
# -----------------------------------------------------------------------------
_level = settings.LOG_LEVEL.upper()
loglevel = settings.LOG_LEVEL

# Configured here, and not only in the application, so Gunicorn's own startup
# messages ("Booting worker", ...) are JSON as well. No access_log_format is
# set: Uvicorn workers write their own access lines.
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": RequestIdFilter}},
    "formatters": {"json": {"()": JSONFormatter}},
    "handlers": {
        "stdout": {
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
            "formatter": "json",
            "filters": ["request_id"],
        }
    },
    "root": {"level": _level, "handlers": ["stdout"]},
    "loggers": {
        "gunicorn.error": {
            "level": _level,
            "handlers": ["stdout"],
            "propagate": False,
        },
        "gunicorn.access": {
            "level": "INFO",
            "handlers": ["stdout"],
            "propagate": False,
        },
    },
}

# -----------------------------------------------------------------------------
# Prometheus multiprocess mode
# -----------------------------------------------------------------------------
# Each worker keeps its own counters; without this, every scrape of /metrics
# would return the numbers of whichever worker happened to answer it. The
# variable must be set before the workers import the application.
if settings.ENABLE_METRICS:
    os.environ.setdefault("PROMETHEUS_MULTIPROC_DIR", "/tmp/prometheus_multiproc")


def on_starting(server: Any) -> None:
    """
    Start every run without the metric files of the previous one.

    Only the `*.db` files that prometheus_client writes are deleted, never the
    directory itself: PROMETHEUS_MULTIPROC_DIR is user-configurable, and wiping a
    mounted or shared folder would be a nasty surprise. Use a dedicated folder.
    """
    log = getattr(server, "log", None)
    if log is not None and _worker_note:
        log.warning(_worker_note)  # in the master's log, before the workers boot

    metrics_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if metrics_dir:
        os.makedirs(metrics_dir, exist_ok=True)
        for stale_file in Path(metrics_dir).glob("*.db"):
            stale_file.unlink(missing_ok=True)


# By default prometheus_client names each worker's metric files after its PID.
# A recycled worker is a new process with a new PID, so every recycle would leave
# a fresh set of files behind: the files of a dead worker have to be kept (its
# counters must not go backwards), which means the directory grows without limit.
# Instead, every worker gets a small "slot" number, and the files are named after
# the slot. The replacement for a recycled worker takes the slot, and therefore
# the files, of the worker it replaces and keeps counting where it stopped.


def _lowest_free_slot(used: Iterable[int]) -> int:
    """The smallest slot number (0, 1, 2, ...) that no live worker holds."""
    taken = set(used)
    slot = 0
    while slot in taken:
        slot += 1
    return slot


def pre_fork(server: Any, worker: Any) -> None:
    """
    Give the new worker a slot, in the master, just before it is forked.

    A worker that is still alive keeps its slot, including one that is stopping
    but not yet reaped, so two live processes never write to the same file.
    """
    live_slots = [w.slot for w in server.WORKERS.values() if hasattr(w, "slot")]
    worker.slot = _lowest_free_slot(live_slots)


def post_fork(server: Any, worker: Any) -> None:
    """
    In the new worker, before it imports the application: name files by slot.

    prometheus_client documents that the identifier function may be anything that
    returns distinct values for processes running at the same time, which the
    slots from pre_fork guarantee. Replacing `values.ValueClass` is an internal
    interface of the library, so upgrade prometheus-client with the tests in
    tests/test_gunicorn_conf.py at hand: they exercise it against the real library.
    """
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import values

        values.ValueClass = values.MultiProcessValue(
            process_identifier=lambda: worker.slot
        )


def child_exit(server: Any, worker: Any) -> None:
    """
    Clean up after a worker that exited.

    Only its "live" gauges are removed. Its counters and histograms stay in the
    slot's files, where the replacement worker carries on counting.
    """
    slot = getattr(worker, "slot", None)
    if slot is not None and os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(slot)
