"""Cliente HTTP de la interfaz contra un servicio simulado con `httpx.MockTransport`."""

import email
import email.policy
import json
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import httpx
import pytest

from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import SessionEstimationResponse, SessionStateResponse
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    Attachment,
    EstimationClient,
    EstimationFailure,
    EstimationSuccess,
)

BASE_URL = "http://servicio.test:8000"
SESSION_ID = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"
SESSIONS_URL = f"{BASE_URL}/api/v1/sessions"
SESSION_URL = f"{SESSIONS_URL}/{SESSION_ID}"
TURN_URL = f"{SESSION_URL}/estimate/stream"
TRANSCRIPT = "Cliente: necesitamos una landing con formulario conectado a HubSpot y un blog."
FRAGMENTS = ["## Estimación: Landing\n\n", '| Fase | "Semanas" |', "\n| Diseño | 1 |"]
MEMORY = {
    "project_name": "Atlas",
    "assumed_team_size": 3,
    "mentioned_technologies": ["React", "Django"],
    "agreed_scope": None,
    "explicit_constraints": [],
    "rejected_options": [],
}
EMPTY_MEMORY = {**MEMORY, "project_name": None, "assumed_team_size": None} | {
    "mentioned_technologies": []
}
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
NOT_FOUND = {
    "error_type": "session_not_found",
    "message": "La sesión no existe o ha caducado. Crea una sesión nueva para continuar.",
}
BUSY = {
    "error_type": "session_busy",
    "message": "La sesión tiene un turno en curso. Espera su respuesta antes de enviar otro.",
}


def state_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "session_id": SESSION_ID,
        "turn_count": 0,
        "history_turns": 0,
        "max_turns": 6,
        "project_metadata": EMPTY_MEMORY,
    }
    return {**payload, **overrides}


def done_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "estimation": "".join(FRAGMENTS),
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "fallback_used": False,
        "cache_hit": False,
        "prompt_version": "v4",
        "usage": {"input_tokens": 4000, "output_tokens": 1500},
        "finish_reason": "stop",
        "latency_ms": 812.5,
        "cost_usd": 0.0011,
        "session_id": SESSION_ID,
        "turn": 1,
        "project_metadata": MEMORY,
        "memory_updated": True,
        "attachments": [],
    }
    return {**payload, **overrides}


def sse(*events: tuple[str, Any], ping: bool = False) -> str:
    blocks = [": ping"] if ping else []
    blocks += [f"event: {name}\ndata: {json.dumps(data)}" for name, data in events]
    return "\n\n".join(blocks) + "\n\n"


def sse_response(
    text: str, *, request_id: str = "rid-1", status: int = 200, content_type: str | None = None
) -> httpx.Response:
    headers = {
        "content-type": content_type or "text/event-stream; charset=utf-8",
        "X-Request-ID": request_id,
    }
    return httpx.Response(status, headers=headers, content=text.encode("utf-8"))


def ok_stream() -> str:
    return sse(*[("delta", f) for f in FRAGMENTS], ("done", done_payload()), ping=True)


def error_response(status: int, detail: Any) -> httpx.Response:
    return httpx.Response(status, json={"detail": detail})


def make_client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    timeout_s: float = 30.0,
    clock: Callable[[], float] | None = None,
) -> EstimationClient:
    kwargs: dict[str, Any] = {"transport": httpx.MockTransport(handler)}
    if clock is not None:
        kwargs["clock"] = clock
    return EstimationClient(BASE_URL, timeout_s, **kwargs)


def run(
    client: EstimationClient,
    *,
    attachments: Sequence[Attachment] = (),
    request_id: str = "rid-1",
) -> tuple[list[str], Any]:
    stream = client.stream_turn(
        SESSION_ID,
        transcript=TRANSCRIPT,
        project_type=ProjectType.DATA_PIPELINE,
        detail_level=DetailLevel.DETAILED,
        output_format=OutputFormat.PHASES_TABLE,
        attachments=attachments,
        request_id=request_id,
    )
    fragments = list(stream)
    return fragments, stream.outcome


def form_parts(request: httpx.Request) -> list[tuple[str, str | None, str, bytes]]:
    """Partes de un cuerpo multipart: campo, nombre de fichero, tipo y contenido."""
    header = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    message = email.message_from_bytes(header + request.content, policy=email.policy.HTTP)
    return [
        (
            str(part.get_param("name", header="content-disposition")),
            part.get_filename(),
            part.get_content_type(),
            part.get_payload(decode=True),
        )
        for part in message.iter_parts()
    ]


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Connection refused", request=request)


def timed_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


# --- Crear sesión y leer su estado -------------------------------------------------------------


def test_create_session_posts_without_a_body_and_returns_the_state() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json=state_payload())

    state = make_client(handler).create_session()

    (request,) = seen
    assert (request.method, str(request.url), request.content) == ("POST", SESSIONS_URL, b"")
    assert isinstance(state, SessionStateResponse)
    assert (str(state.session_id), state.turn_count, state.max_turns) == (SESSION_ID, 0, 6)
    assert state.project_metadata.is_empty()


def test_session_state_reads_the_session() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=state_payload(turn_count=2, project_metadata=MEMORY))

    state = make_client(handler).session_state(SESSION_ID)

    (request,) = seen
    assert (request.method, str(request.url)) == ("GET", SESSION_URL)
    assert isinstance(state, SessionStateResponse)
    assert (state.turn_count, state.project_metadata.project_name) == (2, "Atlas")


def session_calls(client: EstimationClient) -> list[Any]:
    return [client.create_session(), client.session_state(SESSION_ID)]


def test_unreachable_service_explains_how_to_start_it() -> None:
    for outcome in session_calls(make_client(refused)):
        assert isinstance(outcome, EstimationFailure)
        assert outcome.kind == "unreachable"
        assert BASE_URL in outcome.message
        assert "uv run uvicorn app.main:app" in outcome.message


def test_session_calls_time_out_with_the_seconds() -> None:
    for outcome in session_calls(make_client(timed_out, timeout_s=45)):
        assert isinstance(outcome, EstimationFailure)
        assert outcome.kind == "timeout"
        assert "45 s" in outcome.message


def test_state_of_an_expired_session_carries_the_service_message() -> None:
    outcome = make_client(lambda _: error_response(404, NOT_FOUND)).session_state(SESSION_ID)

    assert outcome == EstimationFailure(kind="session_expired", message=NOT_FOUND["message"])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(404, json={"detail": "Not Found"}),
        httpx.Response(200, json={"session_id": "no-es-un-uuid"}),
        httpx.Response(200, text="<html>otra cosa</html>"),
    ],
    ids=["500-no-json", "404-de-otra-ruta", "estado-invalido", "200-no-json"],
)
def test_unexpected_session_responses_name_the_status(response: httpx.Response) -> None:
    for outcome in session_calls(make_client(lambda _: response)):
        assert isinstance(outcome, EstimationFailure)
        assert outcome.kind == "unexpected"
        assert f"HTTP {response.status_code}" in outcome.message


# --- Turno en streaming ------------------------------------------------------------------------


def test_turn_sends_a_multipart_form_with_the_request_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return sse_response(ok_stream(), request_id=request.headers["X-Request-ID"])

    run(make_client(handler), request_id="form-42")

    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", TURN_URL)
    assert request.headers["X-Request-ID"] == "form-42"
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    # Sin adjuntos, el formulario sigue siendo multipart y lleva solo los cuatro campos.
    assert [(name, filename, content) for name, filename, _, content in form_parts(request)] == [
        ("transcript", None, TRANSCRIPT.encode()),
        ("project_type", None, b"data_pipeline"),
        ("detail_level", None, b"detailed"),
        ("output_format", None, b"phases_table"),
    ]


def test_turn_sends_each_attachment_with_its_name_and_content() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return sse_response(ok_stream())

    attachments = [
        Attachment("propuesta.pdf", b"%PDF-1.7 contenido de prueba"),
        Attachment("REQUISITOS.DOCX", b"PK contenido de prueba"),
        Attachment("notas.txt", b"texto"),
    ]
    run(make_client(handler), attachments=attachments)

    files = [part for part in form_parts(seen[0]) if part[0] == "attachments"]
    # El tipo sale de la extensión; el servicio no lo usa: decide por firma y extensión.
    assert files == [
        ("attachments", "propuesta.pdf", "application/pdf", b"%PDF-1.7 contenido de prueba"),
        ("attachments", "REQUISITOS.DOCX", DOCX_MIME, b"PK contenido de prueba"),
        ("attachments", "notas.txt", "application/octet-stream", b"texto"),
    ]
    assert len(form_parts(seen[0])) == 4 + 3


def test_turn_yields_fragments_and_the_session_response() -> None:
    summary = {
        "filename": "propuesta.pdf",
        "type": "pdf",
        "pages": 2,
        "pages_without_text": 0,
        "chars": 900,
    }
    text = sse(
        *[("delta", f) for f in FRAGMENTS], ("done", done_payload(turn=3, attachments=[summary]))
    )

    fragments, outcome = run(make_client(lambda _: sse_response(text, request_id="srv-9")))

    assert fragments == FRAGMENTS
    assert isinstance(outcome, EstimationSuccess)
    assert outcome.request_id == "srv-9"
    response = outcome.response
    assert isinstance(response, SessionEstimationResponse)
    assert response.estimation == "".join(FRAGMENTS)
    assert (str(response.session_id), response.turn) == (SESSION_ID, 3)
    assert (response.prompt_version, response.usage.total_tokens) == ("v4", 5500)
    assert response.project_metadata.mentioned_technologies == ["React", "Django"]
    assert response.memory_updated is True
    assert [attachment.filename for attachment in response.attachments] == ["propuesta.pdf"]


@pytest.mark.parametrize("before_text", [True, False], ids=["antes", "a-mitad"])
def test_error_event_is_a_service_failure(before_text: bool) -> None:
    error = {"error_type": "connection", "message": "No se ha podido conectar con el proveedor."}
    deltas = [] if before_text else [("delta", FRAGMENTS[0])]
    handler = lambda _: sse_response(sse(*deltas, ("error", error)))  # noqa: E731

    fragments, outcome = run(make_client(handler))

    assert fragments == ([] if before_text else [FRAGMENTS[0]])
    assert outcome == EstimationFailure(kind="service", message=error["message"])


@pytest.mark.parametrize(
    "text",
    [
        sse(("delta", FRAGMENTS[0])),
        sse(("delta", FRAGMENTS[0]), ("resumen", {"x": 1})),
        sse(("done", {"estimation": "sin el resto de campos"})),
        # La respuesta del turno sin sesión no vale: le faltan los datos de la sesión.
        sse(("done", {k: v for k, v in done_payload().items() if k != "turn"})),
    ],
    ids=["sin-evento-final", "evento-desconocido", "done-invalido", "done-sin-sesion"],
)
def test_malformed_streams_are_unexpected(text: str) -> None:
    _, outcome = run(make_client(lambda _: sse_response(text)))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unexpected"


def test_stream_cut_by_the_connection_is_unexpected() -> None:
    def cut_body() -> Iterator[bytes]:
        yield sse(("delta", FRAGMENTS[0])).encode()
        raise httpx.ReadError("connection reset")

    handler = lambda _: httpx.Response(  # noqa: E731
        200, headers={"content-type": "text/event-stream"}, content=cut_body()
    )

    fragments, outcome = run(make_client(handler))

    assert fragments == [FRAGMENTS[0]]
    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unexpected"


def test_total_deadline_is_enforced_while_reading() -> None:
    ticks: Iterator[float] = iter([0.0, 10.0, 70.0, 200.0, 300.0, 400.0, 500.0])

    fragments, outcome = run(
        make_client(lambda _: sse_response(ok_stream()), timeout_s=60, clock=lambda: next(ticks))
    )

    assert len(fragments) < len(FRAGMENTS)
    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "timeout"
    assert "60 s" in outcome.message


def test_turn_on_an_expired_session() -> None:
    fragments, outcome = run(make_client(lambda _: error_response(404, NOT_FOUND)))

    assert fragments == []
    assert outcome == EstimationFailure(kind="session_expired", message=NOT_FOUND["message"])


def test_turn_on_a_busy_session() -> None:
    _, outcome = run(make_client(lambda _: error_response(409, BUSY)))

    assert outcome == EstimationFailure(kind="session_busy", message=BUSY["message"])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(413, text="Request body too large"),
        httpx.Response(413, json={"detail": "Request body too large"}),
    ],
    ids=["texto", "json"],
)
def test_turn_too_large_has_its_own_message(response: httpx.Response) -> None:
    # El cuerpo del 413 no forma parte del contrato del servicio: el aviso es del cliente.
    _, outcome = run(make_client(lambda _: response))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "too_large"
    assert "tamaño máximo" in outcome.message
    assert "Request body" not in outcome.message


def test_validation_422_lists_messages_with_fields() -> None:
    detail = [
        {"type": "string_too_short", "loc": ["body", "transcript"], "msg": "Muy corto."},
        {"type": "enum", "loc": ["body", "detail_level"], "msg": "Valor no admitido."},
    ]

    fragments, outcome = run(make_client(lambda _: error_response(422, detail)))

    assert fragments == []
    assert outcome == EstimationFailure(
        kind="validation", message="transcript: Muy corto.\ndetail_level: Valor no admitido."
    )


def test_rejected_attachment_is_named_by_the_client() -> None:
    # El servicio señala el fichero por su posición, para no devolver su nombre.
    detail = [
        {
            "type": "attachment_encrypted",
            "loc": ["body", "attachments", 1],
            "msg": "El PDF está cifrado. Envía una copia sin protección.",
        }
    ]
    attachments = [Attachment("propuesta.pdf", b"%PDF-1"), Attachment("requisitos.pdf", b"%PDF-2")]

    _, outcome = run(make_client(lambda _: error_response(422, detail)), attachments=attachments)

    assert outcome == EstimationFailure(
        kind="validation",
        message="requisitos.pdf: El PDF está cifrado. Envía una copia sin protección.",
    )


@pytest.mark.parametrize("loc", [["body", "attachments"], ["body", "attachments", 7]])
def test_attachment_rejection_without_a_known_file_names_the_field(loc: list[Any]) -> None:
    detail = [{"type": "too_many_attachments", "loc": loc, "msg": "Demasiados adjuntos."}]
    attachments = [Attachment("propuesta.pdf", b"%PDF-1")]

    _, outcome = run(make_client(lambda _: error_response(422, detail)), attachments=attachments)

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "validation"
    assert outcome.message.startswith("attachments")
    assert outcome.message.endswith(": Demasiados adjuntos.")
    assert "propuesta.pdf" not in outcome.message


def test_error_object_with_message_is_a_service_failure() -> None:
    detail = {"error_type": "refusal", "message": "El modelo ha declinado."}

    _, outcome = run(make_client(lambda _: error_response(422, detail)))

    assert outcome == EstimationFailure(kind="service", message="El modelo ha declinado.")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(200, json={"estimation": "no es un stream"}),
        httpx.Response(400, json={"detail": "El cuerpo del turno debe ser un formulario."}),
        httpx.Response(404, json={"detail": "Not Found"}),
    ],
    ids=["500-no-json", "200-sin-sse", "400", "404-de-otra-ruta"],
)
def test_unexpected_turn_responses_name_the_status(response: httpx.Response) -> None:
    _, outcome = run(make_client(lambda _: response))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unexpected"
    assert f"HTTP {response.status_code}" in outcome.message


def test_turn_against_an_unreachable_service() -> None:
    _, outcome = run(make_client(refused))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unreachable"
    assert BASE_URL in outcome.message
    assert "uv run uvicorn app.main:app" in outcome.message


def test_read_timeout_names_the_seconds() -> None:
    _, outcome = run(make_client(timed_out, timeout_s=45))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "timeout"
    assert "45 s" in outcome.message


# --- Etiquetas ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("labels", "enum"),
    [
        (PROJECT_TYPE_LABELS, ProjectType),
        (DETAIL_LEVEL_LABELS, DetailLevel),
        (OUTPUT_FORMAT_LABELS, OutputFormat),
    ],
)
def test_labels_cover_every_member(labels: dict[Any, str], enum: Any) -> None:
    assert set(labels) == set(enum)
    assert all(label.strip() for label in labels.values())
    assert len(set(labels.values())) == len(labels)
