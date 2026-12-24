"""POST /api/v1/sessions/{session_id}/estimate/stream con el LLM simulado: eventos, memoria,
errores, un turno a la vez y cortes del cliente.

El cliente de pruebas está en `tests/session_api.py`. Los tests que necesitan ver el stream
mientras está abierto, o cortarlo, usan `LiveTurn`, que llama a la aplicación por ASGI.
"""

from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

import anyio
import httpx
import pytest
import structlog
from structlog.testing import capture_logs

from app.config import MAX_TURN_BODY_BYTES, Settings
from app.prompts.loader import get_prompt_loader
from app.routers.sessions import TurnReservation, stream_session_estimation
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import SessionEstimationResponse, TurnRequest
from app.services.sessions import Session
from tests import documents
from tests.conftest import (
    ClosableLiteStream,
    GatedLiteStream,
    HeldCall,
    LiteStream,
    make_litellm_error,
    make_model_response,
    make_stream_chunks,
)
from tests.session_api import (
    ATLAS_FACTS,
    ATLAS_MEMORY,
    ESTIMATION,
    FRAGMENTS,
    OTHER_TRANSCRIPT,
    PARAMS,
    PRIMARY,
    SECOND_ESTIMATION,
    TRANSCRIPT,
    UNKNOWN_SESSION,
    FakeClock,
    LiveTurn,
    Serve,
    estimation,
    extraction,
    multipart_body,
    named,
    store_with,
    stream_url,
    streamed,
    turn_url,
)
from tests.sse import parse_events

pytestmark = pytest.mark.anyio

GEMINI_DOWN = make_litellm_error("529", model="gemini-3.5-flash-lite", provider="gemini")
JSON_MEDIA_TYPE = "application/json"


def events_of(response: httpx.Response) -> list[tuple[str, Any]]:
    """Eventos de un turno en streaming que se ha abierto."""
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_events(response.text)


def names(events: list[tuple[str, Any]]) -> list[str]:
    return [name for name, _ in events]


def deltas(events: list[tuple[str, Any]]) -> list[str]:
    return [data for name, data in events if name == "delta"]


def is_not_a_stream(response: httpx.Response) -> bool:
    """El error ha salido antes de abrir el stream: es una respuesta JSON, sin eventos."""
    return response.headers["content-type"] == JSON_MEDIA_TYPE and "event:" not in response.text


# --- Turno de estimación en streaming ----------------------------------------------------------


async def test_streamed_turn_emits_the_fragments_and_a_final_done(serve: Serve) -> None:
    api = serve(streamed(), extraction(**ATLAS_FACTS))
    session_id = await api.create()

    response = await api.stream_turn(session_id)

    events = events_of(response)
    assert names(events) == ["delta", "delta", "delta", "done"]
    assert deltas(events) == FRAGMENTS
    done = events[-1][1]
    # El mismo cuerpo que la respuesta 200 del turno sin streaming.
    assert set(done) == set(SessionEstimationResponse.model_fields)
    SessionEstimationResponse.model_validate(done)
    assert done["estimation"] == "".join(FRAGMENTS) == ESTIMATION
    assert (done["session_id"], done["turn"]) == (session_id, 1)
    assert done["prompt_version"] == "v4"
    assert (done["model"], done["provider"]) == ("claude-haiku-5-5", "anthropic")
    assert (done["fallback_used"], done["cache_hit"]) == (False, False)
    assert done["usage"] == {"input_tokens": 4_000, "output_tokens": 1_000, "total_tokens": 5_000}
    assert done["finish_reason"] == "stop"
    assert done["latency_ms"] >= 0
    assert done["cost_usd"] == pytest.approx(0.0009)
    assert done["project_metadata"] == ATLAS_MEMORY
    assert done["memory_updated"] is True
    assert done["attachments"] == []


async def test_streamed_turn_uses_the_same_prompt_as_the_plain_turn(serve: Serve) -> None:
    api = serve(estimation(), extraction(**ATLAS_FACTS))
    plain_session, streamed_session = await api.create(), await api.create()
    plain = (await api.turn(plain_session)).json()

    response = await api.stream_turn(streamed_session)

    # Misma clave de caché, luego mismo system prompt, mismos mensajes y mismos parámetros.
    events = events_of(response)
    assert names(events)[-1] == "done"
    assert "".join(deltas(events)) == plain["estimation"]
    done = events[-1][1]
    assert (done["cache_hit"], done["cost_usd"]) == (True, 0)
    assert (done["session_id"], done["turn"]) == (streamed_session, 1)
    assert done["project_metadata"] == plain["project_metadata"]
    # Ni la estimación ni la extracción del turno en streaming llaman al LLM.
    assert len(api.fake.calls) == 2


async def test_second_streamed_turn_sends_the_history_in_order(serve: Serve) -> None:
    api = serve(streamed(), extraction(), streamed(SECOND_ESTIMATION), extraction())
    session_id = await api.create()
    await api.stream_turn(session_id)

    response = await api.stream_turn(session_id, "Seremos tres personas")

    done = events_of(response)[-1][1]
    assert (done["turn"], done["estimation"]) == (2, SECOND_ESTIMATION)
    system, first_user, first_answer, new_user = api.sent(2)
    assert system["role"] == "system"
    # El primer mensaje viaja tal como se envió, seguido de su estimación y del mensaje nuevo.
    assert first_user == api.sent(0)[1]
    assert first_answer == {"role": "assistant", "content": ESTIMATION}
    assert new_user["role"] == "user"
    assert "<transcripcion>\nSeremos tres personas\n</transcripcion>" in new_user["content"]


async def test_streamed_turn_with_an_attachment(serve: Serve) -> None:
    # Con adjuntos, el turno hace dos extracciones: la del mensaje y la de los adjuntos.
    api = serve(streamed(), extraction(), extraction())
    session_id = await api.create()
    pdf = documents.text_pdf("Integración con el ERP Hermes")

    response = await api.stream_turn(session_id, attachments=[("propuesta.pdf", pdf)])

    done = events_of(response)[-1][1]
    message = api.estimation_queries()[0][-1]
    assert message["role"] == "user"
    block = message["content"][
        message["content"].index("<adjuntos>") : message["content"].index("</adjuntos>")
    ]
    assert "Integración con el ERP Hermes" in block
    (summary,) = done["attachments"]
    assert (summary["filename"], summary["type"], summary["pages"]) == ("propuesta.pdf", "pdf", 1)
    assert summary["chars"] > 0
    # El resumen no lleva el texto del documento, y los eventos tampoco.
    assert "Hermes" not in response.text
    assert len(api.fake.calls) == 3


async def test_truncated_streamed_estimation_ends_with_done_and_is_saved(serve: Serve) -> None:
    partial = "## Estimación: Plataforma de reservas\n\n| Tarea | Rol |"
    api = serve(streamed(partial, finish_reason="length"), extraction())
    session_id = await api.create()

    response = await api.stream_turn(session_id)

    events = events_of(response)
    assert names(events) == ["delta", "done"]
    done = events[-1][1]
    assert (done["estimation"], done["finish_reason"], done["turn"]) == (partial, "length", 1)
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["history_turns"]) == (1, 1)


async def test_streamed_turn_is_logged_without_content(serve: Serve) -> None:
    api = serve(streamed(), extraction(), middleware=True)
    session_id = await api.create()

    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as events:
        response = await api.stream_turn(session_id, headers={"x-request-id": "turno-1"})

    assert names(events_of(response))[-1] == "done"
    (completed,) = named(events, "estimation_completed")
    (saved,) = named(events, "session_turn_completed")
    assert completed["streaming"] is True
    for event in (completed, saved):
        assert (event["request_id"], event["session"]) == ("turno-1", session_id[:8])
    assert named(events, "estimation_cancelled") == []
    logged = repr(events)
    assert "Ana Pérez" in TRANSCRIPT
    assert "Ana Pérez" not in logged
    assert all(fragment not in logged for fragment in FRAGMENTS)
    # El identificador completo es la credencial de la sesión: no se registra.
    assert session_id not in logged


# --- Memoria actualizada antes del evento final ------------------------------------------------


async def test_done_carries_the_memory_already_saved(serve: Serve) -> None:
    api = serve(streamed(), extraction(project_name="Atlas"))
    session_id = await api.create()

    response = await api.stream_turn(session_id)

    done = events_of(response)[-1][1]
    assert done["project_metadata"]["project_name"] == "Atlas"
    assert done["memory_updated"] is True
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["project_metadata"]) == (1, done["project_metadata"])


async def test_failed_extraction_still_ends_with_done(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        streamed(SECOND_ESTIMATION),
        make_model_response("esto no es JSON"),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.stream_turn(session_id, "El proyecto se llama Orión y usaremos Vue")

    events = events_of(response)
    assert names(events) == ["delta", "done"]
    done = events[-1][1]
    assert (done["estimation"], done["turn"]) == (SECOND_ESTIMATION, 2)
    assert done["project_metadata"] == ATLAS_MEMORY
    assert done["memory_updated"] is False
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["project_metadata"]) == (2, ATLAS_MEMORY)


async def test_session_is_free_as_soon_as_done_is_emitted(serve: Serve) -> None:
    api = serve(streamed(), extraction(), estimation(SECOND_ESTIMATION), extraction())
    session_id = await api.create()
    live = LiveTurn(api, session_id, hold_done=True)

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(live.run)
            await live.done.wait()
            # El cliente acaba de recibir `done` y la respuesta del primer turno sigue abierta.
            following = await api.turn(session_id, "Seremos tres personas")
            live.resume()

    assert (following.status_code, following.json()["turn"]) == (200, 2)
    assert live.events[-1][1]["turn"] == 1


async def test_session_is_released_before_done_is_yielded(serve: Serve, settings: Settings) -> None:
    # FastAPI lee el generador del endpoint en una tarea aparte de la que envía la respuesta,
    # así que por HTTP no se distingue si la sesión se libera antes o después de entregar
    # `done`. Aquí el generador se itera a mano y se mira la sesión en ese instante.
    api = serve(streamed(), extraction())
    session = api.store.get(await api.create())
    assert session is not None
    turn = TurnRequest(
        transcript=TRANSCRIPT,
        project_type=ProjectType(PARAMS["project_type"]),
        detail_level=DetailLevel(PARAMS["detail_level"]),
        output_format=OutputFormat(PARAMS["output_format"]),
    )
    assert session.try_begin_turn()
    free_at_done: list[bool] = []

    with ExitStack() as closer:
        events = stream_session_estimation(
            session=session,
            reservation=TurnReservation(session, turn),
            store=api.store,
            gateway=api.gateway,
            settings=settings,
            loader=get_prompt_loader(),
            closer=closer,
        )
        async for event in events:
            if event.event == "done":
                free = session.try_begin_turn()
                free_at_done.append(free)
                if free:
                    session.end_turn()

    assert free_at_done == [True]
    assert session.state().turn_count == 1


# --- Errores de un turno en streaming ----------------------------------------------------------

INVALID_TURNS: dict[str, Callable[[], dict[str, Any]]] = {
    "sin_parametro": lambda: {"omit": "project_type"},
    "primer_mensaje_corto": lambda: {"transcript": "a" * 10},
    "pdf_cifrado": lambda: {"attachments": [("cifrado.pdf", documents.pdf_with_open_password())]},
}


@pytest.mark.parametrize("case", list(INVALID_TURNS))
async def test_invalid_turn_is_422_before_the_stream_like_the_plain_turn(
    serve: Serve, case: str
) -> None:
    api = serve()
    session_id = await api.create()
    plain = await api.turn(session_id, **INVALID_TURNS[case]())

    response = await api.stream_turn(session_id, **INVALID_TURNS[case]())

    assert (plain.status_code, response.status_code) == (422, 422)
    assert response.json() == plain.json()
    assert is_not_a_stream(response)
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_streamed_turn_on_an_unknown_or_expired_session_is_404(
    serve: Serve, settings: Settings
) -> None:
    clock = FakeClock()
    api = serve(streamed(), extraction(), store=store_with(settings, clock))
    expired = await api.create()
    clock.advance(settings.session_ttl_s + 1)

    responses = [await api.stream_turn(UNKNOWN_SESSION), await api.stream_turn(expired)]

    for response in responses:
        assert response.status_code == 404
        assert response.json()["detail"]["error_type"] == "session_not_found"
        assert is_not_a_stream(response)
    assert responses[0].json() == responses[1].json()
    assert api.fake.calls == []


async def test_json_body_is_400_before_the_stream(serve: Serve) -> None:
    api = serve(streamed(), extraction())
    session_id = await api.create()

    response = await api.client.post(
        stream_url(session_id),
        content='{"transcript": "Ana Pérez quiere una web"}'.encode(),
        headers={"content-type": JSON_MEDIA_TYPE},
    )

    assert response.status_code == 400
    assert "multipart/form-data" in response.json()["detail"]
    assert "Ana Pérez" not in response.text
    assert is_not_a_stream(response)
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_declared_body_over_the_maximum_is_413_before_the_stream(serve: Serve) -> None:
    api = serve(streamed(), extraction())
    session_id = await api.create()
    body, content_type = multipart_body([("transcript", None, TRANSCRIPT.encode())])

    response = await api.client.post(
        stream_url(session_id),
        content=body,
        headers={"content-type": content_type, "content-length": str(MAX_TURN_BODY_BYTES + 1)},
    )

    assert response.status_code == 413
    assert "event:" not in response.text
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_failure_before_the_first_fragment_is_a_single_error_event(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_litellm_error("529"),
        backup=[GEMINI_DOWN],
    )
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()
    history_before = api.store.get(session_id).messages()  # type: ignore[union-attr]

    response = await api.stream_turn(session_id, "Seremos cuatro personas")

    events = events_of(response)
    assert names(events) == ["error"]
    error = events[0][1]
    assert set(error) == {"error_type", "message"}
    assert error["error_type"] == "all_providers_failed"
    assert "error 529" not in response.text
    # Mismo contador, misma memoria y mismo historial.
    assert (await api.state(session_id)).json() == before
    assert before["turn_count"] == 1
    assert api.store.get(session_id).messages() == history_before  # type: ignore[union-attr]


async def test_failure_in_the_middle_of_the_stream_ends_with_error(serve: Serve) -> None:
    broken = LiteStream(
        make_stream_chunks(FRAGMENTS[:2], input_tokens=None)[:2],
        error=make_litellm_error("connection"),
    )
    api = serve(estimation(), extraction(**ATLAS_FACTS), broken)
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()
    history_before = api.store.get(session_id).messages()  # type: ignore[union-attr]

    response = await api.stream_turn(session_id, "Seremos cuatro personas")

    events = events_of(response)
    assert names(events) == ["delta", "delta", "error"]
    assert deltas(events) == FRAGMENTS[:2]
    assert events[-1][1]["error_type"] == "connection"
    assert "error connection" not in response.text
    assert (await api.state(session_id)).json() == before
    assert before["turn_count"] == 1
    assert api.store.get(session_id).messages() == history_before  # type: ignore[union-attr]
    # Sin estimación no hay extracción.
    assert len(api.fake.calls) == 3


async def test_refusal_ends_with_error_and_leaves_the_session_untouched(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_stream_chunks([], finish_reason="content_filter"),
    )
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()

    response = await api.stream_turn(session_id, "Seremos cuatro personas")

    events = events_of(response)
    assert names(events) == ["error"]
    assert events[0][1]["error_type"] == "refusal"
    assert (await api.state(session_id)).json() == before


async def test_retry_after_a_streamed_failure_stores_the_message_once(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**ATLAS_FACTS),
        make_litellm_error("529"),
        streamed(SECOND_ESTIMATION),
        extraction(),
        backup=[GEMINI_DOWN],
    )
    session_id = await api.create()
    await api.turn(session_id)
    failed = await api.stream_turn(session_id, "Seremos cuatro personas")

    retried = await api.stream_turn(session_id, "Seremos cuatro personas")

    assert names(events_of(failed)) == ["error"]
    events = events_of(retried)
    assert names(events) == ["delta", "done"]
    assert events[-1][1]["turn"] == 2
    history = api.store.get(session_id).messages()  # type: ignore[union-attr]
    assert [message["role"] for message in history] == ["user", "assistant"] * 2
    assert sum("Seremos cuatro personas" in message["content"] for message in history) == 1


# --- Un turno a la vez por sesión --------------------------------------------------------------


async def test_simultaneous_turn_during_a_stream_is_409_on_both_endpoints(serve: Serve) -> None:
    gated = GatedLiteStream(streamed())
    api = serve(gated, extraction(**ATLAS_FACTS))
    session_id = await api.create()
    live = LiveTurn(api, session_id)

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(live.run)
            await live.first_delta.wait()
            try:
                # El stream ya ha emitido su primer fragmento y espera al proveedor.
                busy = [
                    await api.turn(session_id, OTHER_TRANSCRIPT),
                    await api.stream_turn(session_id, OTHER_TRANSCRIPT),
                ]
                state_meanwhile = await api.state(session_id)
                calls_meanwhile = len(api.fake.calls)
            finally:
                gated.release()

    for response in busy:
        assert response.status_code == 409
        assert response.json()["detail"]["error_type"] == "session_busy"
        assert is_not_a_stream(response)
    # Los turnos rechazados no consultan al LLM ni modifican la sesión, ni bloquean las lecturas.
    assert calls_meanwhile == 1
    assert (state_meanwhile.status_code, state_meanwhile.json()["turn_count"]) == (200, 0)
    assert names(live.events) == ["delta", "delta", "delta", "done"]
    # El LLM solo ha recibido las dos consultas del primer turno.
    assert len(api.fake.calls) == 2
    assert (await api.state(session_id)).json()["turn_count"] == 1


# --- Corte del cliente en un turno en streaming ------------------------------------------------

# Las dos formas en que ASGI avisa de un corte: `http.disconnect` (uvicorn declara 2.3) o un
# error en el siguiente envío (desde 2.4).
SPEC_VERSIONS = ["2.3", "2.4"]
MERGE_CONTEXT = [structlog.contextvars.merge_contextvars]


def slow_provider() -> ClosableLiteStream:
    """Proveedor que tarda en entregar cada fragmento: da tiempo a cortar a mitad."""
    chunks = make_stream_chunks([f"parte {n} " for n in range(30)])
    return ClosableLiteStream(chunks, delay_s=0.05)


async def cut_after_the_first_delta(live: LiveTurn) -> None:
    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(live.run)
            await live.first_delta.wait()
            live.cut()


@pytest.mark.parametrize("spec_version", SPEC_VERSIONS)
async def test_cut_during_the_fragments_saves_nothing(serve: Serve, spec_version: str) -> None:
    provider = slow_provider()
    api = serve(estimation(), extraction(**ATLAS_FACTS), provider, middleware=True)
    session_id = await api.create()
    await api.turn(session_id)
    before = (await api.state(session_id)).json()
    live = LiveTurn(
        api, session_id, "Seremos cuatro personas", request_id="corte-1", spec_version=spec_version
    )

    with capture_logs(processors=MERGE_CONTEXT) as events:
        await cut_after_the_first_delta(live)

    # El servicio deja de consumir la respuesta del proveedor.
    assert provider.closed
    assert provider.consumed < 30
    assert "done" not in names(live.events)
    (cancelled,) = named(events, "estimation_cancelled")
    assert (cancelled["request_id"], cancelled["session"]) == ("corte-1", session_id[:8])
    logged = [event["event"] for event in events]
    assert "session_turn_completed" not in logged
    assert "estimation_completed" not in logged
    assert "llm_cache_store" not in logged
    # Las dos consultas del primer turno y la estimación cortada: ninguna extracción.
    assert len(api.fake.calls) == 3
    assert (await api.state(session_id)).json() == before
    assert (before["turn_count"], before["project_metadata"]) == (1, ATLAS_MEMORY)


async def test_cut_on_uvicorn_ends_the_request_without_an_error(serve: Serve) -> None:
    api = serve(slow_provider())
    session_id = await api.create()
    live = LiveTurn(api, session_id, spec_version="2.3")

    await cut_after_the_first_delta(live)

    assert live.status == 200
    assert live.raised is None


@pytest.mark.parametrize("spec_version", SPEC_VERSIONS)
async def test_session_is_free_after_a_cut(serve: Serve, spec_version: str) -> None:
    api = serve(estimation(), extraction(**ATLAS_FACTS), slow_provider())
    session_id = await api.create()
    await api.turn(session_id)
    await cut_after_the_first_delta(
        LiveTurn(api, session_id, "Seremos cuatro personas", spec_version=spec_version)
    )
    api.fake.script[PRIMARY] += [estimation(SECOND_ESTIMATION), extraction()]

    response = await api.turn(session_id, "Seremos cuatro personas")

    assert (response.status_code, response.json()["turn"]) == (200, 2)
    # El mensaje del turno cortado no quedó en el historial: está una sola vez.
    history = api.store.get(session_id).messages()  # type: ignore[union-attr]
    assert sum("Seremos cuatro personas" in message["content"] for message in history) == 1


async def test_session_stays_busy_until_the_pending_provider_read_returns(serve: Serve) -> None:
    # Cada fragmento se lee en un hilo, que no se puede interrumpir: el corte se atiende cuando
    # el proveedor entrega el siguiente o vence su plazo. Hasta entonces la sesión sigue ocupada.
    gated = GatedLiteStream(streamed())
    api = serve(gated, estimation(SECOND_ESTIMATION), extraction())
    session_id = await api.create()
    live = LiveTurn(api, session_id)

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(live.run)
            await live.first_delta.wait()
            live.cut()
            try:
                await anyio.sleep(0.1)
                meanwhile = await api.turn(session_id)
            finally:
                gated.release()
    afterwards = await api.turn(session_id)

    assert meanwhile.status_code == 409
    assert meanwhile.json()["detail"]["error_type"] == "session_busy"
    assert (afterwards.status_code, afterwards.json()["turn"]) == (200, 1)


@pytest.mark.parametrize("spec_version", SPEC_VERSIONS)
async def test_cut_with_the_estimation_complete_still_saves_the_turn(
    serve: Serve, spec_version: str
) -> None:
    held = HeldCall(extraction(**ATLAS_FACTS))
    api = serve(streamed(), held, estimation(SECOND_ESTIMATION), extraction(), middleware=True)
    session_id = await api.create()
    live = LiveTurn(api, session_id, request_id="corte-2", spec_version=spec_version)

    with capture_logs(processors=MERGE_CONTEXT) as events:
        with anyio.fail_after(10):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(live.run)
                # La estimación ha terminado y la extracción de la memoria está en curso.
                await held.started.wait()
                live.cut()
                # El corte llega a la aplicación antes de que la extracción responda: sin el
                # escudo de la fase final, la cancelaría y el turno se perdería.
                await anyio.sleep(0.1)
                held.release()

    assert deltas(live.events) == FRAGMENTS
    (saved,) = named(events, "session_turn_completed")
    assert (saved["request_id"], saved["session"]) == ("corte-2", session_id[:8])
    assert named(events, "estimation_cancelled") == []
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["project_metadata"]) == (1, ATLAS_MEMORY)
    # Y la sesión queda libre.
    following = await api.turn(session_id, "Seremos tres personas")
    assert (following.status_code, following.json()["turn"]) == (200, 2)


class ReservationProbe(ClosableLiteStream):
    """Proveedor lento que anota, cuando lo cierran, si la sesión seguía reservada."""

    session: Session
    reserved_at_close: bool | None = None

    def close(self) -> None:
        free = self.session.try_begin_turn()
        if free:
            self.session.end_turn()
        self.reserved_at_close = not free
        super().close()


@pytest.mark.parametrize("spec_version", SPEC_VERSIONS)
async def test_provider_call_is_closed_before_the_session_is_free(
    serve: Serve, spec_version: str
) -> None:
    # Si la sesión se liberase antes, un turno nuevo podría empezar con la llamada anterior
    # todavía abierta.
    probe = ReservationProbe(make_stream_chunks([f"parte {n} " for n in range(30)]), delay_s=0.05)
    api = serve(probe)
    session_id = await api.create()
    session = api.store.get(session_id)
    assert session is not None
    probe.session = session

    await cut_after_the_first_delta(LiveTurn(api, session_id, spec_version=spec_version))

    assert probe.closed
    assert probe.reserved_at_close is True
    # Después del cierre, la sesión sí está libre.
    assert session.try_begin_turn()
    session.end_turn()


# --- Documentación -----------------------------------------------------------------------------


def form_of(schema: dict[str, Any], operation: dict[str, Any]) -> dict[str, Any]:
    """Esquema del formulario de una operación, sin el título, que lleva el nombre de esta."""
    reference: str = operation["requestBody"]["content"]["multipart/form-data"]["schema"]["$ref"]
    form: dict[str, Any] = schema["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    return {key: value for key, value in form.items() if key != "title"}


async def test_openapi_documents_the_streamed_turn(serve: Serve) -> None:
    api = serve()

    schema = (await api.client.get("/openapi.json")).json()

    plain = schema["paths"][turn_url("{session_id}")]["post"]
    stream = schema["paths"][stream_url("{session_id}")]["post"]
    # El mismo formulario multipart que el turno sin streaming.
    assert list(stream["requestBody"]["content"]) == ["multipart/form-data"]
    assert form_of(schema, stream) == form_of(schema, plain)
    assert {"transcript", "attachments"} <= set(form_of(schema, stream)["properties"])
    assert [p["name"] for p in stream["parameters"]] == ["session_id"]
    assert "text/event-stream" in stream["responses"]["200"]["content"]
    assert {"200", "400", "404", "409", "413", "422"} <= set(stream["responses"])
    assert stream["summary"]
    for mentioned in ("delta", "done", "error"):
        assert f"`{mentioned}`" in stream["description"]
