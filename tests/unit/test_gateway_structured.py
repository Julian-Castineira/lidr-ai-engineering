"""Salida estructurada de la pasarela: esquema opcional, fallback, truncado y caché."""

import copy
from typing import Any

import pytest

from app.config import Effort, Settings
from app.services.cache import InMemoryCache, ResponseCache
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ChatMessage, OutputSchema, QueryError, QueryResult
from tests.conftest import FakeLiteLLM, make_litellm_error, make_model_response

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
SYSTEM = "Extraes los hechos del proyecto."
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Seremos tres personas"}]
SCHEMA = OutputSchema(
    name="memory_update",
    schema={
        "type": "object",
        "properties": {
            "project_name": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "team": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
        },
        "required": ["project_name", "team"],
        "additionalProperties": False,
    },
)
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {"name": "memory_update", "schema": SCHEMA.schema, "strict": True},
}
PAYLOAD = '{"project_name": null, "team": 3}'


def gateway(settings: Settings, fake: FakeLiteLLM, *, cache: bool = False) -> LLMGateway:
    base = LLMGateway.from_settings(settings)
    return LLMGateway(
        base.routes,
        settings=settings,
        cache=ResponseCache(InMemoryCache(16), ttl_s=60) if cache else None,
        completion=fake.completion,
        acompletion=fake.acompletion,
        sleep=fake.sleep,
        asleep=fake.asleep,
    )


async def ask(
    llm: LLMGateway,
    *,
    output_schema: OutputSchema | None = SCHEMA,
    max_tokens: int | None = None,
    effort: Effort | None = None,
) -> QueryResult | QueryError:
    return await llm.acomplete(
        MESSAGES, system=SYSTEM, max_tokens=max_tokens, effort=effort, output_schema=output_schema
    )


@pytest.mark.anyio
async def test_schema_is_requested_as_strict_json_schema(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_model_response(PAYLOAD, input_tokens=1_000, output_tokens=100)]}
    )

    result = await ask(gateway(settings, fake))

    assert fake.calls[0]["response_format"] == RESPONSE_FORMAT
    assert isinstance(result, QueryResult)
    # El JSON llega como texto, con las mismas métricas que cualquier otra consulta.
    assert result.content == PAYLOAD
    assert (result.input_tokens, result.output_tokens) == (1_000, 100)
    assert result.cost_usd == pytest.approx(0.00015)
    assert result.latency_ms >= 0
    assert (result.provider, result.stop_reason, result.fallback_used) == (
        "anthropic",
        "stop",
        False,
    )


@pytest.mark.anyio
async def test_query_without_schema_does_not_request_a_format(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response("Texto libre")]})

    result = await ask(gateway(settings, fake), output_schema=None)

    assert "response_format" not in fake.calls[0]
    assert isinstance(result, QueryResult)
    assert result.content == "Texto libre"


@pytest.mark.anyio
async def test_backup_receives_the_same_schema(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [make_model_response(PAYLOAD, model="gemini-3.5-flash-lite")],
        }
    )

    result = await ask(gateway(settings, fake))

    assert fake.models_called() == [PRIMARY, BACKUP]
    assert fake.calls[0]["response_format"] == RESPONSE_FORMAT
    assert fake.calls[1]["response_format"] == RESPONSE_FORMAT
    assert isinstance(result, QueryResult)
    assert (result.provider, result.fallback_used, result.content) == ("gemini", True, PAYLOAD)


@pytest.mark.anyio
async def test_schema_rejected_by_the_provider_is_not_hidden_by_the_backup(
    settings: Settings,
) -> None:
    # Sin respuestas para el respaldo: si la pasarela lo consultara, el doble fallaría.
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("400")]})

    result = await ask(gateway(settings, fake))

    assert isinstance(result, QueryError)
    assert (result.error_type, result.status_code) == ("bad_request", 400)
    assert fake.models_called() == [PRIMARY]


@pytest.mark.anyio
async def test_truncated_json_reports_length_and_is_not_cached(settings: Settings) -> None:
    partial = '{"project_name": "At'
    fake = FakeLiteLLM(
        {
            PRIMARY: [
                make_model_response(partial, finish_reason="length"),
                make_model_response(partial, finish_reason="length"),
            ]
        }
    )
    llm = gateway(settings, fake, cache=True)

    first = await ask(llm)
    second = await ask(llm)

    assert isinstance(first, QueryResult)
    assert isinstance(second, QueryResult)
    assert (first.stop_reason, first.content) == ("length", partial)
    assert second.cache_hit is False
    assert len(fake.calls) == 2


@pytest.mark.anyio
async def test_repeated_query_with_schema_is_a_hit_and_does_not_share_the_entry(
    settings: Settings,
) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_model_response(PAYLOAD), make_model_response("Texto libre")]}
    )
    llm = gateway(settings, fake, cache=True)

    first = await ask(llm)
    second = await ask(llm)

    assert isinstance(first, QueryResult)
    assert isinstance(second, QueryResult)
    assert first.cache_hit is False
    assert (second.cache_hit, second.content, second.cost_usd) == (True, PAYLOAD, 0.0)
    assert len(fake.calls) == 1

    # La misma consulta sin esquema es otra entrada: llama al LLM y no recibe el JSON.
    plain = await ask(llm, output_schema=None)

    assert isinstance(plain, QueryResult)
    assert (plain.cache_hit, plain.content) == (False, "Texto libre")
    assert len(fake.calls) == 2

    # Cada una sigue sirviendo su propia entrada.
    plain_again = await ask(llm, output_schema=None)
    structured_again = await ask(llm)

    assert isinstance(plain_again, QueryResult)
    assert isinstance(structured_again, QueryResult)
    assert (plain_again.cache_hit, plain_again.content) == (True, "Texto libre")
    assert (structured_again.cache_hit, structured_again.content) == (True, PAYLOAD)
    assert len(fake.calls) == 2


@pytest.mark.anyio
async def test_per_call_parameters_reach_the_provider(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(PAYLOAD)]})

    await ask(gateway(settings, fake), max_tokens=2_048, effort="low")

    assert fake.calls[0]["max_tokens"] == 2_048
    assert fake.calls[0]["reasoning_effort"] == "low"
    assert fake.calls[0]["response_format"] == RESPONSE_FORMAT


@pytest.mark.anyio
async def test_the_provider_library_gets_its_own_copy_of_the_schema(settings: Settings) -> None:
    # El esquema es un objeto compartido entre peticiones: si la biblioteca del proveedor lo
    # modificara al adaptarlo, el cambio no debe alcanzar a la consulta siguiente.
    original = copy.deepcopy(SCHEMA.schema)
    fake = FakeLiteLLM({PRIMARY: [make_model_response(PAYLOAD), make_model_response(PAYLOAD)]})
    llm = gateway(settings, fake)

    await ask(llm)
    sent = fake.calls[0]["response_format"]["json_schema"]["schema"]
    sent["properties"].clear()
    sent["additionalProperties"] = True
    await ask(llm)

    assert sent is not SCHEMA.schema
    assert SCHEMA.schema == original
    assert fake.calls[1]["response_format"] == RESPONSE_FORMAT


def test_streaming_does_not_request_a_format(settings: Settings) -> None:
    # La salida estructurada es solo de la consulta completa: el stream no cambia.
    fake = FakeLiteLLM({PRIMARY: [[]]})

    list(gateway(settings, fake).stream(MESSAGES, system=SYSTEM))

    assert "response_format" not in fake.calls[0]
