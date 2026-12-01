"""Registro por turno del chat: métricas sí, textos nunca."""

import pytest
from structlog.testing import capture_logs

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


def test_completed_turn_is_logged_with_metrics() -> None:
    with capture_logs() as events:
        log_chat_turn(make_result(), prompt_version="v2", turn=2)

    (event,) = events
    assert event["event"] == "estimation_chat_completed"
    assert event["log_level"] == "info"
    assert event["provider"] == "anthropic"
    assert event["model"] == "claude-haiku-5-5"
    assert (event["input_tokens"], event["output_tokens"]) == (4_000, 1_500)
    assert event["latency_ms"] == 3_210.0
    assert event["cost_usd"] == pytest.approx(0.00115)
    assert event["finish_reason"] == "stop"
    assert event["prompt_version"] == "v2"
    assert event["turn"] == 2
    assert (event["fallback_used"], event["cache_hit"]) == (False, False)
    assert SECRET_TEXT not in str(events)


def test_cache_hit_turn_is_logged() -> None:
    with capture_logs() as events:
        log_chat_turn(make_result(cache_hit=True, attempts=0), prompt_version="v2", turn=1)

    assert events[-1]["cache_hit"] is True


def test_failed_turn_is_logged_with_category() -> None:
    error = QueryError(error=SECRET_TEXT, error_type="rate_limit", status_code=429)

    with capture_logs() as events:
        log_chat_turn(error, prompt_version="v2", turn=1)

    (event,) = events
    assert (event["event"], event["log_level"]) == ("estimation_chat_failed", "warning")
    assert (event["error_type"], event["status_code"], event["turn"]) == ("rate_limit", 429, 1)
    assert SECRET_TEXT not in str(events)
