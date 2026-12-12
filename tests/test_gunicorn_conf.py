"""
gunicorn.conf.py runs as module-level code, so each test loads a fresh copy of
it under a controlled environment.

These tests load the file directly, without Gunicorn. In a real start Gunicorn
parses WEB_CONCURRENCY itself before it reads this file, which is why
entrypoint.sh validates that one variable first.
"""

import importlib.util
import inspect
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from prometheus_client import multiprocess, values

from app.core.logging import JSONFormatter

CONF_PATH = Path(__file__).resolve().parent.parent / "gunicorn.conf.py"


def _load_conf(monkeypatch, tmp_path, **env):
    # Point the metrics directory at a temporary folder first: loading the
    # module otherwise sets PROMETHEUS_MULTIPROC_DIR for the whole test process,
    # and the other tests would suddenly run in multiprocess mode.
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    spec = importlib.util.spec_from_file_location("gunicorn_conf_under_test", CONF_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_worker_count_defaults_to_at_least_two(monkeypatch, tmp_path):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)

    conf = _load_conf(monkeypatch, tmp_path)

    assert conf.workers >= 2


def test_web_concurrency_overrides_the_default(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path, WEB_CONCURRENCY="3")

    assert conf.workers == 3


def test_empty_web_concurrency_means_the_default(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path, WEB_CONCURRENCY="")

    assert conf.workers >= 2


def test_non_integer_setting_stops_the_server_with_a_clear_message(
    monkeypatch, tmp_path
):
    with pytest.raises(SystemExit) as stopped:
        _load_conf(monkeypatch, tmp_path, WEB_CONCURRENCY="many")

    assert "WEB_CONCURRENCY must be an integer" in str(stopped.value)
    assert "'many'" in str(stopped.value)


def test_zero_workers_are_rejected(monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as stopped:
        _load_conf(monkeypatch, tmp_path, WEB_CONCURRENCY="0")

    assert "at least 1" in str(stopped.value)


def test_zero_max_requests_is_allowed_and_disables_recycling(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path, MAX_REQUESTS="0")

    assert conf.max_requests == 0


def test_control_socket_is_disabled(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)

    assert conf.control_socket_disable is True


def test_logging_uses_the_json_formatter(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)

    assert conf.logconfig_dict["formatters"]["json"]["()"] is JSONFormatter


def test_startup_deletes_only_metric_files(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    (tmp_path / "counter_1.db").write_text("stale")
    (tmp_path / "histogram_2.db").write_text("stale")
    (tmp_path / "notes.txt").write_text("not ours")

    conf.on_starting(None)

    assert not (tmp_path / "counter_1.db").exists()
    assert not (tmp_path / "histogram_2.db").exists()
    assert (tmp_path / "notes.txt").read_text() == "not ours"


def test_startup_creates_a_missing_metrics_directory(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(fresh))

    conf.on_starting(None)

    assert fresh.is_dir()


# -----------------------------------------------------------------------------
# Worker class and the Gunicorn settings this file relies on
# -----------------------------------------------------------------------------
def test_worker_class_comes_from_the_uvicorn_worker_package(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)

    assert conf.worker_class == "uvicorn_worker.UvicornWorker"
    # It lives in a separate package, so it has to be installed, not just named.
    # find_spec checks that without importing it, so this also runs on Windows.
    module_name, _ = conf.worker_class.rsplit(".", 1)
    assert importlib.util.find_spec(module_name) is not None


def test_worker_class_can_be_imported():
    # Importing the package pulls in Gunicorn, which needs Unix-only modules such
    # as fcntl. This runs on Linux (the pipeline, Docker) and skips on Windows.
    pytest.importorskip("fcntl")

    import uvicorn_worker

    assert hasattr(uvicorn_worker, "UvicornWorker")


def test_hooks_and_settings_exist_in_the_installed_gunicorn():
    # Guards against a rename: Gunicorn ignores config names it does not know,
    # so a typo or a removed hook would otherwise fail silently.
    gunicorn_config = pytest.importorskip("gunicorn.config")
    known = {setting.name for setting in gunicorn_config.KNOWN_SETTINGS}

    expected = {
        "on_starting",
        "pre_fork",
        "post_fork",
        "child_exit",
        "control_socket_disable",
        "logconfig_dict",
        "worker_tmp_dir",
    }
    assert expected <= known


def test_gunicorn_keeps_its_workers_in_a_registry_named_workers():
    # pre_fork reads server.WORKERS to see which slots are taken.
    arbiter = pytest.importorskip("gunicorn.arbiter")

    assert "WORKERS" in inspect.getsource(arbiter.Arbiter)


# -----------------------------------------------------------------------------
# Worker slots: stable names for the Prometheus metric files
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("used", "expected"),
    [([], 0), ([0], 1), ([0, 1], 2), ([1], 0), ([0, 2], 1), ([2, 0, 1], 3)],
)
def test_lowest_free_slot(monkeypatch, tmp_path, used, expected):
    conf = _load_conf(monkeypatch, tmp_path)

    assert conf._lowest_free_slot(used) == expected


def _spawn(conf, server, pid):
    """What Gunicorn's master does: pre_fork, then register the worker."""
    worker = SimpleNamespace()
    conf.pre_fork(server, worker)
    server.WORKERS[pid] = worker
    return worker


def test_replacement_worker_takes_the_slot_of_the_one_it_replaces(
    monkeypatch, tmp_path
):
    conf = _load_conf(monkeypatch, tmp_path)
    server = SimpleNamespace(WORKERS={})

    first = _spawn(conf, server, pid=100)
    second = _spawn(conf, server, pid=101)
    assert (first.slot, second.slot) == (0, 1)

    # Worker 100 is recycled: the master reaps it, then spawns a replacement.
    del server.WORKERS[100]
    replacement = _spawn(conf, server, pid=102)

    assert replacement.slot == 0


def test_a_worker_that_is_still_alive_keeps_its_slot(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    server = SimpleNamespace(WORKERS={})
    _spawn(conf, server, pid=100)
    _spawn(conf, server, pid=101)

    # A reload starts a new worker while the old ones are still finishing.
    overlapping = _spawn(conf, server, pid=102)

    assert overlapping.slot == 2


def test_endless_recycling_never_needs_more_slots_than_workers(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    server = SimpleNamespace(WORKERS={})
    for pid in (1, 2):
        _spawn(conf, server, pid)

    for generation in range(100):
        oldest_pid = min(server.WORKERS)
        del server.WORKERS[oldest_pid]
        _spawn(conf, server, pid=1000 + generation)

    assert sorted(worker.slot for worker in server.WORKERS.values()) == [0, 1]


def test_post_fork_names_metric_files_by_slot(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    captured = {}

    def fake_multiprocess_value(process_identifier=None):
        captured["identifier"] = process_identifier
        return "slot-based-value-class"

    # Both are patched, so the real values come back after the test.
    monkeypatch.setattr(values, "ValueClass", values.ValueClass)
    monkeypatch.setattr(values, "MultiProcessValue", fake_multiprocess_value)

    conf.post_fork(None, SimpleNamespace(slot=5))

    assert captured["identifier"]() == 5
    assert values.ValueClass == "slot-based-value-class"


def test_post_fork_leaves_prometheus_alone_when_metrics_are_off(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", "")
    untouched = values.ValueClass
    monkeypatch.setattr(values, "ValueClass", untouched)

    conf.post_fork(None, SimpleNamespace(slot=1))

    assert values.ValueClass is untouched


def test_child_exit_cleans_up_by_slot(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    cleaned = []
    monkeypatch.setattr(multiprocess, "mark_process_dead", cleaned.append)

    conf.child_exit(None, SimpleNamespace(slot=3))
    conf.child_exit(None, SimpleNamespace())  # a worker that never got a slot

    assert cleaned == [3]


# The same idea against the real library, in separate processes like real workers.
WORKER_SCRIPT = """
import sys
from prometheus_client import CollectorRegistry, Counter, values

slot = int(sys.argv[1])
values.ValueClass = values.MultiProcessValue(process_identifier=lambda: slot)
Counter("demo_requests", "demo", registry=CollectorRegistry()).inc(5)
"""

READ_SCRIPT = """
from prometheus_client import CollectorRegistry, generate_latest, multiprocess

registry = CollectorRegistry()
multiprocess.MultiProcessCollector(registry)
print(generate_latest(registry).decode())
"""


def _run_python(code, env, *args):
    result = subprocess.run(
        [sys.executable, "-c", code, *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.skipif(
    sys.platform == "win32", reason="multiprocess metrics are for Linux servers"
)
def test_replacement_worker_reuses_metric_files_and_keeps_counting(tmp_path):
    env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}

    _run_python(WORKER_SCRIPT, env, "0")
    files_after_first = sorted(path.name for path in tmp_path.glob("*.db"))
    assert files_after_first
    assert all(name.endswith("_0.db") for name in files_after_first)

    # A recycled worker: a brand-new process that takes over slot 0.
    _run_python(WORKER_SCRIPT, env, "0")
    assert sorted(path.name for path in tmp_path.glob("*.db")) == files_after_first

    _run_python(WORKER_SCRIPT, env, "1")
    names = {path.name for path in tmp_path.glob("*.db")}
    assert all(name.endswith(("_0.db", "_1.db")) for name in names)

    # 5 + 5 + 5: the recycled worker carried on counting, nothing was reset.
    assert "demo_requests_total 15.0" in _run_python(READ_SCRIPT, env)


# -----------------------------------------------------------------------------
# Default worker count
# -----------------------------------------------------------------------------
@pytest.mark.parametrize(("quota", "expected"), [(1, 2), (2, 2), (6, 6), (16, 16)])
def test_a_cpu_limit_sets_the_worker_count(monkeypatch, tmp_path, quota, expected):
    conf = _load_conf(monkeypatch, tmp_path)
    monkeypatch.setattr(conf, "_cpu_quota", lambda: quota)

    # An explicit limit is respected even when it is above the cap for hosts
    # without a limit.
    assert conf._default_workers() == (expected, None)


@pytest.mark.parametrize(("visible", "expected"), [(1, 2), (2, 2), (4, 4)])
def test_small_hosts_without_a_limit_use_every_cpu(
    monkeypatch, tmp_path, visible, expected
):
    conf = _load_conf(monkeypatch, tmp_path)
    monkeypatch.setattr(conf, "_cpu_quota", lambda: None)
    monkeypatch.setattr(conf, "_visible_cpus", lambda: visible)

    assert conf._default_workers() == (expected, None)


def test_a_big_host_without_a_limit_is_capped_with_a_warning(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    monkeypatch.setattr(conf, "_cpu_quota", lambda: None)
    monkeypatch.setattr(conf, "_visible_cpus", lambda: 32)

    count, note = conf._default_workers()

    assert count == conf.UNLIMITED_WORKER_CAP == 4
    assert "32 CPUs" in note
    assert "WEB_CONCURRENCY" in note


def test_an_explicit_web_concurrency_needs_no_warning(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path, WEB_CONCURRENCY="8")

    assert conf.workers == 8
    assert conf._worker_note is None


def test_startup_logs_the_worker_warning_in_the_master(monkeypatch, tmp_path):
    conf = _load_conf(monkeypatch, tmp_path)
    monkeypatch.setattr(conf, "_worker_note", "capped the workers")
    messages = []
    server = SimpleNamespace(log=SimpleNamespace(warning=messages.append))

    conf.on_starting(server)

    assert messages == ["capped the workers"]
