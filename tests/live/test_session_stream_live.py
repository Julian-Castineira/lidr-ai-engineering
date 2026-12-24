"""Conversación real en streaming (con coste). Solo se ejecuta con `pytest -m live`.

Dos turnos por `POST /api/v1/sessions/{session_id}/estimate/stream`, cinco consultas al modelo
(la estimación de cada uno y tres extracciones de la memoria, dos en el turno con adjunto):
menos de 0,01 USD con el modelo principal. El documento se genera en el test, con datos
ficticios que no aparecen en ningún mensaje: si la estimación o la memoria los nombran, han
salido del adjunto.

1. Un PDF, con un mensaje que no describe el proyecto: la estimación llega en fragmentos y el
   evento final trae la memoria con un hecho del documento.
2. Un mensaje corto sin adjuntos: la conversación conserva el documento del turno anterior.

El cliente de pruebas entrega la respuesta cuando ha terminado, así que el tiempo hasta el
primer fragmento se mide donde sale: un envoltorio ASGI anota el instante de cada trozo.
"""

import time
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.main import app
from tests import documents
from tests.sse import parse_events

pytestmark = pytest.mark.live

Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

# «Torniquex» no existe, y ningún mensaje lo nombra.
PROPOSAL_PDF = documents.text_pdf(
    "Propuesta del proyecto Nebula. Portal de reservas de salas para un espacio de coworking: "
    "los socios reservan por horas desde la web y recepción gestiona la ocupación. "
    "El backend se desarrollará con FastAPI. "
    "Es obligatoria la integración con el sistema de control de accesos Torniquex."
)
FIRST_MESSAGE = "Estima el proyecto descrito en el documento adjunto."
SECOND_MESSAGE = "Contad con un equipo de tres personas."


class Stopwatch:
    """Envoltorio ASGI que anota cuándo sale de la aplicación cada trozo de una respuesta."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.chunks: list[tuple[float, bytes]] = []

    async def __call__(self, scope: MutableMapping[str, Any], receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        async def timed(message: Message) -> None:
            if message["type"] == "http.response.body":
                self.chunks.append((time.perf_counter(), message.get("body", b"")))
            await send(message)

        await self._inner(scope, receive, timed)


@dataclass(frozen=True)
class StreamedTurn:
    fragments: list[str]
    done: dict[str, Any]
    first_fragment_s: float
    total_s: float


def stream_turn(
    client: TestClient,
    stopwatch: Stopwatch,
    session_id: str,
    message: str,
    *attachments: tuple[str, bytes],
) -> StreamedTurn:
    form = {
        "transcript": message,
        "project_type": "web_saas",
        "detail_level": "medium",
        "output_format": "line_items",
    }
    stopwatch.chunks.clear()
    started = time.perf_counter()
    response = client.post(
        f"/api/v1/sessions/{session_id}/estimate/stream",
        files=[
            *((name, (None, value)) for name, value in form.items()),
            # Sin Content-Type propio: el servicio decide el tipo por la extensión y la firma.
            *(("attachments", (filename, data)) for filename, data in attachments),
        ],
    )
    finished = time.perf_counter()
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_events(response.text)
    *deltas, (last, done) = events
    assert last == "done", events[-1]
    assert {name for name, _ in deltas} == {"delta"}
    first_fragment = next(at for at, chunk in stopwatch.chunks if b"event: delta" in chunk)
    return StreamedTurn(
        fragments=[fragment for _, fragment in deltas],
        done=done,
        first_fragment_s=first_fragment - started,
        total_s=finished - started,
    )


def mentions(text: str, *terms: str) -> bool:
    """Si el texto nombra alguno de los términos, sin distinguir mayúsculas."""
    return any(term in text.casefold() for term in terms)


def test_real_streamed_session_reads_its_attachment_and_keeps_the_context() -> None:
    # Sin caché: cada consulta es una llamada real y sus cifras son las del proveedor.
    settings = Settings().model_copy(update={"cache_enabled": False})
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY no configurada")
    app.dependency_overrides[get_settings] = lambda: settings
    stopwatch = Stopwatch(app)

    try:
        # capture_logs después del arranque, que es donde se configura el registro.
        with TestClient(stopwatch) as client, capture_logs() as logs:
            session_id = client.post("/api/v1/sessions").json()["session_id"]
            first = stream_turn(
                client, stopwatch, session_id, FIRST_MESSAGE, ("propuesta.pdf", PROPOSAL_PDF)
            )
            second = stream_turn(client, stopwatch, session_id, SECOND_MESSAGE)
            state = client.get(f"/api/v1/sessions/{session_id}")
    finally:
        app.dependency_overrides.clear()

    turns = [first, second]
    for number, turn in enumerate(turns, start=1):
        # La estimación llega en fragmentos, antes de terminar, y `done` la trae completa.
        assert len(turn.fragments) > 1
        assert "".join(turn.fragments) == turn.done["estimation"]
        assert turn.first_fragment_s < turn.total_s
        assert turn.done["session_id"] == session_id
        assert turn.done["turn"] == number
        assert turn.done["provider"] == "anthropic"
        assert turn.done["cache_hit"] is False
        assert turn.done["finish_reason"] == "stop"
        assert turn.done["prompt_version"] == settings.session_prompt_version

    # 1. El evento final resume el adjunto, y la estimación y la memoria usan lo que dice.
    (pdf,) = first.done["attachments"]
    assert (pdf["filename"], pdf["type"], pdf["pages"]) == ("propuesta.pdf", "pdf", 1)
    assert mentions(first.done["estimation"], "torniquex", "control de accesos")
    assert first.done["memory_updated"] is True
    assert mentions(" ".join(first.done["project_metadata"]["mentioned_technologies"]), "fastapi")

    # 2. El segundo turno no lleva el documento, pero la conversación lo conserva.
    assert second.done["attachments"] == []
    assert mentions(second.done["estimation"], "torniquex", "control de accesos")
    memory = second.done["project_metadata"]
    assert memory["assumed_team_size"] == 3
    assert mentions(" ".join(memory["mentioned_technologies"]), "fastapi")

    # El servicio ha guardado los dos turnos, con la memoria del último evento final.
    assert state.status_code == 200
    assert state.json()["turn_count"] == 2
    assert state.json()["project_metadata"] == memory

    # Los registros no llevan el nombre del fichero, su texto ni la credencial de la sesión.
    assert not [event for event in logs if event["event"] == "estimation_cancelled"]
    assert not [event for event in logs if event["event"] == "session_memory_extraction_failed"]
    memory_extractions = [event for event in logs if event["event"] == "session_memory_extracted"]
    assert [event["source"] for event in memory_extractions] == [
        "message",
        "attachments",
        "message",
    ]
    logged = repr(logs)
    for private in ("Torniquex", "propuesta.pdf", "coworking", session_id):
        assert private not in logged

    print()
    pending = list(memory_extractions)
    for turn in turns:
        done = turn.done
        usage = done["usage"]
        print(
            f"turno {done['turn']}: primer fragmento a los {turn.first_fragment_s:.2f} s, "
            f"respuesta completa a los {turn.total_s:.2f} s, {len(turn.fragments)} fragmentos | "
            f"estimación {done['latency_ms']:.0f} ms, "
            f"{usage['input_tokens']} in / {usage['output_tokens']} out, "
            f"{done['cost_usd']:.5f} USD | {done['model']}"
        )
        for extraction in [pending.pop(0) for _ in range(2 if done["attachments"] else 1)]:
            print(
                f"  memoria [{extraction['source']}]: {extraction['latency_ms']:.0f} ms, "
                f"{extraction['input_tokens']} in / {extraction['output_tokens']} out, "
                f"{extraction['cost_usd']:.5f} USD"
            )
    total = sum(turn.done["cost_usd"] for turn in turns) + sum(
        extraction["cost_usd"] for extraction in memory_extractions
    )
    print(f"total de la conversación: {total:.5f} USD")
    print(f"memoria final: {memory}")
