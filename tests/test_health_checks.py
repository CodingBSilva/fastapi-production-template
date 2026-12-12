import asyncio
import logging
import time

import pytest
from fastapi.testclient import TestClient

from app.core import health_router
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_checks():
    health_router.clear_checks()
    yield
    health_router.clear_checks()


async def _never_finishes() -> bool:
    await asyncio.sleep(30)
    return True


def test_hanging_check_is_reported_failing_without_hanging_the_probe(monkeypatch):
    # Shrunk from the real 2 seconds so the test stays fast.
    monkeypatch.setattr(health_router, "CHECK_TIMEOUT_SECONDS", 0.05)
    health_router.register_check("slow", _never_finishes)

    started = time.perf_counter()
    response = client.get("/readyz")
    elapsed = time.perf_counter() - started

    assert response.status_code == 503
    assert response.json()["checks"] == {"slow": "failing"}
    assert elapsed < 5  # nowhere near the 30 seconds the check would sleep


def test_several_slow_checks_cost_one_timeout_not_the_sum(monkeypatch):
    monkeypatch.setattr(health_router, "CHECK_TIMEOUT_SECONDS", 0.5)
    for name in ("a", "b", "c", "d"):
        health_router.register_check(name, _never_finishes)

    started = time.perf_counter()
    response = client.get("/readyz")
    elapsed = time.perf_counter() - started

    assert response.status_code == 503
    assert set(response.json()["checks"]) == {"a", "b", "c", "d"}
    # Run one after another, four checks would take 2 seconds or more.
    assert elapsed < 1.5


def test_registering_the_same_name_twice_warns_and_replaces(caplog):
    async def failing() -> bool:
        return False

    async def healthy() -> bool:
        return True

    health_router.register_check("database", failing)
    with caplog.at_level(logging.WARNING, logger="app.core"):
        health_router.register_check("database", healthy)

    assert "already registered" in caplog.text
    assert client.get("/readyz").json()["checks"] == {"database": "ok"}
