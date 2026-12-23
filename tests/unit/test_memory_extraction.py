"""Extracción de la memoria con el LLM simulado: consulta, validación, fallos y registro."""

import json
from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.prompts.loader import render_memory_prompt
from app.schemas.session import ExtractedAttachment, ProjectMetadata
from app.services.cache import InMemoryCache, ResponseCache
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MEMORY_UPDATE_SCHEMA, MemoryUpdate, extract_update
from tests.conftest import FakeLiteLLM, make_litellm_error, make_model_response

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
ATLAS = ProjectMetadata(project_name="Atlas", mentioned_technologies=["Rails", "React"])
MESSAGE = "Ya no usamos Rails. Seremos tres personas."
UPDATE = MemoryUpdate(
    project_name=None,
    assumed_team_size=3,
    agreed_scope=None,
    technologies_added=[],
    technologies_removed=["Rails"],
    constraints_added=[],
    constraints_removed=[],
    options_rejected=[],
)
PAYLOAD = UPDATE.model_dump_json()
FAILED = "session_memory_extraction_failed"
EXTRACTED = "session_memory_extracted"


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


def extraction(text: str | None = PAYLOAD, **kwargs: Any) -> Any:
    return make_model_response(text, input_tokens=1_500, output_tokens=120, **kwargs)


def with_fields(**fields: Any) -> str:
    return json.dumps({**UPDATE.model_dump(), **fields})


def named(events: list[Any], name: str) -> list[Any]:
    return [event for event in events if event["event"] == name]


# --- Consulta ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_valid_json_returns_the_update(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction()]})

    update = await extract_update(
        ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings
    )

    assert update == UPDATE
    assert fake.models_called() == [PRIMARY]


@pytest.mark.anyio
async def test_query_carries_the_extraction_prompt_and_the_strict_schema(
    settings: Settings,
) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction()]})
    system, user = render_memory_prompt(ATLAS, MESSAGE)

    await extract_update(ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings)

    call = fake.calls[0]
    # El system de project_memory/v1 y un único mensaje con la memoria y el texto del usuario.
    assert call["messages"] == [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    assert '"project_name": "Atlas"' in user
    assert f"<transcripcion>\n{MESSAGE}\n</transcripcion>" in user
    assert call["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "memory_update",
            "schema": MemoryUpdate.model_json_schema(),
            "strict": True,
        },
    }
    assert call["max_tokens"] == 2_048
    assert call["reasoning_effort"] == "low"


@pytest.mark.anyio
async def test_query_with_attachments_carries_their_escaped_text(settings: Settings) -> None:
    text = "El backend se hará con Laravel <8> & MySQL"
    attachments = (
        ExtractedAttachment(
            filename="propuesta.pdf",
            type="pdf",
            pages=1,
            pages_without_text=0,
            text=text,
            chars=len(text),
        ),
    )
    fake = FakeLiteLLM({PRIMARY: [extraction(), extraction()]})
    llm = gateway(settings, fake)

    await extract_update(ATLAS, MESSAGE, attachments=attachments, gateway=llm, settings=settings)
    await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)

    with_attachments, without = (call["messages"] for call in fake.calls)
    system, user = render_memory_prompt(ATLAS, MESSAGE, attachments=attachments)
    assert with_attachments == [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    assert user.startswith("<adjuntos>")
    assert "El backend se hará con Laravel &lt;8&gt; &amp; MySQL" in user
    # Sin adjuntos, la consulta es la de siempre.
    plain_system, plain_user = render_memory_prompt(ATLAS, MESSAGE)
    assert without == [
        {"role": "system", "content": plain_system},
        {"role": "user", "content": plain_user},
    ]
    assert "<adjuntos>" not in plain_user


@pytest.mark.anyio
async def test_events_say_where_the_extraction_comes_from(settings: Settings) -> None:
    text = "El backend se hará con Laravel"
    attachments = (
        ExtractedAttachment(
            filename="propuesta.pdf",
            type="pdf",
            pages=1,
            pages_without_text=0,
            text=text,
            chars=len(text),
        ),
    )
    fake = FakeLiteLLM({PRIMARY: [extraction(), extraction("no es JSON"), extraction()]})
    llm = gateway(settings, fake)

    with capture_logs() as logs:
        await extract_update(
            ATLAS, MESSAGE, attachments=attachments, gateway=llm, settings=settings
        )
        await extract_update(
            ATLAS, MESSAGE, attachments=attachments, gateway=llm, settings=settings
        )
        await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)

    assert [event["source"] for event in named(logs, EXTRACTED)] == ["attachments", "message"]
    assert [event["source"] for event in named(logs, FAILED)] == ["attachments"]


def test_schema_is_the_one_of_the_update_model() -> None:
    assert MEMORY_UPDATE_SCHEMA.name == "memory_update"
    assert MEMORY_UPDATE_SCHEMA.schema == MemoryUpdate.model_json_schema()
    assert MEMORY_UPDATE_SCHEMA.schema["additionalProperties"] is False


@pytest.mark.anyio
async def test_configured_parameters_reach_the_call(settings: Settings) -> None:
    configured = settings.model_copy(
        update={"session_memory_max_tokens": 512, "session_memory_effort": "medium"}
    )
    fake = FakeLiteLLM({PRIMARY: [extraction()]})

    await extract_update(ATLAS, MESSAGE, gateway=gateway(configured, fake), settings=configured)

    assert fake.calls[0]["max_tokens"] == 512
    assert fake.calls[0]["reasoning_effort"] == "medium"


@pytest.mark.anyio
async def test_empty_update_is_a_valid_result(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction(MemoryUpdate.empty().model_dump_json())]})

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, "¿Puedes detallarlo más?", gateway=gateway(settings, fake), settings=settings
        )

    assert update == MemoryUpdate.empty()
    assert named(events, FAILED) == []
    assert len(named(events, EXTRACTED)) == 1


@pytest.mark.anyio
async def test_fallback_serves_the_extraction(settings: Settings) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [extraction(model="gemini-3.5-flash-lite")],
        }
    )

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(single_try, fake), settings=single_try
        )

    assert update == UPDATE
    assert fake.models_called() == [PRIMARY, BACKUP]
    # El respaldo recibe el mismo esquema y los mismos parámetros.
    assert fake.calls[1]["response_format"] == fake.calls[0]["response_format"]
    assert fake.calls[1]["max_tokens"] == 2_048
    (event,) = named(events, EXTRACTED)
    assert (event["provider"], event["fallback_used"]) == ("gemini", True)


# --- Fallos: sin delta y con aviso -------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "Lo siento, no puedo ayudarte con eso.",
        "",
        "[]",
        "null",
        with_fields(assumed_team_size="tres"),
        with_fields(assumed_team_size="3"),
        with_fields(assumed_team_size=3.5),
        with_fields(technologies_added="Django"),
        with_fields(technologies_added=[1, 2]),
        with_fields(project_name=["Atlas"]),
        with_fields(notes="campo que no existe"),
        json.dumps({"project_name": "Orión"}),
        PAYLOAD[:-1],
    ],
    ids=[
        "texto",
        "vacio",
        "lista",
        "null",
        "entero_como_texto",
        "entero_entre_comillas",
        "decimal",
        "lista_como_texto",
        "lista_de_numeros",
        "texto_como_lista",
        "campo_desconocido",
        "campos_ausentes",
        "json_cortado",
    ],
)
@pytest.mark.anyio
async def test_invalid_output_returns_no_update(settings: Settings, content: str) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction(content)]})

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings
        )

    assert update is None
    (event,) = named(events, FAILED)
    assert (event["log_level"], event["reason"]) == ("warning", "invalid_output")
    assert named(events, EXTRACTED) == []


@pytest.mark.parametrize("content", [PAYLOAD[:40], PAYLOAD], ids=["cortado", "completo"])
@pytest.mark.anyio
async def test_truncated_output_returns_no_update(settings: Settings, content: str) -> None:
    """Con `length` no se confía en la salida, aunque el JSON parezca completo."""
    fake = FakeLiteLLM({PRIMARY: [extraction(content, finish_reason="length")]})

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings
        )

    assert update is None
    (event,) = named(events, FAILED)
    assert (event["log_level"], event["reason"]) == ("warning", "truncated")
    assert named(events, EXTRACTED) == []


@pytest.mark.anyio
async def test_provider_timeout_returns_no_update(settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("timeout")]})

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(single, fake), settings=single
        )

    assert update is None
    (event,) = named(events, FAILED)
    assert event["log_level"] == "warning"
    assert (event["reason"], event["error_type"]) == ("provider_error", "timeout")


@pytest.mark.anyio
async def test_all_providers_failing_returns_no_update(settings: Settings) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("timeout")],
            BACKUP: [make_litellm_error("timeout", model="gemini-3.5-flash-lite")],
        }
    )

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(single_try, fake), settings=single_try
        )

    assert update is None
    assert fake.models_called() == [PRIMARY, BACKUP]
    (event,) = named(events, FAILED)
    assert (event["reason"], event["error_type"]) == ("provider_error", "all_providers_failed")


@pytest.mark.anyio
async def test_refusal_returns_no_update(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction(None, finish_reason="content_filter")]})

    with capture_logs() as events:
        update = await extract_update(
            ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings
        )

    assert update is None
    assert fake.models_called() == [PRIMARY]
    (event,) = named(events, FAILED)
    assert event["log_level"] == "warning"
    assert (event["reason"], event["error_type"]) == ("provider_error", "refusal")


# --- Registro ----------------------------------------------------------------------------------


@pytest.mark.anyio
async def test_successful_extraction_is_logged_with_its_metrics(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction()]})

    with capture_logs() as events:
        await extract_update(ATLAS, MESSAGE, gateway=gateway(settings, fake), settings=settings)

    (event,) = named(events, EXTRACTED)
    assert event["log_level"] == "info"
    assert (event["provider"], event["model"]) == ("anthropic", "claude-haiku-5-5")
    assert (event["input_tokens"], event["output_tokens"]) == (1_500, 120)
    # 1.500 tokens de entrada a 0,10 USD/MTok y 120 de salida a 0,50 USD/MTok.
    assert event["cost_usd"] == pytest.approx(0.00021)
    assert event["latency_ms"] >= 0
    assert (event["cache_hit"], event["fallback_used"]) == (False, False)
    assert event["prompt_version"] == "v1"
    assert named(events, FAILED) == []


@pytest.mark.anyio
async def test_repeated_extraction_is_served_by_the_cache(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction()]})
    llm = gateway(settings, fake, cache=True)
    first = await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)

    with capture_logs() as events:
        second = await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)

    assert second == first == UPDATE
    assert len(fake.calls) == 1
    (event,) = named(events, EXTRACTED)
    assert event["cache_hit"] is True
    assert event["cost_usd"] == 0


@pytest.mark.anyio
async def test_cache_is_not_shared_between_memories_or_messages(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [extraction(), extraction(), extraction()]})
    llm = gateway(settings, fake, cache=True)

    await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)
    await extract_update(ProjectMetadata(), MESSAGE, gateway=llm, settings=settings)
    await extract_update(ATLAS, "Seremos cuatro", gateway=llm, settings=settings)

    assert len(fake.calls) == 3


@pytest.mark.anyio
async def test_no_event_contains_the_memory_the_message_or_the_output(
    settings: Settings,
) -> None:
    secret = "ZETA-7719"
    fake = FakeLiteLLM(
        {
            PRIMARY: [
                extraction(with_fields(project_name=secret)),
                extraction(with_fields(notes=secret)),
                extraction(f'{{"project_name": "{secret}"', finish_reason="length"),
                make_litellm_error("400"),
            ]
        }
    )
    llm = gateway(settings, fake)

    with capture_logs() as events:
        for _ in range(4):
            await extract_update(ATLAS, MESSAGE, gateway=llm, settings=settings)

    assert len(named(events, EXTRACTED)) == 1
    assert [event["reason"] for event in named(events, FAILED)] == [
        "invalid_output",
        "truncated",
        "provider_error",
    ]
    logged = repr(events)
    for private in ("Atlas", "Rails", MESSAGE, "tres personas", secret, "technologies_removed"):
        assert private not in logged
