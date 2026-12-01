"""Ciclo de vida de las llamadas al LLM: llm_call_started / completed / failed."""

from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.services.cache import InMemoryCache, ResponseCache
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ChatMessage
from tests.conftest import (
    FakeLiteLLM,
    LiteStream,
    make_litellm_error,
    make_model_response,
    make_stream_chunks,
)

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Transcripción de Ana Pérez"}]
LIFECYCLE = {"llm_call_started", "llm_call_completed", "llm_call_failed"}


def gateway(settings: Settings, fake: FakeLiteLLM, cache: ResponseCache | None = None) -> Any:
    base = LLMGateway.from_settings(settings)
    return LLMGateway(
        base.routes,
        settings=settings,
        cache=cache,
        completion=fake.completion,
        acompletion=fake.acompletion,
        sleep=fake.sleep,
        asleep=fake.asleep,
    )


def lifecycle(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if event["event"] in LIFECYCLE]


@pytest.mark.anyio
async def test_successful_call(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_model_response("Hola", input_tokens=4_000, output_tokens=1_000)]}
    )

    with capture_logs() as events:
        await gateway(settings, fake).acomplete(MESSAGES, system="Eres un estimador")

    started, completed = lifecycle(events)
    assert started["event"] == "llm_call_started"
    assert (started["provider"], started["model"], started["attempt"]) == (
        "anthropic",
        "claude-haiku-5-5",
        1,
    )
    assert completed["event"] == "llm_call_completed"
    assert completed["log_level"] == "info"
    assert completed["provider"] == "anthropic"
    assert completed["model"] == "claude-haiku-5-5"
    assert completed["attempt"] == 1
    assert (completed["input_tokens"], completed["output_tokens"]) == (4_000, 1_000)
    assert completed["cost_usd"] == pytest.approx(0.0009)
    assert completed["finish_reason"] == "stop"
    assert completed["fallback_used"] is False
    assert completed["streaming"] is False
    assert completed["latency_ms"] >= 0


@pytest.mark.anyio
async def test_fallback_sequence(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [make_model_response("Hola", model="gemini-3.5-flash-lite")],
        }
    )

    with capture_logs() as events:
        await gateway(settings, fake).acomplete(MESSAGES)

    sequence = [(e["event"], e["provider"], e["attempt"]) for e in lifecycle(events)]
    assert sequence == [
        ("llm_call_started", "anthropic", 1),
        ("llm_call_failed", "anthropic", 1),
        ("llm_call_started", "gemini", 2),
        ("llm_call_completed", "gemini", 2),
    ]
    failed = lifecycle(events)[1]
    assert (failed["log_level"], failed["error_type"], failed["action"]) == (
        "warning",
        "server",
        "rotate",
    )
    assert lifecycle(events)[3]["fallback_used"] is True


def test_streaming_call(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(["Hola", " mundo"])]})

    with capture_logs() as events:
        list(gateway(settings, fake).stream(MESSAGES))

    completed = lifecycle(events)[-1]
    assert completed["event"] == "llm_call_completed"
    assert completed["streaming"] is True
    assert (completed["input_tokens"], completed["output_tokens"]) == (10_000, 2_000)


def test_failure_mid_stream_is_propagated(settings: Settings) -> None:
    partial = LiteStream(make_stream_chunks(["Hola"])[:1], error=make_litellm_error("connection"))
    fake = FakeLiteLLM({PRIMARY: [partial]})

    with capture_logs() as events:
        list(gateway(settings, fake).stream(MESSAGES))

    failed = lifecycle(events)[-1]
    assert failed["event"] == "llm_call_failed"
    assert (failed["error_type"], failed["action"]) == ("connection", "propagate")


@pytest.mark.anyio
async def test_cache_hit_emits_no_call_events(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response("Hola")]})
    llm = gateway(settings, fake, ResponseCache(InMemoryCache(8), ttl_s=60))
    await llm.acomplete(MESSAGES)

    with capture_logs() as events:
        await llm.acomplete(MESSAGES)

    assert lifecycle(events) == []
    assert "llm_cache_hit" in [event["event"] for event in events]


@pytest.mark.anyio
async def test_events_carry_no_content(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response("Estimación secreta")]})

    with capture_logs() as events:
        await gateway(settings, fake).acomplete(MESSAGES, system="Eres un estimador")

    text = str(events)
    assert "Ana Pérez" not in text
    assert "Estimación secreta" not in text
    assert "Eres un estimador" not in text
