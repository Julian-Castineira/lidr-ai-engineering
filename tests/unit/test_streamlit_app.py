"""Interfaz de estimación (streamlit_app.py) contra un servicio simulado: sin red ni API keys."""

import ast
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from app.config import Settings
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    EstimationClient,
)

APP_PATH = Path(__file__).resolve().parents[2] / "streamlit_app.py"
TRANSCRIPTION = (
    "Cliente: queremos una landing para captar alumnos, conectada a HubSpot, y un blog "
    "para publicar noticias dos veces al mes."
)
FRAGMENTS = ["## Estimación: Landing con blog\n\n", "| Fase | Semanas |\n", "| Diseño | 1 |"]
ESTIMATION = "".join(FRAGMENTS)

Handler = Callable[[httpx.Request], httpx.Response]
UseApp = Callable[..., tuple[AppTest, list[httpx.Request]]]


def done_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "estimation": ESTIMATION,
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "fallback_used": False,
        "cache_hit": False,
        "prompt_version": "v3",
        "usage": {"input_tokens": 4000, "output_tokens": 1500},
        "finish_reason": "stop",
        "latency_ms": 8123.0,
        "cost_usd": 0.0011,
    }
    return {**payload, **overrides}


def sse(*events: tuple[str, Any]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


def stream_response(request: httpx.Request, text: str) -> httpx.Response:
    return httpx.Response(
        200,
        headers={
            "content-type": "text/event-stream; charset=utf-8",
            "X-Request-ID": request.headers["X-Request-ID"],
        },
        content=text.encode("utf-8"),
    )


def ok(*, fragments: list[str] = FRAGMENTS, **done: Any) -> Handler:
    estimation = "".join(fragments)
    events = [
        *[("delta", f) for f in fragments],
        ("done", done_payload(estimation=estimation, **done)),
    ]
    return lambda request: stream_response(request, sse(*events))


@pytest.fixture
def use_app(monkeypatch: pytest.MonkeyPatch, settings_without_key: Settings) -> Iterator[UseApp]:
    """Arranca la interfaz con un cliente sobre `MockTransport` y una configuración sin claves."""
    build = EstimationClient.from_settings

    def start(*handlers: Handler) -> tuple[AppTest, list[httpx.Request]]:
        queue = list(handlers)
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return queue.pop(0)(request)

        monkeypatch.setattr("app.config.get_settings", lambda: settings_without_key)
        monkeypatch.setattr(
            EstimationClient,
            "from_settings",
            lambda s: build(s, transport=httpx.MockTransport(handler)),
        )
        app = AppTest.from_file(APP_PATH, default_timeout=10)
        app.run()
        return app, seen

    st.cache_resource.clear()
    yield start
    st.cache_resource.clear()


def submit(
    app: AppTest,
    transcription: str = TRANSCRIPTION,
    *,
    project_type: ProjectType | None = None,
    detail_level: DetailLevel | None = None,
    output_format: OutputFormat | None = None,
) -> AppTest:
    app.text_area(key="transcription").input(transcription)
    for key, value in (
        ("project_type", project_type),
        ("detail_level", detail_level),
        ("output_format", output_format),
    ):
        if value is not None:
            app.selectbox(key=key).set_value(value)
    return app.button[0].click().run()


def main_markdown(app: AppTest) -> str:
    return "\n".join(str(block.value) for block in app.main.markdown)


def sidebar_text(app: AppTest) -> str:
    parts = [element.value for element in app.sidebar.markdown]
    parts += [element.value for element in app.sidebar.caption]
    return "\n".join(str(part) for part in parts)


def metrics(app: AppTest) -> dict[str, str]:
    return {metric.label: str(metric.value) for metric in app.sidebar.metric}


def test_form_controls_before_any_estimation(use_app: UseApp) -> None:
    app, seen = use_app()

    assert not app.exception
    assert app.text_area(key="transcription").value == ""
    for key, enum, labels in (
        ("project_type", ProjectType, PROJECT_TYPE_LABELS),
        ("detail_level", DetailLevel, DETAIL_LEVEL_LABELS),
        ("output_format", OutputFormat, OUTPUT_FORMAT_LABELS),
    ):
        assert app.selectbox(key=key).options == [labels[member] for member in enum]  # type: ignore[index]
    assert app.selectbox(key="project_type").value == ProjectType.WEB_SAAS
    assert app.selectbox(key="detail_level").value == DetailLevel.MEDIUM
    assert app.selectbox(key="output_format").value == OutputFormat.LINE_ITEMS
    assert len(app.button) == 1
    assert "Aún no hay estimaciones" in sidebar_text(app)
    assert not app.sidebar.metric
    assert seen == []


def test_successful_estimation_sends_the_parameters_and_shows_metrics(use_app: UseApp) -> None:
    app, seen = use_app(ok())

    submit(
        app,
        project_type=ProjectType.DATA_PIPELINE,
        detail_level=DetailLevel.DETAILED,
        output_format=OutputFormat.PHASES_TABLE,
    )

    assert not app.exception
    (request,) = seen
    assert request.url.path == "/api/v1/estimate/stream"
    assert json.loads(request.content) == {
        "transcription": TRANSCRIPTION,
        "project_type": "data_pipeline",
        "detail_level": "detailed",
        "output_format": "phases_table",
    }
    assert "Estimación: Landing con blog" in main_markdown(app)
    values = metrics(app)
    assert values["Tokens de entrada"] == "4.000"
    assert values["Tokens de salida"] == "1.500"
    assert values["Latencia"] == "8.1 s"
    assert values["Coste"] == "0.0011 USD"
    text = sidebar_text(app)
    for expected in (
        "anthropic",
        "claude-haiku-5-5",
        "v3",
        "stop",
        request.headers["X-Request-ID"],
    ):
        assert expected in text
    assert "respaldo" not in text
    assert "caché" not in text
    assert not app.error


def test_backup_cache_and_unknown_cost_are_flagged(use_app: UseApp) -> None:
    app, _ = use_app(
        ok(provider="gemini", model="gemini-3.5-flash-lite", fallback_used=True),
        ok(cache_hit=True, cost_usd=None),
    )

    submit(app)
    assert "respaldo" in sidebar_text(app)

    submit(app)
    assert "caché" in sidebar_text(app)
    assert metrics(app)["Coste"] == "n/d"


def test_truncated_estimation_is_flagged(use_app: UseApp) -> None:
    app, _ = use_app(ok(finish_reason="length"))

    submit(app)

    assert any("incompleta" in warning.value for warning in app.warning)
    assert "length" in sidebar_text(app)


@pytest.mark.parametrize("transcription", ["", "   \n "], ids=["vacia", "espacios"])
def test_empty_transcription_is_not_sent(use_app: UseApp, transcription: str) -> None:
    app, seen = use_app()

    submit(app, transcription)

    assert seen == []
    assert any("transcripción" in warning.value for warning in app.warning)


def failing_mid_stream(request: httpx.Request) -> httpx.Response:
    error = {
        "error_type": "connection",
        "message": "No se ha podido conectar con el proveedor de IA.",
    }
    return stream_response(request, sse(("delta", FRAGMENTS[0]), ("error", error)))


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Connection refused", request=request)


def validation_422(_: httpx.Request) -> httpx.Response:
    detail = [{"type": "string_too_short", "loc": ["body", "transcription"], "msg": "Muy corta."}]
    return httpx.Response(422, json={"detail": detail})


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (failing_mid_stream, "No se ha podido conectar con el proveedor de IA."),
        (unreachable, "uv run uvicorn app.main:app"),
        (validation_422, "transcription: Muy corta."),
    ],
    ids=["error-a-mitad", "servicio-caido", "validacion"],
)
def test_failures_replace_the_previous_estimation(
    use_app: UseApp, handler: Handler, expected: str
) -> None:
    app, _ = use_app(ok(), handler)
    submit(app)
    assert "Estimación: Landing con blog" in main_markdown(app)

    submit(app)

    shown = [element.value for element in [*app.error, *app.warning]]
    assert any(expected in str(value) for value in shown)
    assert "Estimación: Landing con blog" not in main_markdown(app)
    assert not app.sidebar.metric


def test_each_submission_has_its_own_request_id(use_app: UseApp) -> None:
    app, seen = use_app(ok(), ok())

    submit(app)
    submit(app)

    ids = [request.headers["X-Request-ID"] for request in seen]
    assert len(set(ids)) == 2
    assert ids[1] in sidebar_text(app)


def test_html_in_the_estimation_is_not_interpreted(use_app: UseApp) -> None:
    app, _ = use_app(ok(fragments=["## Estimación\n\n", "<script>alert('x')</script>"]))

    submit(app)

    blocks = list(app.main.markdown)
    assert any("<script>" in str(block.value) for block in blocks)
    assert all(not block.proto.allow_html for block in blocks)


def test_interface_does_not_import_the_services() -> None:
    tree = ast.parse(APP_PATH.read_text(encoding="utf-8"))
    modules = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    modules += [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]

    assert not [module for module in modules if module.startswith("app.services")]
