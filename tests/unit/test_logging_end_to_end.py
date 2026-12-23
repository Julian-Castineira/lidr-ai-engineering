"""Salida real del registro en una estimación y en un turno de sesión: JSON, correlación y sin
contenido."""

import json
import logging
from collections.abc import Iterator
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import Settings, get_settings
from app.main import app
from app.routers.estimations import get_llm_gateway
from app.services.llm_gateway import LLMGateway
from tests import documents
from tests.conftest import FAKE_KEY, FakeLiteLLM, make_model_response

ESTIMATION_PARAMS = {
    "project_type": "web_saas",
    "detail_level": "medium",
    "output_format": "line_items",
}
TRANSCRIPTION = (
    "Cliente: necesitamos una landing para captar alumnos conectada a HubSpot. "
    "Contacto: Ana Pérez, ana@ejemplo.test."
)
ESTIMATION = "## Estimación: Landing secreta\n\n| Tarea | Rol | Horas | Coste (EUR) |"
PRIMARY = "anthropic/claude-haiku-5-5"
# Lo que devuelve la extracción de la memoria: el nombre del proyecto que da el usuario.
MEMORY_UPDATE = json.dumps(
    {
        "project_name": "Atlas",
        "assumed_team_size": None,
        "agreed_scope": None,
        "technologies_added": [],
        "technologies_removed": [],
        "constraints_added": [],
        "constraints_removed": [],
        "options_rejected": [],
    }
)
UNKNOWN_SESSION = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"


@pytest.fixture
def json_debug_app() -> Iterator[FakeLiteLLM]:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        ANTHROPIC_API_KEY=FAKE_KEY,
        APP_ENV="production",
        LOG_LEVEL="DEBUG",
        LLM_FALLBACK_MODELS="none",
    )
    fake = FakeLiteLLM({"anthropic/claude-haiku-5-5": [make_model_response(ESTIMATION)]})
    gateway = LLMGateway.from_settings(
        settings, completion=fake.completion, acompletion=fake.acompletion
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    yield fake
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_estimation_logs_are_json_correlated_and_without_content(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/estimate",
            json={"transcription": TRANSCRIPTION, **ESTIMATION_PARAMS},
            headers={"X-Request-ID": "e2e-1"},
        )

    assert response.status_code == 200
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    request_events = [event for event in events if event.get("request_id") == "e2e-1"]
    names = [event["event"] for event in request_events]
    assert names[:3] == ["prompt_rendered", "llm_call_started", "llm_call_completed"]
    # llm_cache_store se emite desde un hilo (anyio.to_thread): también lleva el request_id.
    assert "llm_cache_store" in names
    assert names[-1] == "estimation_completed"
    assert all("timestamp" in event and "level" in event for event in events)
    for secret in ("Ana Pérez", "ana@ejemplo.test", "Landing secreta", FAKE_KEY):
        assert secret not in output


def test_session_logs_carry_an_abbreviated_session_and_no_content(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    # Un turno (estimación y extracción) y, después, una estimación sin sesión.
    json_debug_app.script[PRIMARY] = [
        make_model_response(ESTIMATION),
        make_model_response(MEMORY_UPDATE),
        make_model_response(ESTIMATION),
    ]
    # El mensaje nombra el proyecto y la extracción devuelve ese nombre.
    form = {"transcript": f"{TRANSCRIPTION} El proyecto se llama Atlas.", **ESTIMATION_PARAMS}

    with TestClient(app) as client:
        session_id = client.post("/api/v1/sessions", headers={"X-Request-ID": "e2e-create"}).json()[
            "session_id"
        ]
        turn = client.post(
            f"/api/v1/sessions/{session_id}/estimate",
            files={name: (None, value) for name, value in form.items()},
            headers={"X-Request-ID": "e2e-turn"},
        )
        missing = client.get(
            f"/api/v1/sessions/{UNKNOWN_SESSION}", headers={"X-Request-ID": "e2e-missing"}
        )
        plain = client.post(
            "/api/v1/estimate",
            json={"transcription": TRANSCRIPTION, **ESTIMATION_PARAMS},
            headers={"X-Request-ID": "e2e-plain"},
        )

    assert (turn.status_code, missing.status_code, plain.status_code) == (200, 404, 200)
    assert turn.json()["project_metadata"]["project_name"] == "Atlas"
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]

    def of_request(request_id: str) -> list[dict[str, object]]:
        return [event for event in events if event.get("request_id") == request_id]

    # Crear la sesión: un evento con las sesiones activas y el identificador abreviado.
    (created,) = of_request("e2e-create")
    assert (created["event"], created["active_sessions"]) == ("session_created", 1)
    assert created["session"] == session_id[:8]
    # Todos los eventos del turno llevan `session`, también los emitidos desde un hilo.
    turn_events = of_request("e2e-turn")
    names = [event["event"] for event in turn_events]
    assert names[0] == "prompt_rendered"
    assert names[-1] == "session_turn_completed"
    assert {
        "llm_call_started",
        "llm_call_completed",
        "llm_cache_store",
        "estimation_completed",
        "session_memory_extracted",
    } <= set(names)
    assert {event["session"] for event in turn_events} == {session_id[:8]}
    # Una petición posterior sin sesión no lleva el campo. Que no lo herede de la anterior cuando
    # comparten contexto lo prueba test_log_context_does_not_leak_into_the_next_request.
    plain_events = of_request("e2e-plain")
    assert "estimation_completed" in [event["event"] for event in plain_events]
    assert all("session" not in event for event in plain_events)
    # La sesión que no existe no genera ningún evento de la aplicación: su único registro es la
    # línea de acceso del servidor (test_uvicorn_access_line_shows_an_abbreviated_session).
    assert of_request("e2e-missing") == []
    # Ni el contenido ni los identificadores completos (el de la sesión y el que no existe).
    for secret in (
        "Ana Pérez",
        "ana@ejemplo.test",
        "Atlas",
        "Landing secreta",
        FAKE_KEY,
        session_id,
        UNKNOWN_SESSION,
    ):
        assert secret not in output


ATTACHMENT_NAME = "ana-perez-contrato.pdf"
ATTACHMENT_TEXT = "Contrato de Ana Pérez: integración con el ERP Hermes."


def turn_with_attachment(client: TestClient, session_id: str, pdf: bytes, request_id: str) -> int:
    form = {"transcript": "Estima el proyecto del documento adjunto.", **ESTIMATION_PARAMS}
    response = client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        files=[
            *((name, (None, value)) for name, value in form.items()),
            ("attachments", (ATTACHMENT_NAME, pdf, "application/pdf")),
        ],
        headers={"X-Request-ID": request_id},
    )
    return response.status_code


def test_turn_with_an_attachment_logs_its_counts_and_neither_its_name_nor_its_text(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    json_debug_app.script[PRIMARY] = [
        make_model_response(ESTIMATION),
        # Un turno con adjuntos extrae la memoria en dos consultas.
        make_model_response(MEMORY_UPDATE),
        make_model_response(MEMORY_UPDATE),
    ]
    pdf = documents.text_pdf(ATTACHMENT_TEXT)

    with TestClient(app) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        status = turn_with_attachment(client, session_id, pdf, "e2e-adjunto")

    assert status == 200
    # El texto del adjunto ha llegado al modelo: el registro es lo único que no lo lleva.
    assert "Ana Pérez" in json_debug_app.calls[0]["messages"][-1]["content"]
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    (extracted,) = [event for event in events if event["event"] == "session_attachments_extracted"]
    assert (extracted["request_id"], extracted["session"]) == ("e2e-adjunto", session_id[:8])
    assert (extracted["files"], extracted["types"], extracted["pages"]) == (1, ["pdf"], 1)
    assert (extracted["bytes"], extracted["chars"]) == (len(pdf), len(ATTACHMENT_TEXT))
    assert isinstance(extracted["duration_ms"], int | float)
    assert "session_attachments_rejected" not in [event["event"] for event in events]
    for secret in ("ana-perez-contrato", "Ana Pérez", "ERP Hermes"):
        assert secret not in output


def test_rejected_attachment_logs_its_reason_and_nothing_from_the_pdf_library(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(app) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        status = turn_with_attachment(client, session_id, documents.damaged_pdf(), "e2e-rechazo")

    assert status == 422
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    (rejected,) = [event for event in events if event["event"] == "session_attachments_rejected"]
    assert (rejected["level"], rejected["session"]) == ("warning", session_id[:8])
    assert (rejected["reason"], rejected["index"]) == ("attachment_unreadable", 0)
    # La clase del error de la biblioteca, nunca su mensaje.
    assert str(rejected["error"]).isidentifier()
    assert "session_attachments_extracted" not in [event["event"] for event in events]
    assert [event for event in events if str(event.get("logger", "")).startswith("pypdf")] == []
    assert "ana-perez-contrato" not in output
    assert json_debug_app.calls == []


def test_unreadable_form_is_rejected_without_logging_any_byte_of_it(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    # Una cabecera de parte inválida: el analizador de formularios avisa citando el byte que ha
    # encontrado. Ese aviso no debe llegar a los registros.
    body = "--limite\r\nAna Pérez: esto no es una cabecera\r\n\r\n".encode()

    with TestClient(app) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        response = client.post(
            f"/api/v1/sessions/{session_id}/estimate",
            content=body,
            headers={"Content-Type": "multipart/form-data; boundary=limite"},
        )

    assert response.status_code == 400
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert [event for event in events if str(event["logger"]).startswith("python_multipart")] == []
    assert "Ana Pérez" not in output
    assert session_id not in output
    assert json_debug_app.calls == []


class AccessLoggingServer:
    """Imita al servidor: registra la línea de acceso al empezar la respuesta, como uvicorn.

    uvicorn la escribe dentro de `send`, con el contexto de registro que la aplicación tenga
    vinculado en ese momento. `TestClient` no la escribe: sin esta envoltura, la línea de acceso
    de una petición no se puede comprobar de extremo a extremo.
    """

    def __init__(self, application: ASGIApp) -> None:
        self._application = application

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._application(scope, receive, send)
            return

        # La ruta y la query, como las escribe uvicorn (`get_path_with_query_string`).
        target = quote(scope["path"])
        if scope["query_string"]:
            target = f"{target}?{scope['query_string'].decode('ascii')}"

        async def send_logging_access(message: Message) -> None:
            if message["type"] == "http.response.start":
                logging.getLogger("uvicorn.access").info(
                    '%s - "%s %s HTTP/%s" %d',
                    "127.0.0.1:50000",
                    scope["method"],
                    target,
                    scope["http_version"],
                    message["status"],
                )
            await send(message)

        await self._application(scope, receive, send_logging_access)


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        pytest.param(
            "--limite\r\nAna Pérez: esto no es una cabecera\r\n\r\n".encode(),
            "multipart/form-data; boundary=limite",
            id="formulario_ilegible",
        ),
        pytest.param('{"transcript": "Ana Pérez"}'.encode(), "application/json", id="cuerpo_json"),
    ],
)
def test_access_line_of_a_turn_rejected_before_resolving_the_session_carries_it(
    json_debug_app: FakeLiteLLM,
    capsys: pytest.CaptureFixture[str],
    body: bytes,
    content_type: str,
) -> None:
    # El 400 sale antes de que ninguna dependencia consulte la sesión, y su único registro es
    # la línea de acceso: debe llevar la sesión abreviada, en el campo y en la ruta.
    with TestClient(AccessLoggingServer(app)) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        response = client.post(
            f"/api/v1/sessions/{session_id}/estimate",
            content=body,
            headers={"Content-Type": content_type, "X-Request-ID": "e2e-rejected"},
        )

    assert response.status_code == 400
    output = capsys.readouterr().err
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    (access,) = [event for event in events if event.get("request_id") == "e2e-rejected"]
    assert access["logger"] == "uvicorn.access"
    assert access["session"] == session_id[:8]
    assert f"/api/v1/sessions/{session_id[:8]}/estimate" in access["event"]
    assert session_id not in output
    assert "Ana Pérez" not in output
    assert json_debug_app.calls == []


def test_session_identifier_repeated_by_the_client_stays_out_of_the_logs(
    json_debug_app: FakeLiteLLM, capsys: pytest.CaptureFixture[str]
) -> None:
    # El cliente repite el identificador donde no toca: como `X-Request-ID` de sus peticiones,
    # en la query y en una ruta mal escrita.
    json_debug_app.script[PRIMARY] = [
        make_model_response(ESTIMATION),
        make_model_response(MEMORY_UPDATE),
    ]
    form = {"transcript": TRANSCRIPTION, **ESTIMATION_PARAMS}

    with TestClient(AccessLoggingServer(app)) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        session_hex = session_id.replace("-", "")
        turn = client.post(
            f"/api/v1/sessions/{session_id}/estimate",
            files={name: (None, value) for name, value in form.items()},
            headers={"X-Request-ID": session_id},
        )
        state = client.get(
            f"/api/v1/sessions/{session_id}", headers={"X-Request-ID": session_hex.upper()}
        )
        by_query = client.get(
            "/api/v1/sessions",
            params={"session_id": session_id},
            headers={"X-Request-ID": f"consulta-{session_id}"},
        )
        mistyped = client.get(
            f"/api/v1/sessions//{session_id}", headers={"X-Request-ID": session_id}
        )

    responses = (turn, state, by_query, mistyped)
    assert [response.status_code for response in responses] == [200, 200, 405, 404]
    # La respuesta devuelve un identificador de petición nuevo, no el que envió el cliente.
    request_ids = [response.headers["X-Request-ID"] for response in responses]
    assert all(session_hex not in request_id.replace("-", "").lower() for request_id in request_ids)
    output = capsys.readouterr().err
    for written in (session_id, session_id.upper(), session_hex, session_hex.upper()):
        assert written not in output
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]

    def of_request(request_id: str) -> list[dict[str, object]]:
        return [event for event in events if event.get("request_id") == request_id]

    # Cada petición conserva su correlación con el identificador nuevo y la sesión abreviada.
    turn_events = of_request(request_ids[0])
    assert "session_turn_completed" in [event["event"] for event in turn_events]
    assert {event["session"] for event in turn_events} == {session_id[:8]}
    # Las dos peticiones que no llegan a ninguna sesión solo dejan su línea de acceso.
    (query_access,) = of_request(request_ids[2])
    assert f"GET /api/v1/sessions?session_id={session_id[:8]} HTTP/1.1" in str(
        query_access["event"]
    )
    (mistyped_access,) = of_request(request_ids[3])
    assert f"GET /api/v1/sessions//{session_id[:8]} HTTP/1.1" in str(mistyped_access["event"])
