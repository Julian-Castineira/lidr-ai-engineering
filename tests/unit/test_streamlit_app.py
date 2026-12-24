"""Interfaz de estimación (streamlit_app.py) contra un servicio simulado: sin red ni API keys."""

import ast
import dataclasses
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import streamlit as st
from pydantic import BaseModel
from streamlit.delta_generator import DeltaGenerator
from streamlit.runtime.scriptrunner import StopException
from streamlit.testing.v1 import AppTest

from app.config import Settings
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    EstimationClient,
)
from tests.documents import text_pdf, word_document
from tests.http_forms import form_fields, form_files

APP_PATH = Path(__file__).resolve().parents[2] / "streamlit_app.py"
SESSIONS_PATH = "/api/v1/sessions"
SESSION_IDS = [
    "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c",
    "9b8c7d6e-1a2b-4c3d-8e4f-5a6b7c8d9e0f",
    "c1d2e3f4-a5b6-4c7d-9e8f-0a1b2c3d4e5f",
]
TRANSCRIPT = (
    "Cliente: queremos una landing para captar alumnos, conectada a HubSpot, y un blog "
    "para publicar noticias dos veces al mes."
)
FOLLOW_UP = "Seremos tres personas"
FRAGMENTS = ["## Estimación: Landing con blog\n\n", "| Fase | Semanas |\n", "| Diseño | 1 |"]
ESTIMATION = "".join(FRAGMENTS)
EMPTY_MEMORY: dict[str, Any] = {
    "project_name": None,
    "assumed_team_size": None,
    "mentioned_technologies": [],
    "agreed_scope": None,
    "explicit_constraints": [],
    "rejected_options": [],
}
MEMORY = {
    **EMPTY_MEMORY,
    "project_name": "Atlas",
    "assumed_team_size": 3,
    "mentioned_technologies": ["React", "Django"],
}
NOT_FOUND = {
    "error_type": "session_not_found",
    "message": "La sesión no existe o ha caducado. Crea una sesión nueva para continuar.",
}
BUSY = {
    "error_type": "session_busy",
    "message": "La sesión tiene un turno en curso. Espera su respuesta antes de enviar otro.",
}
ALL_PROVIDERS_FAILED = {
    "error_type": "all_providers_failed",
    "message": "Ningún proveedor de IA está disponible. Inténtalo más tarde.",
}
OUT_OF_SYNC = "no ha recibido entero"
PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

Handler = Callable[[httpx.Request], httpx.Response]
OpenApp = Callable[[], AppTest]
Upload = tuple[str, bytes, str]


def state_payload(session_id: str, **overrides: Any) -> dict[str, Any]:
    payload = {
        "session_id": session_id,
        "turn_count": 0,
        "history_turns": 0,
        "max_turns": 6,
        "project_metadata": EMPTY_MEMORY,
    }
    return {**payload, **overrides}


def session_of(request: httpx.Request) -> str:
    """Identificador de la sesión en la ruta `/api/v1/sessions/{id}[/…]`."""
    return request.url.path.removeprefix(SESSIONS_PATH + "/").split("/")[0]


def done_payload(request: httpx.Request, **overrides: Any) -> dict[str, Any]:
    payload = {
        "estimation": ESTIMATION,
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "fallback_used": False,
        "cache_hit": False,
        "prompt_version": "v4",
        "usage": {"input_tokens": 4000, "output_tokens": 1500},
        "finish_reason": "stop",
        "latency_ms": 8123.0,
        "cost_usd": 0.0011,
        "session_id": session_of(request),
        "turn": 1,
        "project_metadata": EMPTY_MEMORY,
        "memory_updated": False,
        "attachments": [],
    }
    return {**payload, **overrides}


def sse(*events: tuple[str, Any]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


def stream_response(request: httpx.Request, content: str | Iterator[bytes]) -> httpx.Response:
    body = content.encode("utf-8") if isinstance(content, str) else content
    return httpx.Response(
        200,
        headers={
            "content-type": "text/event-stream; charset=utf-8",
            "X-Request-ID": request.headers["X-Request-ID"],
        },
        content=body,
    )


def ok(*, fragments: list[str] = FRAGMENTS, **done: Any) -> Handler:
    """Turno correcto: los fragmentos y el evento final, con la estimación completa."""

    def handler(request: httpx.Request) -> httpx.Response:
        payload = done_payload(request, estimation="".join(fragments), **done)
        return stream_response(
            request, sse(*[("delta", fragment) for fragment in fragments], ("done", payload))
        )

    return handler


def error_event(detail: dict[str, str], *, fragments: list[str] = FRAGMENTS[:1]) -> Handler:
    """Turno que falla a mitad: algunos fragmentos y un evento `error`."""
    events = [*[("delta", fragment) for fragment in fragments], ("error", detail)]
    return lambda request: stream_response(request, sse(*events))


def http_error(status: int, detail: Any) -> Handler:
    return lambda _: httpx.Response(status, json={"detail": detail})


def cut_after_fragments(request: httpx.Request) -> httpx.Response:
    """El stream se acaba sin evento final."""
    return stream_response(request, sse(*[("delta", fragment) for fragment in FRAGMENTS[:2]]))


def interrupted_by_the_user(request: httpx.Request) -> httpx.Response:
    """Streamlit detiene el script a mitad del envío porque el usuario ha interactuado."""

    def body() -> Iterator[bytes]:
        yield sse(("delta", FRAGMENTS[0])).encode("utf-8")
        raise StopException()

    return stream_response(request, body())


def timed_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("Sin respuesta", request=request)


class FakeService:
    """Servicio simulado: crea sesiones, devuelve su estado y responde los turnos en orden."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.turns: list[Handler] = []
        self.down = False
        self.turn_count = 0
        self.memory: dict[str, Any] = EMPTY_MEMORY
        self._ids = iter(SESSION_IDS)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("Connection refused", request=request)
        if request.method == "POST" and request.url.path == SESSIONS_PATH:
            return httpx.Response(201, json=state_payload(next(self._ids)))
        if request.method == "GET":
            payload = state_payload(
                session_of(request), turn_count=self.turn_count, project_metadata=self.memory
            )
            return httpx.Response(200, json=payload)
        assert self.turns, "la interfaz ha enviado un turno que el test no esperaba"
        return self.turns.pop(0)(request)

    def stop_listening(self, request: httpx.Request) -> httpx.Response:
        """Respuesta de un turno: el servicio deja de escuchar desde esta petición."""
        self.down = True
        raise httpx.ConnectError("Connection refused", request=request)

    @property
    def creations(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST" and r.url.path == SESSIONS_PATH]

    @property
    def state_reads(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "GET"]

    @property
    def turn_posts(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/estimate/stream")]


@pytest.fixture
def service() -> FakeService:
    return FakeService()


@pytest.fixture
def open_app(
    monkeypatch: pytest.MonkeyPatch, settings_without_key: Settings, service: FakeService
) -> Iterator[OpenApp]:
    """Abre la interfaz con un cliente sobre `MockTransport` y una configuración sin claves."""
    build = EstimationClient.from_settings
    monkeypatch.setattr("app.config.get_settings", lambda: settings_without_key)
    monkeypatch.setattr(
        EstimationClient,
        "from_settings",
        lambda settings: build(settings, transport=httpx.MockTransport(service)),
    )

    def start() -> AppTest:
        return AppTest.from_file(APP_PATH, default_timeout=10).run()

    st.cache_resource.clear()
    yield start
    st.cache_resource.clear()


def send(
    app: AppTest,
    message: str = TRANSCRIPT,
    *,
    attachments: list[Upload] | None = None,
    project_type: ProjectType | None = None,
    detail_level: DetailLevel | None = None,
    output_format: OutputFormat | None = None,
) -> AppTest:
    app.text_area[0].input(message)
    if attachments is not None:
        app.file_uploader[0].set_value(attachments)
    for key, value in (
        ("project_type", project_type),
        ("detail_level", detail_level),
        ("output_format", output_format),
    ):
        if value is not None:
            app.selectbox(key=key).set_value(value)
    return app.main.button[0].click().run()


def conversation(app: AppTest) -> list[tuple[str, str]]:
    """Mensajes de la conversación, en orden: quién habla y lo que se le muestra."""
    return [
        (message.name, "\n".join(str(e.value) for e in [*message.text, *message.markdown]))
        for message in app.chat_message
    ]


def notices(app: AppTest) -> list[str]:
    return [str(element.value) for element in [*app.error, *app.warning, *app.info]]


def shown(block: Any) -> str:
    """Todo el texto que pinta un bloque de la interfaz."""
    kinds = ("markdown", "caption", "text", "error", "warning", "info", "title", "header")
    return "\n".join(str(node.value) for node in block if node.type in kinds)


def metrics(app: AppTest) -> dict[str, str]:
    return {metric.label: str(metric.value) for metric in app.sidebar.metric}


def memory_panel(app: AppTest) -> dict[str, str]:
    """Campos de la memoria en el panel lateral: cada etiqueta con el texto que la sigue."""
    panel: dict[str, str] = {}
    label: str | None = None
    for node in app.sidebar:
        if node.type == "caption":
            label = str(node.value)
        elif node.type == "text" and label is not None:
            panel[label] = str(node.value)
            label = None
        elif node.type != "sidebar":
            label = None
    return panel


def leaves(value: Any) -> Iterator[Any]:
    """Valores simples que contiene, a cualquier profundidad, un valor del estado."""
    if isinstance(value, BaseModel):
        yield from leaves(value.model_dump())
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        yield from leaves([getattr(value, f.name) for f in dataclasses.fields(value)])
    elif isinstance(value, dict):
        yield from leaves([*value.keys(), *value.values()])
    elif isinstance(value, list | tuple | set | frozenset):
        for item in value:
            yield from leaves(item)
    else:
        yield value


# --- Sesión de la conversación ---


def test_opening_creates_a_session_and_sends_no_turn(
    open_app: OpenApp, service: FakeService
) -> None:
    app = open_app()

    assert not app.exception
    assert len(service.creations) == 1
    assert service.turn_posts == []
    assert not app.error


def test_two_turns_share_one_session(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(), ok(turn=2)]
    app = open_app()

    send(app)
    send(app, FOLLOW_UP)

    assert not app.exception
    assert len(service.creations) == 1
    assert [session_of(request) for request in service.turn_posts] == [SESSION_IDS[0]] * 2


def test_new_conversation_starts_another_session_and_clears_the_screen(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok(project_metadata=MEMORY), ok()]
    app = open_app()
    send(app)
    assert memory_panel(app)["Nombre"] == "Atlas"

    app.sidebar.button[0].click().run()

    assert not app.exception
    assert len(service.creations) == 2
    assert conversation(app) == []
    assert "aún no tiene hechos" in shown(app.sidebar)
    assert "Aún no hay estimaciones" in shown(app.sidebar)
    assert not app.sidebar.metric
    assert SESSION_IDS[1][:8] in shown(app.sidebar)

    send(app)

    assert session_of(service.turn_posts[-1]) == SESSION_IDS[1]
    assert len(conversation(app)) == 2


def test_service_down_on_opening_is_reported_and_retried(
    open_app: OpenApp, service: FakeService
) -> None:
    service.down = True
    app = open_app()

    assert not app.exception
    assert any("uv run uvicorn app.main:app" in notice for notice in notices(app))

    send(app)

    assert service.turn_posts == []
    assert app.text_area[0].value == TRANSCRIPT
    assert any("uv run uvicorn app.main:app" in notice for notice in notices(app))

    service.down = False
    service.turns = [ok()]
    send(app)

    assert not app.error
    assert [session_of(request) for request in service.turn_posts] == [SESSION_IDS[0]]
    assert len(conversation(app)) == 2


def test_session_id_is_abbreviated(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok()]
    app = open_app()

    send(app)

    assert SESSION_IDS[0][:8] in shown(app.sidebar)
    assert SESSION_IDS[0] not in shown(app.sidebar)
    assert SESSION_IDS[0] not in shown(app.main)


# --- Conversación por turnos ---


def test_two_turns_are_shown_in_order(open_app: OpenApp, service: FakeService) -> None:
    second = ["## Estimación: Landing con blog\n\n", "Con tres personas: 2 semanas."]
    service.turns = [ok(), ok(fragments=second, turn=2)]
    app = open_app()

    send(app)
    send(app, FOLLOW_UP)

    assert conversation(app) == [
        ("user", TRANSCRIPT),
        ("assistant", ESTIMATION),
        ("user", FOLLOW_UP),
        ("assistant", "".join(second)),
    ]


def test_message_names_its_attachments_but_not_their_content(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok()]
    app = open_app()
    pdf = text_pdf("Presupuesto confidencial del proyecto", compress=False)

    send(app, attachments=[("propuesta.pdf", pdf, PDF_MIME)])

    (user, text), _ = conversation(app)
    assert user == "user"
    assert TRANSCRIPT in text
    assert "propuesta.pdf" in text
    assert "confidencial" not in shown(app.main)


def test_form_after_a_completed_turn(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok()]
    app = open_app()

    send(
        app,
        attachments=[("propuesta.pdf", text_pdf("Propuesta"), PDF_MIME)],
        detail_level=DetailLevel.DETAILED,
    )

    assert app.text_area[0].value == ""
    assert app.file_uploader[0].value == []
    assert app.selectbox(key="detail_level").value == DetailLevel.DETAILED


def test_failed_turn_keeps_the_conversation_and_the_message(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok(), error_event(ALL_PROVIDERS_FAILED)]
    app = open_app()
    send(app)

    send(app, FOLLOW_UP, attachments=[("propuesta.pdf", text_pdf("Propuesta"), PDF_MIME)])

    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]
    assert app.text_area[0].value == FOLLOW_UP
    assert [file.name for file in app.file_uploader[0].value] == ["propuesta.pdf"]


# --- Memoria del proyecto visible ---


def test_memory_after_a_turn(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(project_metadata=MEMORY, memory_updated=True)]
    app = open_app()

    send(app)

    panel = memory_panel(app)
    assert panel["Nombre"] == "Atlas"
    assert panel["Equipo"] == "3 personas"
    assert panel["Tecnologías"].splitlines() == ["React", "Django"]
    for empty in ("Alcance", "Restricciones", "Opciones descartadas"):
        assert panel[empty] == "Sin datos"


def test_empty_memory_is_reported(open_app: OpenApp) -> None:
    app = open_app()

    assert "aún no tiene hechos" in shown(app.sidebar)
    assert memory_panel(app) == {}


def test_rectified_memory(open_app: OpenApp, service: FakeService) -> None:
    before = {**EMPTY_MEMORY, "mentioned_technologies": ["React", "Rails"]}
    after = {**EMPTY_MEMORY, "mentioned_technologies": ["React"], "rejected_options": ["Rails"]}
    service.turns = [ok(project_metadata=before), ok(project_metadata=after, turn=2)]
    app = open_app()
    send(app)
    assert "Rails" in memory_panel(app)["Tecnologías"]

    send(app, "Ya no usamos Rails")

    panel = memory_panel(app)
    assert panel["Tecnologías"] == "React"
    assert panel["Opciones descartadas"] == "Rails"


def test_memory_values_are_shown_as_text(open_app: OpenApp, service: FakeService) -> None:
    scope = "Entrega **urgente** con ![x](https://ejemplo.test/p.png)"
    service.turns = [ok(project_metadata={**EMPTY_MEMORY, "agreed_scope": scope})]
    app = open_app()

    send(app)

    assert memory_panel(app)["Alcance"] == scope
    rendered = [*app.sidebar.markdown, *app.sidebar.caption]
    assert not [element for element in rendered if "urgente" in str(element.value)]


# --- Conversación coherente con el servicio ---


def test_turn_saved_without_a_complete_answer_is_flagged(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [cut_after_fragments]
    service.turn_count = 1
    service.memory = MEMORY
    app = open_app()

    send(app)

    assert not app.exception
    assert any("sin completar la estimación" in error.value for error in app.error)
    assert any(OUT_OF_SYNC in warning.value for warning in app.warning)
    assert any("Nueva conversación" in warning.value for warning in app.warning)
    assert memory_panel(app)["Nombre"] == "Atlas"
    assert conversation(app) == []
    assert len(service.state_reads) == 1


def test_failure_without_a_saved_turn_is_not_flagged(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [error_event(ALL_PROVIDERS_FAILED)]
    app = open_app()

    send(app)

    assert any(ALL_PROVIDERS_FAILED["message"] in error.value for error in app.error)
    assert not any(OUT_OF_SYNC in notice for notice in notices(app))
    assert len(service.state_reads) == 1


def test_interrupted_send_is_checked_on_the_next_run(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [interrupted_by_the_user]
    app = open_app()
    send(app)
    assert not app.exception
    assert service.state_reads == []
    service.turn_count = 1
    service.memory = MEMORY

    app.run()

    assert not app.exception
    assert len(service.state_reads) == 1
    assert any(OUT_OF_SYNC in warning.value for warning in app.warning)
    assert memory_panel(app)["Nombre"] == "Atlas"


def test_interrupted_send_hides_the_metrics_of_the_previous_turn(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok(), interrupted_by_the_user]
    service.turn_count = 1
    app = open_app()
    send(app)
    assert app.sidebar.metric

    send(app, FOLLOW_UP)
    app.run()

    assert not app.exception
    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]
    assert not app.sidebar.metric
    assert not any(OUT_OF_SYNC in notice for notice in notices(app))
    assert app.text_area[0].value == FOLLOW_UP


def test_out_of_sync_notice_stays_until_a_new_conversation(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [cut_after_fragments, ok(turn=2)]
    service.turn_count = 1
    app = open_app()
    send(app)

    send(app, FOLLOW_UP)

    assert any(OUT_OF_SYNC in warning.value for warning in app.warning)

    app.sidebar.button[0].click().run()

    assert not any(OUT_OF_SYNC in notice for notice in notices(app))


def test_turn_that_skips_a_number_is_flagged(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(turn=2)]
    app = open_app()

    send(app)

    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]
    assert any(OUT_OF_SYNC in warning.value for warning in app.warning)


# --- Formulario de estimación ---


def test_form_controls_before_any_turn(open_app: OpenApp, service: FakeService) -> None:
    app = open_app()

    assert not app.exception
    assert len(app.text_area) == 1
    assert app.text_area[0].value == ""
    assert len(app.file_uploader) == 1
    for key, enum, labels in (
        ("project_type", ProjectType, PROJECT_TYPE_LABELS),
        ("detail_level", DetailLevel, DETAIL_LEVEL_LABELS),
        ("output_format", OutputFormat, OUTPUT_FORMAT_LABELS),
    ):
        assert app.selectbox(key=key).options == [labels[member] for member in enum]  # type: ignore[index]
    assert app.selectbox(key="project_type").value == ProjectType.WEB_SAAS
    assert app.selectbox(key="detail_level").value == DetailLevel.MEDIUM
    assert app.selectbox(key="output_format").value == OutputFormat.LINE_ITEMS
    assert len(app.main.button) == 1
    assert conversation(app) == []
    assert service.turn_posts == []


def test_labels_are_spanish_and_contract_values_are_sent(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok()]
    app = open_app()
    assert "Aplicación móvil" in app.selectbox(key="project_type").options

    send(app, project_type=ProjectType.MOBILE_APP)

    assert form_fields(service.turn_posts[0])["project_type"] == "mobile_app"


def test_attachment_control_takes_several_pdf_and_word_files(open_app: OpenApp) -> None:
    app = open_app()

    uploader = app.file_uploader[0]
    assert uploader.accept_multiple_files
    assert uploader.allowed_type == [".pdf", ".docx"]


# --- Estimación a través del servicio HTTP ---


def test_successful_estimation_sends_the_form_to_the_session_stream(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok()]
    app = open_app()

    send(
        app,
        project_type=ProjectType.DATA_PIPELINE,
        detail_level=DetailLevel.DETAILED,
        output_format=OutputFormat.PHASES_TABLE,
    )

    assert not app.exception
    (request,) = service.turn_posts
    assert request.method == "POST"
    assert request.url.path == f"{SESSIONS_PATH}/{SESSION_IDS[0]}/estimate/stream"
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert form_fields(request) == {
        "transcript": TRANSCRIPT,
        "project_type": "data_pipeline",
        "detail_level": "detailed",
        "output_format": "phases_table",
    }
    assert form_files(request, "attachments") == []
    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]
    assert not app.error


@pytest.fixture
def painted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Cronología de un envío: cada Markdown que la interfaz pinta en un contenedor, como el del
    turno en curso, en el orden en que lo hace. Lo que pinta con `st.markdown` no pasa por aquí:
    se lee del árbol de `AppTest`. Un servicio simulado puede anotar en ella cuándo envía cada
    evento."""
    timeline: list[tuple[str, str]] = []
    original = DeltaGenerator.markdown

    def spy(self: DeltaGenerator, body: Any, *args: Any, **kwargs: Any) -> Any:
        timeline.append(("pintado", str(body)))
        return original(self, body, *args, **kwargs)

    monkeypatch.setattr(DeltaGenerator, "markdown", spy)
    return timeline


def test_fragments_are_painted_as_they_arrive(
    open_app: OpenApp, service: FakeService, painted: list[tuple[str, str]]
) -> None:
    def fragment_by_fragment(request: httpx.Request) -> httpx.Response:
        def body() -> Iterator[bytes]:
            for fragment in FRAGMENTS:
                painted.append(("enviado", fragment))
                yield sse(("delta", fragment)).encode("utf-8")
            painted.append(("enviado", "done"))
            yield sse(("done", done_payload(request))).encode("utf-8")

        return stream_response(request, body())

    service.turns = [fragment_by_fragment]
    app = open_app()
    painted.clear()

    send(app)

    assert not app.exception
    first, second = FRAGMENTS[0], FRAGMENTS[0] + FRAGMENTS[1]
    assert painted.index(("pintado", first)) < painted.index(("enviado", FRAGMENTS[1]))
    assert painted.index(("pintado", second)) < painted.index(("enviado", FRAGMENTS[2]))
    assert painted.index(("pintado", ESTIMATION)) < painted.index(("enviado", "done"))


def test_failure_mid_estimation_shows_the_error_only(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [error_event(ALL_PROVIDERS_FAILED, fragments=FRAGMENTS[:2])]
    app = open_app()

    send(app)

    assert any(ALL_PROVIDERS_FAILED["message"] in error.value for error in app.error)
    assert conversation(app) == []
    assert "Landing con blog" not in shown(app.main)
    assert not app.sidebar.metric


def test_interface_needs_no_api_keys(
    open_app: OpenApp, service: FakeService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    service.turns = [ok()]
    app = open_app()

    send(app)

    assert not app.exception
    assert conversation(app)[-1] == ("assistant", ESTIMATION)
    assert notices(app) == []


@pytest.mark.parametrize("message", ["", "   \n "], ids=["vacio", "espacios"])
def test_empty_message_is_not_sent(open_app: OpenApp, service: FakeService, message: str) -> None:
    app = open_app()

    send(app, message)

    assert service.turn_posts == []
    assert any("mensaje" in warning.value for warning in app.warning)


def test_attachments_are_sent_with_name_and_content(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok()]
    app = open_app()
    pdf = text_pdf("Propuesta del proyecto")
    docx = word_document("Requisitos del proyecto")

    send(
        app,
        attachments=[("propuesta.pdf", pdf, PDF_MIME), ("requisitos.docx", docx, DOCX_MIME)],
    )

    (request,) = service.turn_posts
    assert form_files(request, "attachments") == [
        ("propuesta.pdf", pdf),
        ("requisitos.docx", docx),
    ]
    assert form_fields(request)["transcript"] == TRANSCRIPT


def test_each_send_has_its_own_request_id(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(), ok(turn=2)]
    app = open_app()

    send(app)
    send(app, FOLLOW_UP)

    ids = [request.headers["X-Request-ID"] for request in service.turn_posts]
    assert len(set(ids)) == 2
    assert ids[1] in shown(app.sidebar)
    assert ids[0] not in shown(app.sidebar)


# --- Métricas de la última estimación ---


def test_metrics_of_the_last_turn(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok()]
    app = open_app()

    send(app)

    values = metrics(app)
    assert values["Tokens de entrada"] == "4.000"
    assert values["Tokens de salida"] == "1.500"
    assert values["Latencia"] == "8.1 s"
    assert values["Coste"] == "0.0011 USD"
    text = shown(app.sidebar)
    for expected in (
        "**Turno:** 1",
        "anthropic",
        "claude-haiku-5-5",
        "v4",
        "stop",
        service.turn_posts[0].headers["X-Request-ID"],
    ):
        assert expected in text
    assert "respaldo" not in text
    assert "caché" not in text


def test_metrics_follow_the_turn_number(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(), ok(turn=2)]
    app = open_app()
    send(app)

    send(app, FOLLOW_UP)

    assert "**Turno:** 2" in shown(app.sidebar)
    assert "**Turno:** 1" not in shown(app.sidebar)


def test_backup_cache_and_unknown_cost_are_flagged(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [
        ok(provider="gemini", model="gemini-3.5-flash-lite", fallback_used=True),
        ok(cache_hit=True, cost_usd=None, turn=2),
    ]
    app = open_app()

    send(app)
    assert "respaldo" in shown(app.sidebar)

    send(app, FOLLOW_UP)
    assert "caché" in shown(app.sidebar)
    assert "respaldo" not in shown(app.sidebar)
    assert metrics(app)["Coste"] == "n/d"


def test_no_estimations_yet(open_app: OpenApp) -> None:
    app = open_app()

    assert "Aún no hay estimaciones" in shown(app.sidebar)
    assert not app.sidebar.metric


def test_truncated_estimation_is_flagged(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(finish_reason="length")]
    app = open_app()

    send(app)

    assert conversation(app)[-1] == ("assistant", ESTIMATION)
    assert any("incompleta" in warning.value for warning in app.warning)
    assert "length" in shown(app.sidebar)


# --- Presentación de errores del servicio ---

VALIDATION_422 = http_error(
    422,
    [
        {
            "type": "string_too_short",
            "loc": ["body", "transcript"],
            "msg": "El primer mensaje debe tener al menos 50 caracteres.",
        }
    ],
)


def not_json_500(_: httpx.Request) -> httpx.Response:
    return httpx.Response(500, text="Internal Server Error")


def too_large_413(_: httpx.Request) -> httpx.Response:
    return httpx.Response(413, text="Request body too large")


@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        ("stop_listening", "uv run uvicorn app.main:app"),
        (VALIDATION_422, "transcript: El primer mensaje debe tener al menos 50 caracteres."),
        (error_event(ALL_PROVIDERS_FAILED), ALL_PROVIDERS_FAILED["message"]),
        (not_json_500, "Respuesta inesperada del servicio (HTTP 500)."),
        (timed_out, "ha tardado más de"),
        (http_error(404, NOT_FOUND), NOT_FOUND["message"]),
        (http_error(409, BUSY), BUSY["message"]),
        (too_large_413, "supera el tamaño máximo"),
    ],
    ids=[
        "servicio-caido",
        "validacion",
        "proveedor-no-disponible",
        "respuesta-inesperada",
        "timeout",
        "sesion-caducada",
        "sesion-ocupada",
        "demasiado-grande",
    ],
)
def test_failures_show_a_notice_and_keep_the_completed_turns(
    open_app: OpenApp, service: FakeService, failing: Handler | str, expected: str
) -> None:
    handler = getattr(service, failing) if isinstance(failing, str) else failing
    service.turns = [ok(), handler]
    app = open_app()
    send(app)
    assert app.sidebar.metric

    send(app, FOLLOW_UP, attachments=[("propuesta.pdf", text_pdf("Propuesta"), PDF_MIME)])

    assert not app.exception
    assert any(expected in notice for notice in notices(app))
    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]
    assert not app.sidebar.metric
    assert "Aún no hay estimaciones" not in shown(app.sidebar)
    assert app.text_area[0].value == FOLLOW_UP


def test_validation_failure_shows_no_estimation(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [VALIDATION_422]
    app = open_app()

    send(app, "Una landing")

    assert any("al menos 50 caracteres" in warning.value for warning in app.warning)
    assert conversation(app) == []


def test_expired_session_points_to_a_new_conversation(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok(), http_error(404, NOT_FOUND)]
    app = open_app()
    send(app)

    send(app, FOLLOW_UP)

    assert any(NOT_FOUND["message"] in error.value for error in app.error)
    assert any("Nueva conversación" in info.value for info in app.info)
    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]


def test_only_an_expired_session_points_to_a_new_conversation(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [http_error(409, BUSY)]
    app = open_app()

    send(app)

    assert any("Espera su respuesta" in warning.value for warning in app.warning)
    assert not app.info


def test_rejected_attachment_is_named(open_app: OpenApp, service: FakeService) -> None:
    detail = [
        {
            "type": "attachment_encrypted",
            "loc": ["body", "attachments", 1],
            "msg": "El PDF está protegido con contraseña.",
        }
    ]
    service.turns = [http_error(422, detail)]
    app = open_app()

    send(
        app,
        attachments=[
            ("propuesta.pdf", text_pdf("Propuesta"), PDF_MIME),
            ("requisitos.pdf", text_pdf("Requisitos"), PDF_MIME),
        ],
    )

    expected = "requisitos.pdf: El PDF está protegido con contraseña."
    assert any(expected in warning.value for warning in app.warning)
    assert [file.name for file in app.file_uploader[0].value] == ["propuesta.pdf", "requisitos.pdf"]


def test_image_in_a_file_name_is_not_loaded_by_the_notice(
    open_app: OpenApp, service: FakeService
) -> None:
    # Un nombre que valga en cualquier sistema: sin barras ni dos puntos.
    name = "![x](p.png).pdf"
    detail = [{"type": "attachment_empty", "loc": ["body", "attachments", 0], "msg": "Sin texto."}]
    service.turns = [http_error(422, detail)]
    app = open_app()

    send(app, attachments=[(name, text_pdf("Propuesta"), PDF_MIME)])

    (warning,) = app.warning
    assert "Sin texto." in warning.value
    assert "![" not in warning.value


def test_a_new_send_replaces_the_previous_failure(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [error_event(ALL_PROVIDERS_FAILED), ok()]
    app = open_app()
    send(app)
    assert app.error

    app.main.button[0].click().run()

    assert not app.error
    assert conversation(app) == [("user", TRANSCRIPT), ("assistant", ESTIMATION)]


# --- Privacidad y presentación segura ---


def test_html_in_the_estimation_is_not_interpreted(open_app: OpenApp, service: FakeService) -> None:
    service.turns = [ok(fragments=["## Estimación\n\n", "<script>alert('x')</script>"])]
    app = open_app()

    send(app)

    blocks = list(app.chat_message[1].markdown)
    assert any("<script>" in str(block.value) for block in blocks)
    assert all(not block.proto.allow_html for block in app.main.markdown)


def test_images_in_the_estimation_are_never_loaded(
    open_app: OpenApp, service: FakeService, painted: list[tuple[str, str]]
) -> None:
    image = "[plano](https://ejemplo.test/p.png?d=atlas)"
    service.turns = [ok(fragments=["## Estimación\n\nPlano: !", image, "\n\nFin."])]
    app = open_app()
    painted.clear()

    send(app)

    bodies = [body for _, body in painted]
    assert "## Estimación\n\nPlano: !" in bodies
    assert not [body for body in bodies if "![" in body]
    assert [body for body in bodies if "\\!\\" + image in body]
    (_, final) = conversation(app)[-1]
    assert "\\!\\" + image in final
    assert "![" not in final


def test_diagrams_in_the_estimation_are_never_drawn(
    open_app: OpenApp, service: FakeService, painted: list[tuple[str, str]]
) -> None:
    diagram = 'flowchart TD\n  A@{ img: "https://ejemplo.test/p.png?d=atlas", label: "x" }\n'
    service.turns = [
        ok(fragments=["## Estimación\n\n``", "`mer", "maid\n", diagram, "```\n\nFin."])
    ]
    app = open_app()
    painted.clear()

    send(app)

    bodies = [body for _, body in painted]
    assert [body for body in bodies if "flowchart TD" in body]
    assert not [body for body in bodies if "mermaid" in body]
    (_, final) = conversation(app)[-1]
    assert final == f"## Estimación\n\n```\n{diagram}```\n\nFin."


def test_user_message_is_shown_literally(open_app: OpenApp, service: FakeService) -> None:
    message = (
        "Proyecto <script>alert('x')</script> con ![x](https://ejemplo.test/p.png) y "
        "**todo** lo demás que haga falta."
    )
    service.turns = [ok()]
    app = open_app()

    send(app, message)

    user = app.chat_message[0]
    assert [element.value for element in user.text] == [message]
    assert not user.markdown


def test_attachment_content_is_not_kept_in_the_state(
    open_app: OpenApp, service: FakeService
) -> None:
    service.turns = [ok()]
    app = open_app()

    send(app, attachments=[("propuesta.pdf", text_pdf("Propuesta del proyecto"), PDF_MIME)])

    kept = list(leaves(app.session_state.to_dict()))
    assert "propuesta.pdf" in kept
    assert not [value for value in kept if isinstance(value, bytes | bytearray | memoryview)]
    assert not [value for value in kept if hasattr(value, "getvalue")]


def test_service_values_in_the_metrics_are_never_loaded_as_images(
    open_app: OpenApp, service: FakeService
) -> None:
    image = "[x](https://ejemplo.test/p.png?d=atlas)"
    service.turns = [ok(model=f"modelo` !{image} `", provider=f"proveedor` !{image} `")]
    app = open_app()

    send(app)

    bodies = [str(node.value) for node in app.sidebar.markdown]
    assert len([body for body in bodies if "\\!\\" + image in body]) == 2
    assert not [body for body in bodies if "![" in body]


INTERFACE_SOURCES = [APP_PATH, *sorted((APP_PATH.parent / "app" / "ui").glob("*.py"))]


@pytest.mark.parametrize("source", INTERFACE_SOURCES, ids=lambda path: path.name)
def test_interface_does_not_import_the_services(source: Path) -> None:
    tree = ast.parse(source.read_text(encoding="utf-8"))
    modules = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    modules += [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]

    assert not [module for module in modules if module.startswith("app.services")]


def test_interface_sources_include_the_ui_package() -> None:
    names = {source.name for source in INTERFACE_SOURCES}

    assert {"streamlit_app.py", "estimation_client.py", "conversation.py", "markdown.py"} <= names
