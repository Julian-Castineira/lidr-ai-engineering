"""Contratos compartidos que introduce la pasarela multiproveedor."""

from typing import get_args

import pytest

from app.services.estimation_service import to_finish_reason
from app.services.pricing import PRICING, calculate_cost
from app.services.schemas import ERROR_MESSAGES, ErrorType, QueryResult


def test_query_result_reports_fallback_and_attempts() -> None:
    base = {
        "content": "texto",
        "model": "claude-haiku-5-5",
        "id": "msg_1",
        "input_tokens": 1,
        "output_tokens": 1,
        "stop_reason": "stop",
        "cost_usd": None,
        "latency_ms": 1.0,
    }
    default = QueryResult(**base)  # type: ignore[arg-type]
    served_by_backup = QueryResult(**base, fallback_used=True, attempts=3)  # type: ignore[arg-type]

    assert (default.fallback_used, default.attempts) == (False, 1)
    assert (served_by_backup.fallback_used, served_by_backup.attempts) == (True, 3)


def test_all_providers_failed_is_an_error_type() -> None:
    assert "all_providers_failed" in get_args(ErrorType)
    assert ERROR_MESSAGES["all_providers_failed"].strip()


@pytest.mark.parametrize(
    ("stop_reason", "expected"),
    [
        ("stop", "stop"),
        ("length", "length"),
        ("end_turn", "stop"),
        ("stop_sequence", "stop"),
        ("max_tokens", "length"),
        ("tool_calls", "other"),
        (None, "other"),
    ],
)
def test_finish_reason_accepts_both_vocabularies(stop_reason: str | None, expected: str) -> None:
    assert to_finish_reason(stop_reason) == expected


def test_gemini_flash_lite_price() -> None:
    assert "gemini-3.5-flash-lite" in PRICING
    cost = calculate_cost("gemini-3.5-flash-lite", input_tokens=4_000, output_tokens=2_000)

    assert cost == pytest.approx(0.0062)


def _base_result(**overrides: object) -> dict[str, object]:
    return {
        "content": "texto",
        "model": "claude-haiku-5-5",
        "id": "msg_1",
        "input_tokens": 1,
        "output_tokens": 1,
        "stop_reason": "stop",
        "cost_usd": None,
        "latency_ms": 1.0,
        **overrides,
    }


def test_query_result_reports_cache_hit() -> None:
    assert QueryResult(**_base_result()).cache_hit is False  # type: ignore[arg-type]
    hit = QueryResult(**_base_result(cache_hit=True, attempts=0))  # type: ignore[arg-type]
    assert (hit.cache_hit, hit.attempts) == (True, 0)


def test_attempts_cannot_be_negative() -> None:
    with pytest.raises(ValueError):
        QueryResult(**_base_result(attempts=-1))  # type: ignore[arg-type]
