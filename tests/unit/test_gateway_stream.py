"""Streaming de la pasarela: fallback solo antes del primer fragmento."""

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.services.llm_gateway import GatewayStream, LLMGateway
from app.services.schemas import ChatMessage, QueryError, QueryResult
from tests.conftest import (
    ClosableLiteStream,
    FakeLiteLLM,
    LiteStream,
    make_litellm_error,
    make_stream_chunks,
)

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Transcripción confidencial"}]


def stream(settings: Settings, fake: FakeLiteLLM) -> GatewayStream:
    gateway = LLMGateway.from_settings(
        settings, completion=fake.completion, acompletion=fake.acompletion, sleep=fake.sleep
    )
    return gateway.stream(MESSAGES, system="Eres un estimador")


def backup_chunks(**kwargs: object) -> list[object]:
    return make_stream_chunks(["Hola", " mundo"], model="gemini-3.5-flash-lite", **kwargs)  # type: ignore[arg-type]


def test_chunks_and_final_result(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(["Hola", " mundo"])]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola", " mundo"]
    result = text_stream.result
    assert isinstance(result, QueryResult)
    assert result.content == "Hola mundo"
    assert (result.provider, result.model) == ("anthropic", "claude-haiku-5-5")
    assert (result.input_tokens, result.output_tokens) == (10_000, 2_000)
    assert result.cost_usd == pytest.approx(0.002)
    assert result.stop_reason == "stop"
    assert (result.fallback_used, result.attempts) == (False, 1)
    call = fake.calls[0]
    assert call["stream"] is True
    assert call["stream_options"] == {"include_usage": True}


def test_result_is_none_until_consumed(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(["Hola", " mundo"])]})
    text_stream = stream(settings, fake)

    assert text_stream.result is None
    iterator = iter(text_stream)
    assert next(iterator) == "Hola"
    assert text_stream.result is None
    list(iterator)
    assert isinstance(text_stream.result, QueryResult)


def test_closing_early_closes_the_provider_stream(settings: Settings) -> None:
    provider = ClosableLiteStream(make_stream_chunks(["Hola", " mundo", " y más"]))
    text_stream = stream(settings, FakeLiteLLM({PRIMARY: [provider]}))

    fragments = iter(text_stream)
    assert next(fragments) == "Hola"
    fragments.close()  # type: ignore[attr-defined]

    assert provider.closed
    assert provider.consumed == 1
    assert text_stream.result is None


def test_fallback_before_the_first_chunk(settings: Settings) -> None:
    backup = backup_chunks(input_tokens=4_000, output_tokens=2_000)
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("529")], BACKUP: [backup]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola", " mundo"]
    result = text_stream.result
    assert isinstance(result, QueryResult)
    assert (result.provider, result.fallback_used, result.attempts) == ("gemini", True, 2)
    # Tokens y coste del respaldo, no del principal (que no llegó a responder).
    assert (result.input_tokens, result.output_tokens) == (4_000, 2_000)
    assert result.cost_usd == pytest.approx(0.0062)


def test_error_inside_the_stream_before_text_also_falls_back(settings: Settings) -> None:
    failing = LiteStream([], error=make_litellm_error("503"))
    fake = FakeLiteLLM({PRIMARY: [failing], BACKUP: [backup_chunks()]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola", " mundo"]
    assert text_stream.result.fallback_used is True


def test_rate_limit_on_open_is_retried(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_litellm_error("429"), make_stream_chunks(["Hola", " mundo"])]}
    )
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola", " mundo"]
    assert fake.sleeps == [0.5]
    assert text_stream.result.attempts == 2


def test_authentication_error_is_not_routed_around(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("401")], BACKUP: [backup_chunks()]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == []
    result = text_stream.result
    assert isinstance(result, QueryError)
    assert result.error_type == "authentication"
    assert fake.models_called() == [PRIMARY]


def test_failure_after_the_first_chunk_does_not_fall_back(settings: Settings) -> None:
    partial = LiteStream(make_stream_chunks(["Hola"])[:1], error=make_litellm_error("connection"))
    fake = FakeLiteLLM({PRIMARY: [partial], BACKUP: [backup_chunks()]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola"]
    result = text_stream.result
    assert isinstance(result, QueryError)
    assert result.error_type == "connection"
    assert fake.models_called() == [PRIMARY]


def test_content_filter_is_a_refusal(settings: Settings) -> None:
    refused = make_stream_chunks([], finish_reason="content_filter")
    fake = FakeLiteLLM({PRIMARY: [refused], BACKUP: [backup_chunks()]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == []
    result = text_stream.result
    assert isinstance(result, QueryError)
    assert result.error_type == "refusal"
    assert fake.models_called() == [PRIMARY]


def test_stream_without_usage_chunk(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(["Hola"], input_tokens=None)]})
    text_stream = stream(settings, fake)

    with capture_logs() as events:
        assert list(text_stream) == ["Hola"]

    result = text_stream.result
    assert isinstance(result, QueryResult)
    assert (result.input_tokens, result.output_tokens, result.cost_usd) == (0, 0, None)
    assert "llm_usage_missing" in [event["event"] for event in events]


def test_second_iteration_is_empty(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(["Hola", " mundo"])]})
    text_stream = stream(settings, fake)

    assert list(text_stream) == ["Hola", " mundo"]
    assert list(text_stream) == []
    assert len(fake.calls) == 1


def test_missing_primary_key(settings: Settings) -> None:
    fake = FakeLiteLLM()
    text_stream = stream(settings.model_copy(update={"anthropic_api_key": None}), fake)

    assert list(text_stream) == []
    assert text_stream.result.error_type == "configuration"
    assert fake.calls == []
