import logging
from typing import Any

import pytest
from anthropic.types import MessageParam

from app.config import Settings
from app.services.llm_service import call_raw, stream_raw
from app.services.schemas import QueryError, QueryResult
from tests.conftest import (
    FakeClient,
    StreamScript,
    make_connection_error,
    make_message,
    make_status_error,
    make_timeout_error,
)


def stream(client: FakeClient, settings: Settings, **kwargs: Any) -> Any:
    messages: list[MessageParam] = kwargs.pop("messages", [{"role": "user", "content": "Hola"}])
    return stream_raw(messages, client=client, settings=settings, **kwargs)  # type: ignore[arg-type]


def test_chunks_and_final_result(settings: Settings) -> None:
    client = FakeClient(StreamScript(make_message("Hola mundo"), chunks=["Hola", " mundo"]))
    text_stream = stream(client, settings)

    assert list(text_stream) == ["Hola", " mundo"]
    result = text_stream.result
    assert isinstance(result, QueryResult)
    assert result.content == "Hola mundo"
    assert result.model == "claude-haiku-5-5"
    assert result.id == "msg_test_001"
    assert result.stop_reason == "end_turn"
    assert (result.input_tokens, result.output_tokens) == (10_000, 2_000)
    assert result.latency_ms >= 0
    assert result.cost_usd == pytest.approx(0.002)
    assert result.provider == "anthropic"


def test_result_is_none_until_consumed(settings: Settings) -> None:
    client = FakeClient(StreamScript(make_message("Hola mundo"), chunks=["Hola", " mundo"]))
    text_stream = stream(client, settings)

    assert text_stream.result is None
    iterator = iter(text_stream)
    assert next(iterator) == "Hola"
    assert text_stream.result is None
    assert client.calls  # ya abierto, sin abrir una segunda petición
    list(iterator)
    assert isinstance(text_stream.result, QueryResult)
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "exc",
    [make_status_error(401), make_status_error(429), make_timeout_error()],
    ids=["401", "429", "timeout"],
)
def test_error_when_opening_matches_call_raw(settings: Settings, exc: Exception) -> None:
    text_stream = stream(FakeClient(exc), settings)

    assert list(text_stream) == []
    expected = call_raw(
        [{"role": "user", "content": "Hola"}],
        client=FakeClient(exc),  # type: ignore[arg-type]
        settings=settings,
    )
    assert isinstance(text_stream.result, QueryError)
    assert text_stream.result == expected


def test_error_mid_stream_is_typed(settings: Settings) -> None:
    script = StreamScript(
        make_message("Hola mundo"), chunks=["Hola"], error=make_connection_error()
    )
    text_stream = stream(FakeClient(script), settings)

    assert list(text_stream) == ["Hola"]
    assert isinstance(text_stream.result, QueryError)
    assert text_stream.result.error_type == "connection"


def test_missing_key_does_not_call_provider(settings_without_key: Settings) -> None:
    client = FakeClient()
    text_stream = stream(client, settings_without_key)

    assert list(text_stream) == []
    assert isinstance(text_stream.result, QueryError)
    assert text_stream.result.error_type == "configuration"
    assert "ANTHROPIC_API_KEY" in text_stream.result.error
    assert client.calls == []


def test_refusal(settings: Settings) -> None:
    message = make_message(None, stop_reason="refusal", refusal_category="cyber")
    text_stream = stream(FakeClient(message), settings)

    assert list(text_stream) == []
    assert isinstance(text_stream.result, QueryError)
    assert text_stream.result.error_type == "refusal"


def test_truncated_response_logs_warning(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    text_stream = stream(
        FakeClient(make_message("Texto cortado", stop_reason="max_tokens")), settings
    )

    with caplog.at_level(logging.WARNING, logger="app.services.llm_service"):
        assert "".join(text_stream) == "Texto cortado"

    assert isinstance(text_stream.result, QueryResult)
    assert text_stream.result.stop_reason == "max_tokens"
    assert "max_tokens" in caplog.text


def test_request_matches_call_raw(settings: Settings) -> None:
    history: list[MessageParam] = [
        {"role": "user", "content": "Transcripción"},
        {"role": "assistant", "content": "Estimación"},
        {"role": "user", "content": "¿Y sin el blog?"},
    ]
    stream_client = FakeClient(make_message())
    create_client = FakeClient(make_message())

    list(
        stream(
            stream_client,
            settings,
            messages=history,
            system="Eres un estimador",
            max_tokens=512,
            effort="low",
        )
    )
    call_raw(
        history,
        system="Eres un estimador",
        max_tokens=512,
        effort="low",
        client=create_client,  # type: ignore[arg-type]
        settings=settings,
    )

    assert stream_client.calls == create_client.calls
    assert stream_client.calls[0]["messages"] == history
    assert stream_client.calls[0]["output_config"] == {"effort": "low"}


def test_second_iteration_is_empty(settings: Settings) -> None:
    client = FakeClient(StreamScript(make_message("Hola mundo"), chunks=["Hola", " mundo"]))
    text_stream = stream(client, settings)

    assert list(text_stream) == ["Hola", " mundo"]
    assert list(text_stream) == []
    assert len(client.calls) == 1
    assert isinstance(text_stream.result, QueryResult)
