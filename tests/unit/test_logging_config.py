"""Configuración del registro estructurado: formato, niveles, terceros y redacción."""

import io
import json
import logging
from datetime import datetime

import pytest
import structlog

from app.config import Settings
from app.logging_config import SDK_LOGGERS, configure_logging


def make_settings(**env: str) -> Settings:
    return Settings(_env_file=None, ANTHROPIC_API_KEY="fake", **env)  # type: ignore[call-arg]


def configured(**env: str) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(make_settings(**env), stream=stream)
    return stream


def json_lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_json_in_production() -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("estimation_completed", model="claude-haiku-5-5")

    (event,) = json_lines(stream)
    assert event["event"] == "estimation_completed"
    assert event["level"] == "info"
    assert event["model"] == "claude-haiku-5-5"
    assert event["logger"] == "app.test"
    timestamp = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
    assert timestamp.utcoffset() is not None
    assert timestamp.utcoffset().total_seconds() == 0  # type: ignore[union-attr]


def test_console_in_development() -> None:
    stream = configured(APP_ENV="development")

    structlog.get_logger("app.test").info("estimation_completed", model="claude-haiku-5-5")

    output = stream.getvalue()
    assert "estimation_completed" in output
    assert "claude-haiku-5-5" in output
    with pytest.raises(json.JSONDecodeError):
        json.loads(output.splitlines()[0])


def test_format_can_be_forced() -> None:
    stream = configured(APP_ENV="development", LOG_FORMAT="json")

    structlog.get_logger("app.test").info("evento")

    assert json_lines(stream)[0]["event"] == "evento"


def test_third_party_records_use_the_same_format() -> None:
    stream = configured(APP_ENV="production")

    logging.getLogger("tercero.cliente").warning("aviso de %s", "una biblioteca")

    (event,) = json_lines(stream)
    assert event["event"] == "aviso de una biblioteca"
    assert event["level"] == "warning"
    assert event["logger"] == "tercero.cliente"
    assert "timestamp" in event


def test_debug_keeps_sdk_and_litellm_loggers_quiet() -> None:
    configured(LOG_LEVEL="DEBUG")

    assert logging.getLogger("app").getEffectiveLevel() == logging.DEBUG
    assert {"anthropic", "httpx", "LiteLLM", "LiteLLM Router"} <= set(SDK_LOGGERS)
    for name in SDK_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_log_level_filters_application_events() -> None:
    stream = configured(APP_ENV="production", LOG_LEVEL="WARNING")

    logger = structlog.get_logger("app.test")
    logger.info("informativo")
    logger.warning("aviso")

    assert [event["event"] for event in json_lines(stream)] == ["aviso"]


def test_uvicorn_loggers_propagate_to_root() -> None:
    uvicorn_logger = logging.getLogger("uvicorn.error")
    uvicorn_logger.addHandler(logging.NullHandler())
    uvicorn_logger.propagate = False

    stream = configured(APP_ENV="production")
    uvicorn_logger.info("arrancado")

    assert uvicorn_logger.propagate is True
    assert not uvicorn_logger.handlers
    assert json_lines(stream)[0]["event"] == "arrancado"


def test_configuring_twice_does_not_duplicate_output() -> None:
    configure_logging(make_settings(APP_ENV="production"), stream=io.StringIO())
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("una_vez")

    assert len(json_lines(stream)) == 1


@pytest.mark.parametrize(
    "key", ["api_key", "messages", "content", "transcription", "prompt", "system", "estimation"]
)
def test_sensitive_fields_are_redacted(key: str) -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("evento", **{key: "Ana Pérez secreto"})

    (event,) = json_lines(stream)
    assert event[key] == "[REDACTED]"
    assert "Ana Pérez" not in stream.getvalue()
