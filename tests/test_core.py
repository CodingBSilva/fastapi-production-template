import json
import logging
import uuid

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import JSONFormatter, RequestIdFilter, request_id_var
from app.core.middleware import resolve_request_id


def _record(message: str = "hello") -> logging.LogRecord:
    return logging.LogRecord("test", logging.INFO, __file__, 1, message, None, None)


# -----------------------------------------------------------------------------
# Settings
# -----------------------------------------------------------------------------
def test_allowed_origins_are_parsed_from_a_comma_separated_string():
    settings = Settings(ALLOWED_ORIGINS="https://a.example, https://b.example")
    assert settings.cors_origins == ["https://a.example", "https://b.example"]


def test_empty_allowed_origins_means_no_origins():
    assert Settings(ALLOWED_ORIGINS="").cors_origins == []


def test_log_level_is_normalized():
    assert Settings(_env_file=None, LOG_LEVEL=" DEBUG ").LOG_LEVEL == "debug"


def test_invalid_log_level_stops_the_startup():
    # A typo must fail loudly, not silently fall back to INFO.
    with pytest.raises(ValidationError):
        Settings(_env_file=None, LOG_LEVEL="verbose")


# -----------------------------------------------------------------------------
# Request IDs
# -----------------------------------------------------------------------------
def test_valid_request_id_is_kept():
    assert resolve_request_id("trace-abc.123_X") == "trace-abc.123_X"


@pytest.mark.parametrize(
    "bad", [None, "", "has space", "x" * 65, "semi;colon", "<script>", "line\nbreak"]
)
def test_invalid_request_id_is_replaced_by_a_uuid(bad):
    generated = resolve_request_id(bad)
    assert generated != bad
    uuid.UUID(generated)


# -----------------------------------------------------------------------------
# Logging
# -----------------------------------------------------------------------------
def test_json_formatter_emits_valid_json_with_request_id():
    token = request_id_var.set("abc-123")
    try:
        data = json.loads(JSONFormatter().format(_record("hello")))
    finally:
        request_id_var.reset(token)

    assert data["message"] == "hello"
    assert data["level"] == "INFO"
    assert data["request_id"] == "abc-123"
    assert {"timestamp", "logger", "process_id"} <= set(data)


def test_request_id_filter_adds_the_current_id():
    token = request_id_var.set("filter-id")
    try:
        record = _record()
        assert RequestIdFilter().filter(record) is True
    finally:
        request_id_var.reset(token)

    assert record.request_id == "filter-id"
