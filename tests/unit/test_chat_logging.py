"""Registro por turno del chat: métricas sí, textos nunca."""

import logging

import pytest

from app.services.estimation_service import log_chat_turn
from app.services.schemas import QueryError, QueryResult

SECRET_TEXT = "Transcripción confidencial de Ficticia S.L."


def make_result(**overrides: object) -> QueryResult:
    values: dict[str, object] = {
        "content": SECRET_TEXT,
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "id": "msg_1",
        "input_tokens": 4_000,
        "output_tokens": 1_500,
        "stop_reason": "end_turn",
        "cost_usd": 0.00115,
        "latency_ms": 3_210.0,
    }
    values.update(overrides)
    return QueryResult(**values)  # type: ignore[arg-type]


def test_completed_turn_is_logged_with_metrics(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.services.estimation_service"):
        log_chat_turn(make_result(), prompt_version="v2", turn=2)

    message = caplog.records[-1].getMessage()
    assert caplog.records[-1].levelno == logging.INFO
    for expected in (
        "estimation_chat_completed",
        "model=claude-haiku-5-5",
        "input_tokens=4000",
        "output_tokens=1500",
        "latency_ms=3210",
        "cost_usd=0.00115",
        "finish_reason=stop",
        "prompt_version=v2",
        "turn=2",
        "provider=anthropic",
        "fallback_used=False",
        "cache_hit=False",
    ):
        assert expected in message
    assert SECRET_TEXT not in caplog.text


def test_cache_hit_turn_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.services.estimation_service"):
        log_chat_turn(make_result(cache_hit=True, attempts=0), prompt_version="v2", turn=1)

    assert "cache_hit=True" in caplog.records[-1].getMessage()


def test_failed_turn_is_logged_with_category(caplog: pytest.LogCaptureFixture) -> None:
    error = QueryError(error=SECRET_TEXT, error_type="rate_limit", status_code=429)

    with caplog.at_level(logging.INFO, logger="app.services.estimation_service"):
        log_chat_turn(error, prompt_version="v2", turn=1)

    message = caplog.records[-1].getMessage()
    assert caplog.records[-1].levelno == logging.WARNING
    assert "estimation_chat_failed" in message
    assert "error_type=rate_limit" in message
    assert "turn=1" in message
    assert SECRET_TEXT not in caplog.text
