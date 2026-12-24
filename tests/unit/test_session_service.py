"""Servicio de turno con el LLM simulado: orden de las consultas, guardado atómico y memoria."""

from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.prompts.loader import render_memory_prompt
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import ExtractedAttachment, ProjectMetadata, TurnRequest
from app.services.cache import InMemoryCache, ResponseCache
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MemoryUpdate
from app.services.schemas import QueryError
from app.services.session_service import TurnOutcome, run_turn, stream_turn
from app.services.sessions import InMemorySessionStore, Session, build_session_store
from tests.conftest import (
    ClosableLiteStream,
    FakeLiteLLM,
    LiteStream,
    make_litellm_error,
    make_model_response,
    make_stream_chunks,
)

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
TRANSCRIPT = (
    "Reunión con Ana Pérez, del club: quieren una plataforma web para reservar pistas de "
    "pádel, con pago online y un panel de ocupación para el club."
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
ATLAS = ProjectMetadata(
    project_name="Atlas", assumed_team_size=3, mentioned_technologies=["React", "Django"]
)
ATLAS_FACTS: dict[str, Any] = {
    "project_name": "Atlas",
    "assumed_team_size": 3,
    "technologies_added": ["React", "Django"],
}
FOLLOW_UP_INTRO = "El usuario envía un mensaje nuevo sobre el mismo proyecto."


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


def estimation(text: str | None = ESTIMATION, **kwargs: Any) -> Any:
    return make_model_response(text, input_tokens=4_000, output_tokens=1_000, **kwargs)


def extraction(**facts: Any) -> Any:
    update = MemoryUpdate.empty().model_copy(update=facts)
    return make_model_response(update.model_dump_json(), input_tokens=1_500, output_tokens=120)


def turn(
    text: str = TRANSCRIPT,
    output_format: OutputFormat = OutputFormat.LINE_ITEMS,
    attachments: tuple[ExtractedAttachment, ...] = (),
) -> TurnRequest:
    return TurnRequest(
        transcript=text,
        project_type=ProjectType.WEB_SAAS,
        detail_level=DetailLevel.MEDIUM,
        output_format=output_format,
        attachments=attachments,
    )


PROPOSAL_TEXT = "Integración con el ERP Hermes & <SAP>"
PROPOSAL = ExtractedAttachment(
    filename="propuesta.pdf",
    type="pdf",
    pages=2,
    pages_without_text=0,
    text=PROPOSAL_TEXT,
    chars=len(PROPOSAL_TEXT) + 10,
)
PROPOSAL_BLOCK = (
    "<adjuntos>\n"
    '<adjunto indice="1">\n'
    "<fuente>propuesta.pdf (PDF, 2 páginas)</fuente>\n"
    "<contenido>\n"
    "Integración con el ERP Hermes &amp; &lt;SAP&gt;\n"
    "</contenido>\n"
    "</adjunto>\n"
    "</adjuntos>"
)


class Conversation:
    """Una sesión con su almacén y su pasarela simulada, para encadenar turnos en un test."""

    def __init__(
        self,
        settings: Settings,
        *responses: Any,
        backup: tuple[Any, ...] = (),
        cache: bool = False,
        store: InMemorySessionStore | None = None,
    ) -> None:
        self.settings = settings
        self.fake = FakeLiteLLM({PRIMARY: list(responses), BACKUP: list(backup)})
        self.gateway = gateway(settings, self.fake, cache=cache)
        self.store = store or build_session_store(settings)
        self.session = self.store.create()

    async def play(
        self, request: TurnRequest | None = None, *, session: Session | None = None
    ) -> TurnOutcome | QueryError:
        """Ejecuta un turno como lo hace el endpoint: con el candado de turno tomado."""
        session = session or self.session
        assert session.try_begin_turn() is True
        try:
            return await run_turn(
                session,
                request or turn(),
                store=self.store,
                gateway=self.gateway,
                settings=self.settings,
            )
        finally:
            session.end_turn()

    async def play_stream(
        self, request: TurnRequest | None = None
    ) -> tuple[list[str], TurnOutcome | QueryError]:
        """Ejecuta un turno en streaming: sus fragmentos y lo que devuelve su cierre."""
        assert self.session.try_begin_turn() is True
        try:
            stream = stream_turn(
                self.session,
                request or turn(),
                store=self.store,
                gateway=self.gateway,
                settings=self.settings,
            )
            fragments = list(stream.fragments)
            return fragments, await stream.finish()
        finally:
            self.session.end_turn()

    def sent(self, call: int) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = self.fake.calls[call]["messages"]
        return messages

    def system(self, call: int) -> str:
        first = self.sent(call)[0]
        assert first["role"] == "system"
        return first["content"]


def completed(outcome: TurnOutcome | QueryError) -> TurnOutcome:
    assert isinstance(outcome, TurnOutcome)
    return outcome


def named(events: list[Any], name: str) -> list[Any]:
    return [event for event in events if event["event"] == name]


# --- Orden y contenido de las consultas --------------------------------------------------------


@pytest.mark.anyio
async def test_first_turn_estimates_then_extracts(settings: Settings) -> None:
    chat = Conversation(settings, estimation(), extraction(**ATLAS_FACTS))

    outcome = completed(await chat.play())

    assert outcome.turn == 1
    assert outcome.estimation.result.content == ESTIMATION
    assert (outcome.estimation.prompt_version, outcome.estimation.finish_reason) == ("v4", "stop")
    assert outcome.project_metadata == ATLAS
    assert outcome.memory_updated is True
    # Dos consultas: primero la estimación, sin memoria y con un único mensaje de usuario.
    assert chat.fake.models_called() == [PRIMARY, PRIMARY]
    system, user = chat.sent(0)
    assert (system["role"], user["role"]) == ("system", "user")
    assert "<project_metadata>" not in system["content"]
    assert user["content"].startswith("Estima el proyecto descrito en esta transcripción")
    assert f"<transcripcion>\n{TRANSCRIPT}\n</transcripcion>" in user["content"]
    assert "response_format" not in chat.fake.calls[0]
    # Después, la extracción.
    assert chat.fake.calls[1]["response_format"]["json_schema"]["name"] == "memory_update"
    state = chat.session.state()
    assert (state.turn_count, state.history_turns) == (1, 1)
    assert state.project_metadata == ATLAS


@pytest.mark.anyio
async def test_second_turn_carries_the_history_and_the_memory(settings: Settings) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(),
    )
    await chat.play()

    outcome = completed(await chat.play(turn("Seremos tres personas")))

    assert outcome.turn == 2
    assert outcome.estimation.result.content == SECOND_ESTIMATION
    system, first_user, first_answer, new_user = chat.sent(2)
    # El primer mensaje viaja tal como se envió, seguido de su estimación.
    assert first_user == chat.sent(0)[1]
    assert first_answer == {"role": "assistant", "content": ESTIMATION}
    assert new_user["role"] == "user"
    assert new_user["content"].startswith(FOLLOW_UP_INTRO)
    assert "<transcripcion>\nSeremos tres personas\n</transcripcion>" in new_user["content"]
    # El system incluye la memoria que dejó el primer turno.
    assert "<project_metadata>" in system["content"]
    assert "- Nombre del proyecto: Atlas" in system["content"]
    assert "- Tecnologías: React, Django" in system["content"]
    assert chat.session.state().turn_count == 2
    assert len(chat.session.messages()) == 4


@pytest.mark.anyio
async def test_attachments_travel_in_the_user_message_and_stay_in_the_history(
    settings: Settings,
) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(**ATLAS_FACTS),
        extraction(),
        estimation(SECOND_ESTIMATION),
        extraction(),
    )

    await chat.play(turn(attachments=(PROPOSAL,)))

    # La consulta de estimación lleva el bloque al principio de su mensaje de usuario.
    system, user = chat.sent(0)
    assert user["content"].startswith(PROPOSAL_BLOCK + "\n\nEstima el proyecto descrito en los")
    assert f"<transcripcion>\n{TRANSCRIPT}\n</transcripcion>" in user["content"]
    assert "Hermes" not in system["content"]
    # El historial guarda el mensaje tal como se envió, con su bloque.
    stored_user, stored_answer = chat.session.messages()
    assert stored_user == {"role": "user", "content": user["content"]}
    assert stored_answer == {"role": "assistant", "content": ESTIMATION}

    await chat.play(turn("Seremos tres personas"))

    # El turno siguiente lo reenvía tal cual, y su propio mensaje no lleva adjuntos.
    # Entre medias van las dos extracciones de la memoria del turno con adjuntos.
    _, first_user, _, new_user = chat.sent(3)
    assert first_user == user
    assert "<adjuntos>" not in new_user["content"]
    assert new_user["content"].startswith(FOLLOW_UP_INTRO)


@pytest.mark.anyio
async def test_parameters_travel_with_each_turn(settings: Settings) -> None:
    chat = Conversation(settings, estimation(), extraction(), estimation(), extraction())
    await chat.play(turn(output_format=OutputFormat.LINE_ITEMS))

    await chat.play(turn("Mejor en formato narrativo", OutputFormat.NARRATIVE))

    assert "Una tabla de partidas" in chat.system(0)
    assert "Tres párrafos de texto, sin tablas" in chat.system(2)
    assert "Una tabla de partidas" not in chat.system(2)


@pytest.mark.anyio
async def test_extraction_receives_the_previous_memory_and_only_the_user_text(
    settings: Settings,
) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(),
    )
    await chat.play()
    await chat.play(turn("Seremos tres personas"))

    # Primer turno: memoria vacía y la transcripción. Segundo: la memoria que dejó el primero.
    assert tuple(m["content"] for m in chat.sent(1)) == render_memory_prompt(
        ProjectMetadata(), TRANSCRIPT
    )
    assert tuple(m["content"] for m in chat.sent(3)) == render_memory_prompt(
        ATLAS, "Seremos tres personas"
    )
    for call in (1, 3):
        text = "".join(message["content"] for message in chat.sent(call))
        # La extracción no ve la estimación ni el mensaje con su envoltorio de estimación.
        assert "Plataforma de reservas" not in text
        assert "Equipo recomendado" not in text
        assert FOLLOW_UP_INTRO not in text
        assert "Estima el proyecto descrito" not in text


@pytest.mark.anyio
async def test_window_limits_the_history_sent(settings: Settings) -> None:
    short_window = settings.model_copy(update={"session_max_turns": 2})
    responses = [
        item
        for number in range(1, 5)
        for item in (estimation(f"## Estimación: Atlas\n\nVersión {number}"), extraction())
    ]
    chat = Conversation(short_window, *responses)

    for number in range(1, 5):
        await chat.play(turn(f"Mensaje número {number} " + "x" * 50))

    fourth = chat.sent(6)
    assert [message["role"] for message in fourth] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert "Mensaje número 2" in fourth[1]["content"]
    assert fourth[2]["content"].endswith("Versión 2")
    assert "Mensaje número 3" in fourth[3]["content"]
    assert fourth[4]["content"].endswith("Versión 3")
    assert "Mensaje número 4" in fourth[5]["content"]
    assert not any("Mensaje número 1" in message["content"] for message in fourth)
    state = chat.session.state()
    assert (state.turn_count, state.history_turns, state.max_turns) == (4, 2, 2)


@pytest.mark.anyio
async def test_estimation_served_by_the_fallback(settings: Settings) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    chat = Conversation(
        single_try,
        make_litellm_error("529"),
        extraction(**ATLAS_FACTS),
        backup=(estimation(model="gemini-3.5-flash-lite"),),
    )

    outcome = completed(await chat.play())

    assert chat.fake.models_called() == [PRIMARY, BACKUP, PRIMARY]
    assert outcome.estimation.result.provider == "gemini"
    assert outcome.estimation.result.fallback_used is True
    assert outcome.project_metadata == ATLAS


# --- Turno atómico -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "backup_failure", "error_type"),
    [
        (make_litellm_error("529"), make_litellm_error("529"), "all_providers_failed"),
        (make_litellm_error("timeout"), make_litellm_error("timeout"), "all_providers_failed"),
        (make_model_response(None, finish_reason="content_filter"), None, "refusal"),
        (make_litellm_error("400"), None, "bad_request"),
    ],
    ids=["proveedores_caidos", "timeout", "negativa", "peticion_rechazada"],
)
@pytest.mark.anyio
async def test_failed_estimation_leaves_the_session_untouched(
    settings: Settings, failure: Any, backup_failure: Any, error_type: str
) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    chat = Conversation(
        single_try,
        estimation(),
        extraction(**ATLAS_FACTS),
        failure,
        backup=() if backup_failure is None else (backup_failure,),
    )
    await chat.play()
    before = (chat.session.state(), chat.session.messages())
    calls_before = len(chat.fake.calls)

    with capture_logs() as events:
        outcome = await chat.play(turn("Seremos cuatro personas"))

    assert isinstance(outcome, QueryError)
    assert outcome.error_type == error_type
    assert (chat.session.state(), chat.session.messages()) == before
    # Sin estimación no se consulta la extracción: solo los intentos de la estimación.
    new_calls = chat.fake.calls[calls_before:]
    assert all("response_format" not in call for call in new_calls)
    assert len(new_calls) == (1 if backup_failure is None else 2)
    (failed,) = named(events, "estimation_failed")
    assert failed["error_type"] == error_type
    assert named(events, "session_turn_completed") == []
    assert named(events, "session_memory_extracted") == []


@pytest.mark.anyio
async def test_timeout_is_reported_as_such_with_a_single_provider(settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    chat = Conversation(single, make_litellm_error("timeout"))

    outcome = await chat.play()

    assert isinstance(outcome, QueryError)
    assert outcome.error_type == "timeout"
    assert chat.session.state().turn_count == 0
    assert chat.session.messages() == []


@pytest.mark.anyio
async def test_retry_after_a_failure_stores_the_message_once(settings: Settings) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    chat = Conversation(
        single_try,
        estimation(),
        extraction(**ATLAS_FACTS),
        make_litellm_error("529"),
        estimation(SECOND_ESTIMATION),
        extraction(),
        backup=(make_litellm_error("529"),),
    )
    await chat.play()
    assert isinstance(await chat.play(turn("Seremos cuatro personas")), QueryError)

    outcome = completed(await chat.play(turn("Seremos cuatro personas")))

    assert outcome.turn == 2
    messages = chat.session.messages()
    assert [message["role"] for message in messages] == ["user", "assistant"] * 2
    assert sum("Seremos cuatro personas" in message["content"] for message in messages) == 1


@pytest.mark.anyio
async def test_truncated_estimation_is_saved(settings: Settings) -> None:
    partial = "## Estimación: Plataforma de reservas\n\n| Tarea | Rol |"
    chat = Conversation(settings, estimation(partial, finish_reason="length"), extraction())

    outcome = completed(await chat.play())

    assert outcome.estimation.finish_reason == "length"
    assert outcome.estimation.result.content == partial
    assert chat.session.state().turn_count == 1
    assert chat.session.messages()[1] == {"role": "assistant", "content": partial}
    # El cliente ha recibido la respuesta: el turno cuenta y su extracción se hace igual.
    assert len(chat.fake.calls) == 2


# Un delta completo y válido que cambiaría el nombre del proyecto.
ORION_UPDATE = MemoryUpdate.empty().model_copy(update={"project_name": "Orión"}).model_dump_json()
GEMINI_DOWN = make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")


@pytest.mark.parametrize(
    ("broken", "backup", "reason", "error_type"),
    [
        (make_model_response("esto no es JSON"), (), "invalid_output", None),
        # El JSON llega entero: lo único que lo descarta es el motivo de parada.
        (make_model_response(ORION_UPDATE, finish_reason="length"), (), "truncated", None),
        (
            make_model_response(None, finish_reason="content_filter"),
            (),
            "provider_error",
            "refusal",
        ),
        (make_litellm_error("400"), (), "provider_error", "bad_request"),
        (make_litellm_error("529"), (GEMINI_DOWN,), "provider_error", "all_providers_failed"),
    ],
    ids=["salida_invalida", "truncada", "negativa", "peticion_rechazada", "proveedores_caidos"],
)
@pytest.mark.anyio
async def test_failed_extraction_keeps_the_turn_and_the_previous_memory(
    settings: Settings, broken: Any, backup: tuple[Any, ...], reason: str, error_type: str | None
) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        broken,
        backup=backup,
    )
    await chat.play()

    with capture_logs() as events:
        outcome = completed(await chat.play(turn("El proyecto se llama Orión y usaremos Vue")))

    assert outcome.turn == 2
    assert outcome.estimation.result.content == SECOND_ESTIMATION
    assert outcome.project_metadata == ATLAS
    assert outcome.memory_updated is False
    state = chat.session.state()
    assert (state.turn_count, state.history_turns) == (2, 2)
    assert state.project_metadata == ATLAS
    (failure,) = named(events, "session_memory_extraction_failed")
    assert (failure["reason"], failure.get("error_type")) == (reason, error_type)
    assert failure["log_level"] == "warning"
    (completed_event,) = named(events, "session_turn_completed")
    assert (completed_event["memory_updated"], completed_event["changed_fields"]) == (False, [])


@pytest.mark.anyio
async def test_failed_extraction_in_the_first_turn_still_names_the_project(
    settings: Settings,
) -> None:
    chat = Conversation(settings, estimation(), make_model_response("esto no es JSON"))

    outcome = completed(await chat.play())

    # No entra ningún hecho del mensaje; el nombre del título no depende de la extracción.
    assert outcome.project_metadata == ProjectMetadata(project_name="Plataforma de reservas")
    assert outcome.memory_updated is True


# --- Prioridad del usuario sobre el modelo -----------------------------------------------------


@pytest.mark.anyio
async def test_name_is_taken_from_the_title_when_the_user_gives_none(
    settings: Settings,
) -> None:
    chat = Conversation(settings, estimation(), extraction())

    outcome = completed(await chat.play())

    assert outcome.project_metadata.project_name == "Plataforma de reservas"
    assert outcome.memory_updated is True


@pytest.mark.anyio
async def test_name_given_by_the_user_prevails_over_the_title(settings: Settings) -> None:
    chat = Conversation(settings, estimation(), extraction(project_name="Atlas"))

    outcome = completed(await chat.play())

    assert outcome.project_metadata.project_name == "Atlas"


@pytest.mark.anyio
async def test_title_does_not_replace_an_existing_name(settings: Settings) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(project_name="Atlas"),
        estimation("## Estimación: Portal de clientes\n\nTexto"),
        extraction(),
    )
    await chat.play()

    outcome = completed(await chat.play(turn("Añadimos un portal para los clientes")))

    assert outcome.project_metadata.project_name == "Atlas"
    assert outcome.memory_updated is False


@pytest.mark.anyio
async def test_user_can_rename_the_project(settings: Settings) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(project_name="Atlas"),
        estimation(),
        extraction(project_name="Orión"),
    )
    await chat.play()

    outcome = completed(await chat.play(turn("Ahora el proyecto se llama Orión")))

    assert outcome.project_metadata.project_name == "Orión"
    assert outcome.memory_updated is True


@pytest.mark.anyio
async def test_team_recommended_by_the_model_is_not_stored(settings: Settings) -> None:
    chat = Conversation(settings, estimation(), extraction())
    assert "**Equipo recomendado:** 4 personas" in ESTIMATION

    outcome = completed(await chat.play())

    assert outcome.project_metadata.assumed_team_size is None
    assert outcome.project_metadata.mentioned_technologies == []
    assert outcome.project_metadata.agreed_scope is None


# --- Memoria y registro ------------------------------------------------------------------------


@pytest.mark.anyio
async def test_unchanged_memory_reports_no_update(settings: Settings) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(**ATLAS_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(technologies_added=["react"], assumed_team_size=3),
    )
    await chat.play()

    with capture_logs() as events:
        outcome = completed(await chat.play(turn("¿Puedes detallarlo más?")))

    assert outcome.memory_updated is False
    assert outcome.project_metadata == ATLAS
    (event,) = named(events, "session_turn_completed")
    assert (event["memory_updated"], event["changed_fields"]) == (False, [])


@pytest.mark.anyio
async def test_rectification_updates_the_memory(settings: Settings) -> None:
    chat = Conversation(
        settings,
        estimation(),
        extraction(project_name="Atlas", technologies_added=["Rails", "React"]),
        estimation(SECOND_ESTIMATION),
        extraction(technologies_removed=["Rails"]),
    )
    await chat.play()

    with capture_logs() as events:
        outcome = completed(await chat.play(turn("Ya no usamos Rails")))

    assert outcome.project_metadata.mentioned_technologies == ["React"]
    assert outcome.project_metadata.rejected_options == ["Rails"]
    assert outcome.memory_updated is True
    (event,) = named(events, "session_turn_completed")
    assert event["changed_fields"] == ["mentioned_technologies", "rejected_options"]


@pytest.mark.anyio
async def test_completed_turn_is_logged_without_content(settings: Settings) -> None:
    chat = Conversation(settings, estimation(), extraction(**ATLAS_FACTS))

    with capture_logs() as events:
        await chat.play()

    (estimated,) = named(events, "estimation_completed")
    assert (estimated["prompt_version"], estimated["streaming"]) == ("v4", False)
    assert (estimated["input_tokens"], estimated["output_tokens"]) == (4_000, 1_000)
    assert len(named(events, "session_memory_extracted")) == 1
    (event,) = named(events, "session_turn_completed")
    assert event["log_level"] == "info"
    assert (event["turn"], event["history_turns"]) == (1, 1)
    assert event["history_chars"] == len(chat.sent(0)[1]["content"]) + len(ESTIMATION)
    assert event["memory_updated"] is True
    # Solo los nombres de los campos, nunca sus valores.
    assert event["changed_fields"] == [
        "project_name",
        "assumed_team_size",
        "mentioned_technologies",
    ]
    assert [event["event"] for event in events].index("estimation_completed") < [
        event["event"] for event in events
    ].index("session_turn_completed")
    logged = repr(events)
    for private in ("Ana Pérez", "pádel", "Atlas", "Django", "Plataforma de reservas", "5.000"):
        assert private not in logged


# --- Guardado ----------------------------------------------------------------------------------


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def store_with(clock: FakeClock, *, max_sessions: int = 100) -> InMemorySessionStore:
    return InMemorySessionStore(
        max_sessions=max_sessions,
        ttl_s=3_600,
        max_turns=6,
        max_history_chars=100_000,
        clock=clock,
    )


@pytest.mark.anyio
async def test_completed_turn_counts_as_activity(settings: Settings) -> None:
    clock = FakeClock()
    chat = Conversation(settings, estimation(), extraction(), store=store_with(clock))

    clock.now += 3_000
    await chat.play()
    clock.now += 3_000

    assert chat.store.get(chat.session.session_id) is chat.session


@pytest.mark.anyio
async def test_failed_turn_does_not_count_as_activity(settings: Settings) -> None:
    clock = FakeClock()
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    chat = Conversation(single, make_litellm_error("timeout"), store=store_with(clock))

    clock.now += 3_000
    await chat.play()
    clock.now += 3_000

    assert chat.store.get(chat.session.session_id) is None


@pytest.mark.anyio
async def test_session_discarded_during_its_turn_is_saved_again(settings: Settings) -> None:
    clock = FakeClock()
    chat = Conversation(
        settings, estimation(), extraction(**ATLAS_FACTS), store=store_with(clock, max_sessions=1)
    )
    newer = chat.store.create()
    assert chat.store.get(chat.session.session_id) is None

    outcome = completed(await chat.play())

    assert outcome.turn == 1
    assert chat.store.get(chat.session.session_id) is chat.session
    assert chat.store.get(newer.session_id) is None


@pytest.mark.anyio
async def test_same_first_message_in_another_session_is_served_by_the_cache(
    settings: Settings,
) -> None:
    chat = Conversation(settings, estimation(), extraction(**ATLAS_FACTS), cache=True)
    first = completed(await chat.play())
    other = chat.store.create()

    with capture_logs() as events:
        second = completed(await chat.play(session=other))

    # Ni la estimación ni la extracción vuelven a llamar al LLM, y la memoria es la misma.
    assert len(chat.fake.calls) == 2
    assert second.estimation.result.content == first.estimation.result.content
    assert second.estimation.result.cache_hit is True
    assert second.estimation.result.cost_usd == 0
    assert second.project_metadata == first.project_metadata == ATLAS
    assert second.turn == 1
    assert named(events, "session_memory_extracted")[0]["cache_hit"] is True


def test_outcome_hides_the_memory_in_its_repr() -> None:
    assert "project_metadata" not in {
        field.name for field in TurnOutcome.__dataclass_fields__.values() if field.repr
    }


# --- Turno en streaming ------------------------------------------------------------------------

FRAGMENTS = [ESTIMATION[:40], ESTIMATION[40:120], ESTIMATION[120:]]


def streamed(*fragments: str, **kwargs: Any) -> Any:
    kwargs.setdefault("input_tokens", 4_000)
    kwargs.setdefault("output_tokens", 1_000)
    return make_stream_chunks(list(fragments or FRAGMENTS), **kwargs)


@pytest.mark.anyio
async def test_streamed_turn_yields_the_fragments_and_ends_like_a_plain_turn(
    settings: Settings,
) -> None:
    plain = Conversation(settings, estimation(), extraction(**ATLAS_FACTS))
    chat = Conversation(settings, streamed(), extraction(**ATLAS_FACTS))
    expected = completed(await plain.play())

    with capture_logs() as events:
        fragments, result = await chat.play_stream()

    outcome = completed(result)
    assert fragments == FRAGMENTS
    assert outcome.estimation.result.content == ESTIMATION
    assert (outcome.estimation.prompt_version, outcome.estimation.finish_reason) == ("v4", "stop")
    assert (outcome.turn, outcome.project_metadata, outcome.memory_updated) == (
        expected.turn,
        expected.project_metadata,
        expected.memory_updated,
    )
    # Mismas consultas: la estimación, ahora en streaming, y después la extracción.
    assert chat.fake.calls[0]["stream"] is True
    assert [chat.sent(0), chat.sent(1)] == [plain.sent(0), plain.sent(1)]
    assert len(chat.fake.calls) == 2
    # Y la misma sesión al terminar.
    assert chat.session.messages() == plain.session.messages()
    assert chat.session.state().project_metadata == ATLAS
    (estimated,) = named(events, "estimation_completed")
    assert estimated["streaming"] is True
    (saved,) = named(events, "session_turn_completed")
    assert (saved["turn"], saved["memory_updated"]) == (1, True)


@pytest.mark.anyio
async def test_streamed_second_turn_carries_the_history(settings: Settings) -> None:
    chat = Conversation(
        settings,
        streamed(),
        extraction(**ATLAS_FACTS),
        streamed(SECOND_ESTIMATION),
        extraction(),
    )
    await chat.play_stream()

    fragments, result = await chat.play_stream(turn("Seremos tres personas"))

    assert (fragments, completed(result).turn) == ([SECOND_ESTIMATION], 2)
    system, first_user, first_answer, new_user = chat.sent(2)
    assert "- Nombre del proyecto: Atlas" in system["content"]
    assert first_user == chat.sent(0)[1]
    assert first_answer == {"role": "assistant", "content": ESTIMATION}
    assert "Seremos tres personas" in new_user["content"]


@pytest.mark.anyio
async def test_streamed_turn_with_attachments_extracts_twice_in_order(
    settings: Settings,
) -> None:
    chat = Conversation(
        settings, streamed(), extraction(), extraction(technologies_added=["Laravel"])
    )

    with capture_logs() as events:
        _, result = await chat.play_stream(turn(attachments=(PROPOSAL,)))

    assert completed(result).project_metadata.mentioned_technologies == ["Laravel"]
    assert PROPOSAL_BLOCK in chat.sent(0)[1]["content"]
    assert [event["source"] for event in named(events, "session_memory_extracted")] == [
        "message",
        "attachments",
    ]
    assert len(chat.fake.calls) == 3


@pytest.mark.parametrize(
    ("broken", "delivered", "error_type"),
    [
        (make_litellm_error("400"), [], "bad_request"),
        (
            LiteStream(
                make_stream_chunks(FRAGMENTS[:2], input_tokens=None)[:2],
                error=make_litellm_error("connection"),
            ),
            FRAGMENTS[:2],
            "connection",
        ),
    ],
    ids=["antes_del_primer_fragmento", "a_mitad_del_stream"],
)
@pytest.mark.anyio
async def test_streamed_turn_that_fails_leaves_the_session_untouched(
    settings: Settings, broken: Any, delivered: list[str], error_type: str
) -> None:
    single_try = settings.model_copy(update={"max_retries": 0})
    chat = Conversation(single_try, estimation(), extraction(**ATLAS_FACTS), broken)
    await chat.play()
    before = (chat.session.state(), chat.session.messages())
    calls_before = len(chat.fake.calls)

    with capture_logs() as events:
        fragments, outcome = await chat.play_stream(turn("Seremos cuatro personas"))

    assert fragments == delivered
    assert isinstance(outcome, QueryError)
    assert outcome.error_type == error_type
    assert (chat.session.state(), chat.session.messages()) == before
    # Sin estimación no se consulta la extracción.
    assert all("response_format" not in call for call in chat.fake.calls[calls_before:])
    (failed,) = named(events, "estimation_failed")
    assert (failed["error_type"], failed["streaming"]) == (error_type, True)
    assert named(events, "session_turn_completed") == []


@pytest.mark.anyio
async def test_abandoned_streamed_turn_is_cancelled_and_saves_nothing(
    settings: Settings,
) -> None:
    provider = ClosableLiteStream(streamed())
    chat = Conversation(settings, provider, streamed(), extraction(), cache=True)
    stream = stream_turn(
        chat.session, turn(), store=chat.store, gateway=chat.gateway, settings=settings
    )

    with capture_logs() as events:
        fragments = iter(stream.fragments)
        assert next(fragments) == FRAGMENTS[0]
        fragments.close()  # type: ignore[attr-defined]
        outcome = await stream.finish()

    # El cierre de un stream que no ha terminado no guarda nada ni consulta la extracción.
    assert isinstance(outcome, QueryError)
    assert provider.closed
    assert [e["event"] for e in events if e["event"].startswith("estimation_")] == [
        "estimation_cancelled"
    ]
    assert named(events, "session_turn_completed") == []
    assert (chat.session.state().turn_count, chat.session.messages()) == (0, [])
    assert len(chat.fake.calls) == 1
    # Tampoco quedó en la caché: el mismo turno vuelve a llamar al proveedor.
    again, result = await chat.play_stream()
    assert (again, completed(result).turn) == (FRAGMENTS, 1)
    assert chat.fake.calls[1]["stream"] is True


@pytest.mark.anyio
async def test_truncated_streamed_estimation_is_saved(settings: Settings) -> None:
    chat = Conversation(settings, streamed(finish_reason="length"), extraction())

    _, result = await chat.play_stream()

    outcome = completed(result)
    assert outcome.estimation.finish_reason == "length"
    assert chat.session.state().turn_count == 1
    assert chat.session.messages()[-1] == {"role": "assistant", "content": ESTIMATION}
