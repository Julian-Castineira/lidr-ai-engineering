"""Interfaz de chat (streamlit_app.py) con el LLM simulado: sin red ni API key real."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from app.config import Settings
from app.services import llm_service
from app.services.schemas import ERROR_MESSAGES
from tests.conftest import (
    FakeClient,
    StreamScript,
    make_connection_error,
    make_message,
    make_status_error,
)

APP_PATH = Path(__file__).resolve().parents[2] / "streamlit_app.py"
TRANSCRIPTION = (
    "Cliente: queremos una landing para captar alumnos, conectada a HubSpot, y un blog "
    "para publicar noticias dos veces al mes."
)
ESTIMATION = "## Estimación: Landing con blog\n\nTabla de tareas y totales."
REVISED = "## Estimación: Landing sin blog\n\nTabla revisada."

UseApp = Callable[..., tuple[AppTest, FakeClient]]


@pytest.fixture
def use_app(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[UseApp]:
    """Arranca la app con una configuración y un cliente falso con las respuestas dadas."""

    def start(
        *responses: object, app_settings: Settings | None = None
    ) -> tuple[AppTest, FakeClient]:
        client = FakeClient(*responses)  # type: ignore[arg-type]
        current = app_settings or settings
        monkeypatch.setattr("app.config.get_settings", lambda: current)
        monkeypatch.setattr(llm_service, "build_client", lambda _settings: client)
        app = AppTest.from_file(APP_PATH, default_timeout=10)
        app.run()
        return app, client

    st.cache_resource.clear()
    yield start
    st.cache_resource.clear()


def send(app: AppTest, text: str) -> AppTest:
    return app.chat_input[0].set_value(text).run()


def messages(app: AppTest) -> list[tuple[str, str]]:
    return [
        (message.name, "".join(block.value for block in message.markdown))
        for message in app.chat_message
    ]


def sidebar_text(app: AppTest) -> str:
    parts = [element.value for element in app.sidebar.markdown]
    parts += [element.value for element in app.sidebar.caption]
    parts += [element.value for element in app.sidebar.code]
    return "\n".join(str(part) for part in parts)


def test_first_estimation_is_streamed_and_kept(use_app: UseApp) -> None:
    app, client = use_app(StreamScript(make_message(ESTIMATION)))

    send(app, TRANSCRIPTION)

    assert not app.exception
    assert messages(app) == [("user", TRANSCRIPTION), ("assistant", ESTIMATION)]
    assert len(client.calls) == 1
    assert "<transcripcion>" in client.calls[0]["messages"][0]["content"]


def test_followup_keeps_the_history(use_app: UseApp) -> None:
    app, client = use_app(make_message(ESTIMATION), make_message(REVISED))

    send(app, TRANSCRIPTION)
    send(app, "¿Y sin el blog?")

    assert messages(app) == [
        ("user", TRANSCRIPTION),
        ("assistant", ESTIMATION),
        ("user", "¿Y sin el blog?"),
        ("assistant", REVISED),
    ]
    sent = client.calls[1]["messages"]
    assert [message["role"] for message in sent] == ["user", "assistant", "user"]


def test_short_transcription_is_rejected_without_calling(use_app: UseApp) -> None:
    app, client = use_app()

    send(app, "Demasiado corta")

    assert any("50 caracteres" in warning.value for warning in app.warning)
    assert messages(app) == []
    assert client.calls == []


def test_turn_limit_is_enforced(use_app: UseApp, settings: Settings) -> None:
    limited = settings.model_copy(update={"chat_max_turns": 1})
    app, client = use_app(make_message(ESTIMATION), app_settings=limited)

    send(app, TRANSCRIPTION)
    send(app, "¿Y sin el blog?")

    assert any("nueva estimación" in warning.value for warning in app.warning)
    assert len(client.calls) == 1
    assert len(messages(app)) == 2


def test_provider_error_shows_generic_message(use_app: UseApp) -> None:
    app, _ = use_app(make_status_error(429, "detalle interno del proveedor"))

    send(app, TRANSCRIPTION)

    assert [error.value for error in app.error] == [ERROR_MESSAGES["rate_limit"]]
    app.run()
    assert messages(app) == []


def test_failure_mid_stream_does_not_store_the_turn(use_app: UseApp) -> None:
    script = StreamScript(
        make_message(ESTIMATION), chunks=["## Estim"], error=make_connection_error()
    )
    app, _ = use_app(script)

    send(app, TRANSCRIPTION)

    assert [error.value for error in app.error] == [ERROR_MESSAGES["connection"]]
    app.run()  # siguiente interacción: el texto parcial ya no se pinta
    assert messages(app) == []


def test_sidebar_before_any_call(use_app: UseApp) -> None:
    app, _ = use_app()

    text = sidebar_text(app)
    assert "estimador experto" in text  # system prompt
    assert "Aún no hay llamadas" in text
    assert len(app.sidebar.expander) >= 2
    assert all(f"Ejemplo {index}" in text for index in range(1, 6))
    assert not app.sidebar.metric


def test_sidebar_shows_metrics_of_the_last_call(use_app: UseApp) -> None:
    message = make_message(ESTIMATION, input_tokens=4_000, output_tokens=1_500)
    app, _ = use_app(message)

    send(app, TRANSCRIPTION)

    metrics = {metric.label: metric.value for metric in app.sidebar.metric}
    assert metrics["Tokens de entrada"] == "4.000"
    assert metrics["Tokens de salida"] == "1.500"
    assert metrics["Coste"].endswith("USD")
    assert metrics["Latencia"].endswith(" s")
    text = sidebar_text(app)
    assert "claude-haiku-5-5" in text
    assert "stop" in text
    assert "Aún no hay llamadas" not in text


def test_truncated_response_is_flagged(use_app: UseApp) -> None:
    app, _ = use_app(make_message(ESTIMATION, stop_reason="max_tokens"))

    send(app, TRANSCRIPTION)

    assert any("incompleta" in warning.value for warning in app.warning)
    assert "length" in sidebar_text(app)


def test_new_estimation_clears_history_and_metrics(use_app: UseApp) -> None:
    app, _ = use_app(make_message(ESTIMATION))
    send(app, TRANSCRIPTION)

    app.sidebar.button[0].click().run()

    assert messages(app) == []
    assert "Aún no hay llamadas" in sidebar_text(app)


def test_missing_api_key_warns_and_does_not_call(
    use_app: UseApp, settings_without_key: Settings
) -> None:
    app, client = use_app(app_settings=settings_without_key)

    assert any("ANTHROPIC_API_KEY" in warning.value for warning in app.warning)
    send(app, TRANSCRIPTION)

    assert client.calls == []
    assert all(role != "assistant" for role, _ in messages(app))


def test_html_in_messages_is_not_interpreted(use_app: UseApp) -> None:
    answer = "## Estimación\n\n<script>alert('x')</script>"
    app, _ = use_app(make_message(answer))

    send(app, TRANSCRIPTION)

    blocks = [block for message in app.chat_message for block in message.markdown]
    assert blocks
    assert all(not block.proto.allow_html for block in blocks)
    assert "<script>" in messages(app)[1][1]  # se muestra como texto, no como HTML
