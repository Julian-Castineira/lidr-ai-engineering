"""Endpoints de las sesiones con el LLM simulado: creación, estado, turnos, errores y concurrencia.

El cliente es `httpx.AsyncClient` sobre `ASGITransport`: la aplicación se ejecuta en el bucle de
eventos del test, sin red, y eso permite tener dos peticiones en curso a la vez.
"""

import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AsyncExitStack
from typing import Any

import anyio
import httpx
import pytest
import structlog
from fastapi import FastAPI
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.prompts.loader import render_session_prompt
from app.routers.estimations import get_llm_gateway
from app.routers.sessions import get_session_store
from app.routers.sessions import router as sessions_router
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import ProjectMetadata, TurnRequest
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MemoryUpdate
from app.services.sessions import InMemorySessionStore, build_session_store
from tests.conftest import (
    FakeLiteLLM,
    HeldCall,
    LiteScript,
    make_litellm_error,
    make_model_response,
)

pytestmark = pytest.mark.anyio

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
TRANSCRIPT = (
    "Reunión con Ana Pérez, del club: quieren una plataforma web para reservar pistas de "
    "pádel, con pago online y un panel de ocupación para el club."
)
OTHER_TRANSCRIPT = (
    "Reunión con Luis Gómez, de la academia: necesitan un portal de matrículas con pasarela "
    "de pago y un panel para el profesorado."
)
ESTIMATION = (
    "## Estimación: Plataforma de reservas\n\n"
    "| Tarea | Rol | Horas | Coste (EUR) |\n|---|---|---|---|\n"
    "| Reservas y pagos | desarrollo | 80 | 5.000,00 |\n\n"
    "**Total de horas:** 80\n**Coste total:** 5.000,00 EUR\n"
    "**Equipo recomendado:** 4 personas (2 desarrolladores, 1 diseñador y 1 QA)\n"
    "**Duración:** 4 semanas"
)
SECOND_ESTIMATION = ESTIMATION + "\n\n**Cambios:** el equipo pasa a ser de tres personas."
PARAMS = {"project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}
EMPTY_MEMORY: dict[str, Any] = {
    "project_name": None,
    "assumed_team_size": None,
    "mentioned_technologies": [],
    "agreed_scope": None,
    "explicit_constraints": [],
    "rejected_options": [],
}
ATLAS_FACTS: dict[str, Any] = {"project_name": "Atlas", "technologies_added": ["React", "Django"]}
ATLAS_MEMORY: dict[str, Any] = {
    **EMPTY_MEMORY,
    "project_name": "Atlas",
    "mentioned_technologies": ["React", "Django"],
}
UNKNOWN_SESSION = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"
ONE_MEBIBYTE = 1024 * 1024


def estimation(text: str | None = ESTIMATION, **kwargs: Any) -> Any:
    return make_model_response(text, input_tokens=4_000, output_tokens=1_000, **kwargs)


def extraction(**facts: Any) -> Any:
    update = MemoryUpdate.empty().model_copy(update=facts)
    return make_model_response(update.model_dump_json(), input_tokens=1_500, output_tokens=120)


def named(events: list[Any], name: str) -> list[Any]:
    return [event for event in events if event["event"] == name]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def store_with(settings: Settings, clock: FakeClock) -> InMemorySessionStore:
    return InMemorySessionStore(
        max_sessions=settings.session_max_sessions,
        ttl_s=settings.session_ttl_s,
        max_turns=settings.session_max_turns,
        max_history_chars=settings.session_max_history_chars,
        clock=clock,
    )


class Api:
    """La aplicación con el router de sesiones, un LLM simulado y un cliente HTTP en memoria."""

    def __init__(
        self, settings: Settings, fake: FakeLiteLLM, store: InMemorySessionStore | None
    ) -> None:
        self.fake = fake
        self.store = store or build_session_store(settings)
        gateway = LLMGateway.from_settings(
            settings,
            completion=fake.completion,
            acompletion=fake.acompletion,
            sleep=fake.sleep,
            asleep=fake.asleep,
        )
        app = FastAPI()
        app.include_router(sessions_router, prefix="/api/v1")
        app.dependency_overrides[get_llm_gateway] = lambda: gateway
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session_store] = lambda: self.store
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    async def create(self) -> str:
        response = await self.client.post("/api/v1/sessions")
        assert response.status_code == 201
        return str(response.json()["session_id"])

    async def turn(
        self,
        session_id: str,
        transcript: str = TRANSCRIPT,
        *,
        omit: str | None = None,
        query: dict[str, str] | None = None,
        **fields: str,
    ) -> httpx.Response:
        form = {"transcript": transcript, **PARAMS, **fields}
        if omit is not None:
            del form[omit]
        return await self.client.post(
            f"/api/v1/sessions/{session_id}/estimate",
            # Con el nombre de fichero nulo, httpx envía cada valor como un campo de texto de
            # un formulario multipart/form-data.
            files={name: (None, value) for name, value in form.items()},
            params=query,
        )

    async def state(self, session_id: str) -> httpx.Response:
        return await self.client.get(f"/api/v1/sessions/{session_id}")

    def sent(self, call: int) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = self.fake.calls[call]["messages"]
        return messages

    def estimation_queries(self) -> list[list[dict[str, str]]]:
        """Mensajes de las consultas de estimación (las de extracción llevan un esquema)."""
        return [call["messages"] for call in self.fake.calls if "response_format" not in call]


Serve = Callable[..., Api]


@pytest.fixture
async def serve(settings: Settings, anyio_backend: str) -> AsyncIterator[Serve]:
    """Fábrica de `Api` con la cola de respuestas del LLM; cierra los clientes al terminar."""
    async with AsyncExitStack() as stack:

        def build(
            *responses: LiteScript,
            backup: Sequence[LiteScript] = (),
            config: Settings | None = None,
            store: InMemorySessionStore | None = None,
        ) -> Api:
            fake = FakeLiteLLM({PRIMARY: list(responses), BACKUP: list(backup)})
            api = Api(config or settings, fake, store)
            stack.push_async_callback(api.client.aclose)
            return api

        yield build


# --- Los dos tests del enunciado ---------------------------------------------------------------


async def test_continuity_second_turn_carries_the_project_memory(serve: Serve) -> None:
    """Test de continuidad: la memoria del primer turno llega al system prompt del segundo."""
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(assumed_team_size=3),
    )
    session_id = await api.create()

    first = await api.turn(session_id)
    second = await api.turn(session_id, "Seremos tres personas")

    assert (first.status_code, second.status_code) == (200, 200)
    # La memoria se actualiza en cada turno y viaja en la respuesta.
    assert first.json()["project_metadata"] == ATLAS_MEMORY
    assert first.json()["memory_updated"] is True
    assert second.json()["project_metadata"] == {**ATLAS_MEMORY, "assumed_team_size": 3}
    assert second.json()["memory_updated"] is True
    # El primer system prompt no tiene memoria; el segundo la lleva con el nombre del proyecto.
    first_system, second_system = (query[0] for query in api.estimation_queries())
    assert first_system["role"] == second_system["role"] == "system"
    assert "<project_metadata>" not in first_system["content"]
    assert "<project_metadata>" in second_system["content"]
    assert "- Nombre del proyecto: Atlas" in second_system["content"]
    assert "- Tecnologías: React, Django" in second_system["content"]
    state = (await api.state(session_id)).json()
    assert state["project_metadata"] == {**ATLAS_MEMORY, "assumed_team_size": 3}


def numbered_message(number: int) -> str:
    return f"Mensaje número {number} del cliente. " + "x" * 50


async def test_window_never_sends_more_than_max_turns(serve: Serve, settings: Settings) -> None:
    """Test de la ventana: tras 8 turnos, cada consulta lleva como mucho SESSION_MAX_TURNS."""
    assert settings.session_max_turns == 6
    responses = [
        item
        for number in range(1, 10)
        for item in (
            estimation(f"## Estimación: Atlas\n\nVersión {number}"),
            # El octavo mensaje fija el equipo: la memoria cambia con la ventana ya llena.
            extraction(assumed_team_size=5) if number == 8 else extraction(),
        )
    ]
    api = serve(*responses)
    session_id = await api.create()

    for number in range(1, 9):
        assert (await api.turn(session_id, numbered_message(number))).status_code == 200
    state = (await api.state(session_id)).json()
    ninth = await api.turn(session_id, numbered_message(9))

    assert (state["turn_count"], state["history_turns"], state["max_turns"]) == (8, 6, 6)
    assert (ninth.status_code, ninth.json()["turn"]) == (200, 9)
    queries = api.estimation_queries()
    assert len(queries) == 9
    for number, messages in enumerate(queries, start=1):
        previous = messages[1:-1]
        # Todas llevan el system prompt, y nunca más turnos anteriores que el máximo.
        assert messages[0]["role"] == "system"
        assert len(previous) == 2 * min(number - 1, settings.session_max_turns)
        assert [message["role"] for message in previous] == ["user", "assistant"] * (
            len(previous) // 2
        )
        assert messages[-1]["role"] == "user"
    # La novena: el system prompt, los 12 mensajes de los turnos 3 a 8 y el mensaje nuevo.
    last = queries[-1]
    assert len(last) == 14
    for offset, turn_number in enumerate(range(3, 9)):
        user, answer = last[1 + 2 * offset], last[2 + 2 * offset]
        assert f"Mensaje número {turn_number} del cliente" in user["content"]
        assert answer["content"].endswith(f"Versión {turn_number}")
    assert "Mensaje número 9 del cliente" in last[13]["content"]
    conversation = "\n".join(message["content"] for message in last[1:])
    for dropped in (1, 2):
        assert f"Mensaje número {dropped} del cliente" not in conversation
        assert f"Versión {dropped}" not in conversation
    # El system prompt no sale del historial: el de la novena consulta es el de ese turno, con
    # la memoria tal como quedó tras el octavo, y no el de un turno anterior.
    memory = ProjectMetadata(**state["project_metadata"])
    assert (memory.project_name, memory.assumed_team_size) == ("Atlas", 5)
    ninth_system, _ = render_session_prompt(
        TurnRequest(
            transcript=numbered_message(9),
            project_type=ProjectType(PARAMS["project_type"]),
            detail_level=DetailLevel(PARAMS["detail_level"]),
            output_format=OutputFormat(PARAMS["output_format"]),
        ),
        project_metadata=memory,
        follow_up=True,
        settings=settings,
    )
    assert last[0]["content"] == ninth_system
    assert last[0]["content"] != queries[7][0]["content"]


# --- Creación ----------------------------------------------------------------------------------


async def test_create_session_returns_an_empty_state(serve: Serve) -> None:
    api = serve()

    response = await api.client.post("/api/v1/sessions")

    assert response.status_code == 201
    body = response.json()
    assert uuid.UUID(body["session_id"]).version == 4
    assert body == {
        "session_id": body["session_id"],
        "turn_count": 0,
        "history_turns": 0,
        "max_turns": 6,
        "project_metadata": EMPTY_MEMORY,
    }
    assert api.fake.calls == []


async def test_sessions_get_distinct_identifiers(serve: Serve) -> None:
    api = serve()

    assert await api.create() != await api.create()


async def test_max_turns_comes_from_the_configuration(serve: Serve, settings: Settings) -> None:
    api = serve(config=settings.model_copy(update={"session_max_turns": 3}))

    response = await api.client.post("/api/v1/sessions")

    assert response.json()["max_turns"] == 3


# --- Estado ------------------------------------------------------------------------------------


async def test_state_has_counters_and_memory_but_no_texts(serve: Serve) -> None:
    api = serve(
        estimation(), extraction(**ATLAS_FACTS), estimation(SECOND_ESTIMATION), extraction()
    )
    session_id = await api.create()
    await api.turn(session_id)
    await api.turn(session_id, "Seremos tres personas")

    response = await api.state(session_id)

    assert response.status_code == 200
    assert response.json() == {
        "session_id": session_id,
        "turn_count": 2,
        "history_turns": 2,
        "max_turns": 6,
        "project_metadata": ATLAS_MEMORY,
    }
    for text in ("Ana Pérez", "pádel", "Seremos tres personas", "Reservas y pagos", "5.000,00"):
        assert text not in response.text


async def test_malformed_identifier_is_422(serve: Serve) -> None:
    api = serve()

    state = await api.state("no-es-un-uuid")
    turn = await api.turn("no-es-un-uuid")

    assert (state.status_code, turn.status_code) == (422, 422)
    assert state.json()["detail"][0]["loc"] == ["path", "session_id"]
    assert api.fake.calls == []


async def test_memory_of_a_session_is_not_visible_in_another(serve: Serve) -> None:
    api = serve(estimation(), extraction(**ATLAS_FACTS))
    with_memory = await api.create()
    other = await api.create()
    await api.turn(with_memory)

    state = (await api.state(other)).json()

    assert (state["turn_count"], state["project_metadata"]) == (0, EMPTY_MEMORY)
    assert (await api.state(with_memory)).json()["project_metadata"] == ATLAS_MEMORY


# --- Turno -------------------------------------------------------------------------------------


async def test_first_turn_returns_the_estimation(serve: Serve) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()

    response = await api.turn(session_id)

    assert response.status_code == 200
    body = response.json()
    assert (body["estimation"], body["turn"]) == (ESTIMATION, 1)
    # La consulta de estimación: el system prompt y un único mensaje con la transcripción.
    system, user = api.sent(0)
    assert (system["role"], user["role"]) == ("system", "user")
    assert "estimador experto" in system["content"]
    assert f"<transcripcion>\n{TRANSCRIPT}\n</transcripcion>" in user["content"]


async def test_second_turn_sends_the_history_in_order(serve: Serve) -> None:
    api = serve(estimation(), extraction(), estimation(SECOND_ESTIMATION), extraction())
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "Seremos tres personas")

    assert response.json()["turn"] == 2
    system, first_user, first_answer, new_user = api.sent(2)
    assert system["role"] == "system"
    # El primer mensaje viaja tal como se envió, seguido de su estimación y del mensaje nuevo.
    assert first_user == api.sent(0)[1]
    assert first_answer == {"role": "assistant", "content": ESTIMATION}
    assert new_user["role"] == "user"
    assert "<transcripcion>\nSeremos tres personas\n</transcripcion>" in new_user["content"]


async def test_parameters_travel_with_each_turn(serve: Serve) -> None:
    api = serve(estimation(), extraction(), estimation(SECOND_ESTIMATION), extraction())
    session_id = await api.create()
    await api.turn(session_id, output_format="line_items")

    response = await api.turn(session_id, "Mejor en formato narrativo", output_format="narrative")

    assert response.status_code == 200
    first_system, second_system = (query[0]["content"] for query in api.estimation_queries())
    assert "Una tabla de partidas" in first_system
    assert "Tres párrafos de texto, sin tablas" in second_system
    assert "Una tabla de partidas" not in second_system


async def test_turn_response_contract(serve: Serve) -> None:
    api = serve(estimation(), extraction(**ATLAS_FACTS))
    session_id = await api.create()

    response = await api.turn(session_id)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "estimation",
        "model",
        "provider",
        "fallback_used",
        "cache_hit",
        "prompt_version",
        "usage",
        "finish_reason",
        "latency_ms",
        "cost_usd",
        "created_at",
        "session_id",
        "turn",
        "project_metadata",
        "memory_updated",
    }
    assert (body["session_id"], body["turn"]) == (session_id, 1)
    assert body["estimation"] == ESTIMATION
    assert (body["model"], body["provider"]) == ("claude-haiku-5-5", "anthropic")
    assert (body["fallback_used"], body["cache_hit"]) == (False, False)
    assert body["prompt_version"] == "v4"
    # Las métricas son las de la consulta de estimación, no las de la extracción (1.500 + 120).
    assert body["usage"] == {"input_tokens": 4_000, "output_tokens": 1_000, "total_tokens": 5_000}
    assert body["finish_reason"] == "stop"
    assert body["latency_ms"] >= 0
    assert body["cost_usd"] == pytest.approx(0.0009)
    assert body["created_at"].endswith("Z")
    assert body["project_metadata"] == ATLAS_MEMORY
    assert body["memory_updated"] is True


async def test_same_first_message_in_another_session_is_served_by_the_cache(
    serve: Serve,
) -> None:
    api = serve(estimation(), extraction(**ATLAS_FACTS))
    first_session = await api.create()
    second_session = await api.create()
    first = (await api.turn(first_session)).json()

    response = await api.turn(second_session)

    assert response.status_code == 200
    body = response.json()
    assert body["estimation"] == first["estimation"]
    assert (body["cache_hit"], body["cost_usd"]) == (True, 0)
    assert (body["session_id"], body["turn"]) == (second_session, 1)
    assert body["project_metadata"] == first["project_metadata"]
    # Ni la estimación ni la extracción del segundo turno llaman al LLM.
    assert len(api.fake.calls) == 2


async def test_backup_serves_the_estimation(serve: Serve) -> None:
    api = serve(
        make_litellm_error("529"),
        extraction(),
        backup=[estimation(model="gemini-3.5-flash-lite")],
    )
    session_id = await api.create()

    response = await api.turn(session_id)

    assert response.status_code == 200
    body = response.json()
    assert (body["provider"], body["model"]) == ("gemini", "gemini-3.5-flash-lite")
    assert body["fallback_used"] is True


@pytest.mark.parametrize("version", ["v3", "v99"])
async def test_prompt_version_in_the_query_is_ignored(serve: Serve, version: str) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()

    response = await api.turn(session_id, query={"prompt_version": version})

    assert response.status_code == 200
    assert response.json()["prompt_version"] == "v4"
    # La sección de conversación solo existe desde la v4.
    assert "<conversacion>" in api.sent(0)[0]["content"]


async def test_failed_extraction_still_answers_and_keeps_the_memory(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        make_model_response("esto no es JSON"),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "El proyecto se llama Orión y usaremos Vue")

    assert response.status_code == 200
    body = response.json()
    assert (body["estimation"], body["turn"]) == (SECOND_ESTIMATION, 2)
    assert body["project_metadata"] == ATLAS_MEMORY
    assert body["memory_updated"] is False
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["project_metadata"]) == (2, ATLAS_MEMORY)


async def test_history_budget_keeps_only_the_latest_turn(serve: Serve, settings: Settings) -> None:
    tiny_budget = settings.model_copy(update={"session_max_history_chars": 1})
    api = serve(
        estimation(), extraction(), estimation(SECOND_ESTIMATION), extraction(), config=tiny_budget
    )
    session_id = await api.create()

    await api.turn(session_id)
    await api.turn(session_id, "Seremos tres personas")

    # Cada turno supera el presupuesto él solo: se conserva el más reciente y nada más.
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["history_turns"]) == (2, 1)


# --- Sesión inexistente o caducada -------------------------------------------------------------


async def test_state_of_an_unknown_session_is_404(serve: Serve) -> None:
    api = serve()

    response = await api.state(UNKNOWN_SESSION)

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert set(detail) == {"error_type", "message"}
    assert detail["error_type"] == "session_not_found"
    assert detail["message"]


async def test_turn_on_an_unknown_session_is_404_without_calling_the_llm(serve: Serve) -> None:
    api = serve(estimation(), extraction())

    response = await api.turn(UNKNOWN_SESSION)

    assert response.status_code == 404
    assert response.json()["detail"]["error_type"] == "session_not_found"
    assert api.fake.calls == []


@pytest.mark.parametrize(
    "invalid_form",
    [{"omit": "transcript"}, {"output_format": "pdf"}, {"transcript": "corto"}],
    ids=["sin_transcript", "valor_fuera_de_la_lista", "mensaje_corto"],
)
async def test_unknown_session_wins_over_an_invalid_form(
    serve: Serve, invalid_form: dict[str, Any]
) -> None:
    api = serve()

    response = await api.turn(UNKNOWN_SESSION, **invalid_form)

    assert response.status_code == 404
    assert response.json()["detail"]["error_type"] == "session_not_found"


async def test_expired_and_unknown_sessions_answer_the_same(
    serve: Serve, settings: Settings
) -> None:
    clock = FakeClock()
    api = serve(store=store_with(settings, clock))
    expired = await api.create()
    clock.advance(settings.session_ttl_s + 1)

    responses = [await api.state(expired), await api.state(UNKNOWN_SESSION)]

    assert [response.status_code for response in responses] == [404, 404]
    assert responses[0].json() == responses[1].json()


async def test_turn_on_an_expired_session_is_404(serve: Serve, settings: Settings) -> None:
    clock = FakeClock()
    api = serve(estimation(), extraction(), store=store_with(settings, clock))
    session_id = await api.create()
    clock.advance(settings.session_ttl_s + 1)

    response = await api.turn(session_id)

    assert response.status_code == 404
    assert response.json()["detail"]["error_type"] == "session_not_found"
    assert api.fake.calls == []


async def test_activity_renews_the_expiry(serve: Serve, settings: Settings) -> None:
    assert settings.session_ttl_s == 3_600
    clock = FakeClock()
    api = serve(store=store_with(settings, clock))
    session_id = await api.create()

    clock.advance(3_000)
    first_read = await api.state(session_id)
    clock.advance(3_000)
    second_read = await api.state(session_id)

    # 6.000 s después de crearla, pero solo 3.000 desde la última consulta.
    assert (first_read.status_code, second_read.status_code) == (200, 200)


async def test_oldest_session_is_dropped_at_the_maximum(serve: Serve, settings: Settings) -> None:
    api = serve(config=settings.model_copy(update={"session_max_sessions": 2}))
    oldest = await api.create()
    newer = await api.create()

    newest = await api.create()

    statuses = [(await api.state(session)).status_code for session in (oldest, newer, newest)]
    assert statuses == [404, 200, 200]


# --- Validación del turno ----------------------------------------------------------------------


@pytest.mark.parametrize("transcript", ["a" * 49, "  " + "a" * 49 + " \n"])
async def test_first_message_shorter_than_the_minimum_is_422(serve: Serve, transcript: str) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, transcript)

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "transcript"]
    assert "50" in error["msg"]
    assert error["ctx"] == {"min_length": 50}
    # El 422 no devuelve el texto enviado.
    assert "input" not in error
    assert "a" * 49 not in response.text
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_short_message_is_accepted_after_the_first_turn(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(project_name="Atlas", technologies_added=["Rails", "React"]),
        estimation(SECOND_ESTIMATION),
        extraction(technologies_removed=["Rails"]),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "Ya no usamos Rails")

    assert response.status_code == 200
    memory = response.json()["project_metadata"]
    assert memory["mentioned_technologies"] == ["React"]
    assert memory["rejected_options"] == ["Rails"]


@pytest.mark.parametrize("transcript", ["", "   ", "\n\t "], ids=["vacio", "espacios", "saltos"])
async def test_empty_message_is_422(serve: Serve, transcript: str) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, transcript)

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "transcript"]
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


async def test_message_longer_than_the_maximum_is_422_in_any_turn(
    serve: Serve, settings: Settings
) -> None:
    assert settings.estimation_max_transcription_chars == 60_000
    api = serve(estimation(), extraction())
    session_id = await api.create()
    too_long = "a" * 60_001

    in_the_first_turn = await api.turn(session_id, too_long)
    await api.turn(session_id)
    in_a_later_turn = await api.turn(session_id, too_long)

    for response in (in_the_first_turn, in_a_later_turn):
        assert response.status_code == 422
        (error,) = response.json()["detail"]
        assert error["loc"] == ["body", "transcript"]
        assert "60000" in error["msg"]
        assert error["ctx"] == {"max_length": 60_000}
        assert "input" not in error
        assert "a" * 100 not in response.text
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


async def test_length_limits_are_inclusive_and_ignore_surrounding_spaces(
    serve: Serve, settings: Settings
) -> None:
    limited = settings.model_copy(update={"estimation_max_transcription_chars": 200})
    api = serve(
        estimation(), extraction(), estimation(SECOND_ESTIMATION), extraction(), config=limited
    )
    session_id = await api.create()

    at_the_minimum = await api.turn(session_id, "  " + "a" * 50 + " \n")
    at_the_maximum = await api.turn(session_id, " " + "b" * 200 + " ")
    over_the_maximum = await api.turn(session_id, "c" * 201)

    assert [r.status_code for r in (at_the_minimum, at_the_maximum, over_the_maximum)] == [
        200,
        200,
        422,
    ]
    assert over_the_maximum.json()["detail"][0]["ctx"] == {"max_length": 200}
    # El texto llega al modelo sin los espacios de los extremos.
    assert "<transcripcion>\n" + "a" * 50 + "\n</transcripcion>" in api.sent(0)[1]["content"]


async def test_missing_field_is_named(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, omit="detail_level")

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["body", "detail_level"]]
    # El error de un campo no devuelve el contenido de los demás.
    assert "Ana Pérez" not in response.text
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_value_outside_the_list_names_the_allowed_values(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, output_format="pdf")

    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "output_format"]
    assert "'phases_table', 'line_items' or 'narrative'" in error["msg"]
    assert "Ana Pérez" not in response.text
    assert api.fake.calls == []


async def test_file_in_the_transcript_field_is_rejected_without_its_content(
    serve: Serve,
) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        files={
            "transcript": ("notas.txt", b"contenido privado del fichero " * 3),
            **{name: (None, value) for name, value in PARAMS.items()},
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "transcript"]
    assert "contenido privado" not in response.text
    assert api.fake.calls == []


# --- Formulario ilegible o campo demasiado grande ----------------------------------------------


async def test_field_over_one_mebibyte_is_400(serve: Serve) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "a" * (ONE_MEBIBYTE + 1))

    assert response.status_code == 400
    assert "aaaa" not in response.text
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


@pytest.mark.parametrize(
    "content_type",
    ["multipart/form-data; boundary=limite", "multipart/form-data"],
    ids=["cuerpo_sin_partes", "sin_limite_declarado"],
)
async def test_malformed_form_is_400(serve: Serve, content_type: str) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        content="esto no es un formulario: Ana Pérez".encode(),
        headers={"content-type": content_type},
    )

    assert response.status_code == 400
    assert "Ana Pérez" not in response.text
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_oversized_field_wins_over_the_unknown_session(serve: Serve) -> None:
    api = serve()

    response = await api.turn(UNKNOWN_SESSION, "a" * (ONE_MEBIBYTE + 1))

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("content", "headers"),
    [
        (
            '{"transcript": "Ana Pérez quiere una web"}'.encode(),
            {"content-type": "application/json"},
        ),
        ("Ana Pérez quiere una web".encode(), {"content-type": "text/plain; charset=utf-8"}),
        (b"", {}),
    ],
    ids=["json", "texto", "sin_cuerpo"],
)
async def test_body_that_is_not_a_form_is_400(
    serve: Serve, content: bytes, headers: dict[str, str]
) -> None:
    # Sin la comprobación, el framework lo lee como un formulario vacío: 422 por cuatro campos
    # que «faltan», o 404 si la sesión no existe.
    api = serve(estimation(), extraction())
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate", content=content, headers=headers
    )

    assert response.status_code == 400
    assert "multipart/form-data" in response.json()["detail"]
    assert "Ana Pérez" not in response.text
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


@pytest.mark.parametrize(
    "session_id",
    [UNKNOWN_SESSION, "no-es-un-uuid"],
    ids=["sesion_inexistente", "identificador_mal_formado"],
)
async def test_body_that_is_not_a_form_wins_over_any_other_check(
    serve: Serve, session_id: str
) -> None:
    api = serve()

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate", json={"transcript": TRANSCRIPT, **PARAMS}
    )

    assert response.status_code == 400
    assert api.fake.calls == []


async def test_urlencoded_form_is_read_as_a_form(serve: Serve) -> None:
    # El contrato documentado es multipart, pero un formulario urlencoded también es legible.
    api = serve(estimation(), extraction())
    session_id = await api.create()

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate", data={"transcript": TRANSCRIPT, **PARAMS}
    )

    assert response.status_code == 200
    assert response.json()["turn"] == 1


# --- Turno atómico -----------------------------------------------------------------------------


async def test_provider_failure_leaves_the_session_untouched(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_litellm_error("529"),
        backup=[make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")],
    )
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()
    history_before = api.store.get(session_id).messages()  # type: ignore[union-attr]

    response = await api.turn(session_id, "Seremos cuatro personas")

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["error_type"] == "all_providers_failed"
    assert "error 529" not in detail["message"]
    # Mismo contador, misma memoria y mismo historial.
    assert (await api.state(session_id)).json() == before
    assert before["turn_count"] == 1
    assert api.store.get(session_id).messages() == history_before  # type: ignore[union-attr]


async def test_refusal_is_422_and_leaves_the_session_untouched(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_model_response(None, finish_reason="content_filter"),
    )
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()

    response = await api.turn(session_id, "Seremos cuatro personas")

    assert response.status_code == 422
    assert response.json()["detail"]["error_type"] == "refusal"
    assert (await api.state(session_id)).json() == before


async def test_timeout_is_504_without_the_provider_message(
    serve: Serve, settings: Settings
) -> None:
    # Un solo modelo y sin reintentos: el timeout llega tal cual al endpoint.
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    api = serve(
        estimation(), extraction(**ATLAS_FACTS), make_litellm_error("timeout"), config=single
    )
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()

    response = await api.turn(session_id, "Seremos cuatro personas")

    assert response.status_code == 504
    detail = response.json()["detail"]
    assert detail["error_type"] == "timeout"
    assert "error timeout del proveedor" not in response.text
    assert (await api.state(session_id)).json() == before


async def test_retry_after_a_failure_stores_the_message_once(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_litellm_error("529"),
        estimation(SECOND_ESTIMATION),
        extraction(),
        backup=[make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")],
    )
    session_id = await api.create()
    await api.turn(session_id)
    failed = await api.turn(session_id, "Seremos cuatro personas")

    retried = await api.turn(session_id, "Seremos cuatro personas")

    assert (failed.status_code, retried.status_code) == (503, 200)
    assert retried.json()["turn"] == 2
    history = api.store.get(session_id).messages()  # type: ignore[union-attr]
    assert [message["role"] for message in history] == ["user", "assistant"] * 2
    assert sum("Seremos cuatro personas" in message["content"] for message in history) == 1


async def test_truncated_estimation_is_returned_and_saved(serve: Serve) -> None:
    partial = "## Estimación: Plataforma de reservas\n\n| Tarea | Rol |"
    api = serve(estimation(partial, finish_reason="length"), extraction())
    session_id = await api.create()

    response = await api.turn(session_id)

    assert response.status_code == 200
    body = response.json()
    assert (body["estimation"], body["finish_reason"], body["turn"]) == (partial, "length", 1)
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["history_turns"]) == (1, 1)


# --- Un turno a la vez por sesión --------------------------------------------------------------


async def test_simultaneous_turn_is_409_without_calling_the_llm(serve: Serve) -> None:
    held = HeldCall(estimation())
    api = serve(held, extraction(**ATLAS_FACTS))
    session_id = await api.create()
    finished: list[httpx.Response] = []

    async def first_turn() -> None:
        finished.append(await api.turn(session_id))

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(first_turn)
            await held.started.wait()
            # El primer turno está esperando al LLM: llega otro turno válido a la misma sesión.
            busy = await api.turn(session_id, OTHER_TRANSCRIPT)
            state_meanwhile = await api.state(session_id)
            calls_meanwhile = len(api.fake.calls)
            held.release()

    assert busy.status_code == 409
    detail = busy.json()["detail"]
    assert set(detail) == {"error_type", "message"}
    assert detail["error_type"] == "session_busy"
    assert detail["message"]
    # El turno rechazado no consulta al LLM ni modifica la sesión, y no bloquea las lecturas.
    assert calls_meanwhile == 1
    assert (state_meanwhile.status_code, state_meanwhile.json()["turn_count"]) == (200, 0)
    (first,) = finished
    assert (first.status_code, first.json()["turn"]) == (200, 1)
    # El LLM solo ha recibido las dos consultas del primer turno.
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


async def test_session_accepts_a_turn_after_the_previous_one_ends(serve: Serve) -> None:
    api = serve(
        make_litellm_error("529"),
        estimation(),
        extraction(),
        estimation(SECOND_ESTIMATION),
        extraction(),
        backup=[make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")],
    )
    session_id = await api.create()

    after_nothing = await api.turn(session_id)
    after_an_error = await api.turn(session_id)
    after_an_estimation = await api.turn(session_id, "Seremos tres personas")

    statuses = [r.status_code for r in (after_nothing, after_an_error, after_an_estimation)]
    assert statuses == [503, 200, 200]
    assert (after_an_error.json()["turn"], after_an_estimation.json()["turn"]) == (1, 2)


async def test_session_is_released_after_an_unexpected_error(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()
    # Sin respuestas programadas, el LLM simulado lanza un error que no es del proveedor.
    with pytest.raises(AssertionError, match="sin respuestas"):
        await api.turn(session_id)
    api.fake.script[PRIMARY] += [estimation(), extraction()]

    response = await api.turn(session_id)

    assert (response.status_code, response.json()["turn"]) == (200, 1)


async def test_turn_of_another_session_does_not_wait(serve: Serve) -> None:
    held = HeldCall(estimation())
    api = serve(held, estimation(SECOND_ESTIMATION), extraction(), extraction())
    busy_session = await api.create()
    free_session = await api.create()
    finished: list[httpx.Response] = []

    async def held_turn() -> None:
        finished.append(await api.turn(busy_session))

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(held_turn)
            await held.started.wait()
            # La otra sesión completa su turno mientras el primero sigue esperando al LLM.
            response = await api.turn(free_session, OTHER_TRANSCRIPT)
            assert finished == []
            held.release()

    assert (response.status_code, response.json()["turn"]) == (200, 1)
    assert response.json()["estimation"] == SECOND_ESTIMATION
    (first,) = finished
    assert (first.status_code, first.json()["session_id"]) == (200, busy_session)


# --- Registro ----------------------------------------------------------------------------------


async def test_session_created_is_logged_with_the_active_sessions(serve: Serve) -> None:
    api = serve()

    with capture_logs() as events:
        first = await api.create()
        second = await api.create()

    created = named(events, "session_created")
    assert [event["active_sessions"] for event in created] == [1, 2]
    assert {event["log_level"] for event in created} == {"info"}
    # El identificador completo es la credencial de la sesión: no se registra.
    assert first not in repr(events)
    assert second not in repr(events)


async def test_failed_turn_logs_the_failure_and_no_completed_turn(serve: Serve) -> None:
    api = serve(
        make_litellm_error("529"),
        backup=[make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")],
    )
    session_id = await api.create()

    with capture_logs() as events:
        await api.turn(session_id)

    assert [event["error_type"] for event in named(events, "estimation_failed")] == [
        "all_providers_failed"
    ]
    assert named(events, "session_turn_completed") == []
    assert "Ana Pérez" not in repr(events)


async def test_creating_a_session_binds_it_to_the_log_context(serve: Serve) -> None:
    # El identificador de una sesión nueva no viene en la ruta: lo vincula el endpoint. En el
    # resto de peticiones lo hace RequestIdMiddleware (tests/unit/test_request_id.py).
    api = serve()
    structlog.contextvars.clear_contextvars()

    # La aplicación se ejecuta en la tarea del test, así que su contexto de registro es visible.
    created = await api.create()

    assert structlog.contextvars.get_contextvars().get("session") == created[:8]
    structlog.contextvars.clear_contextvars()
