"""Interfaz de chat (streamlit_app.py) con el LLM simulado: sin red ni API key real."""

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import streamlit as st
import structlog
from streamlit.testing.v1 import AppTest
from structlog.testing import capture_logs

from app.config import Settings
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ERROR_MESSAGES
from tests.conftest import (
    FAKE_KEY,
    FakeLiteLLM,
    LiteScript,
    LiteStream,
    make_litellm_error,
    make_stream_chunks,
)

APP_PATH = Path(__file__).resolve().parents[2] / "streamlit_app.py"
PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
TRANSCRIPTION = (
    "Cliente: queremos una landing para captar alumnos, conectada a HubSpot, y un blog "
    "para publicar noticias dos veces al mes."
)
ESTIMATION = "## Estimación: Landing con blog\n\nTabla de tareas y totales."
REVISED = "## Estimación: Landing sin blog\n\nTabla revisada."

UseApp = Callable[..., tuple[AppTest, FakeLiteLLM]]


def streamed(text: str, **kwargs: Any) -> list[Any]:
    """Chunks de un stream con el texto troceado palabra a palabra."""
    return make_stream_chunks(re.findall(r"\S+\s*|\s+", text), **kwargs)


@pytest.fixture
def use_app(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> Iterator[UseApp]:
    """Arranca la app con una configuración y una pasarela sobre un LiteLLM simulado."""
    build = LLMGateway.from_settings

    def start(
        script: dict[str, list[LiteScript]] | None = None, *, app_settings: Settings | None = None
    ) -> tuple[AppTest, FakeLiteLLM]:
        fake = FakeLiteLLM(script or {})
        current = app_settings or settings
        monkeypatch.setattr("app.config.get_settings", lambda: current)
        monkeypatch.setattr(
            LLMGateway,
            "from_settings",
            lambda s: build(s, completion=fake.completion, sleep=fake.sleep),
        )
        app = AppTest.from_file(APP_PATH, default_timeout=10)
        app.run()
        return app, fake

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
    app, fake = use_app({PRIMARY: [streamed(ESTIMATION)]})

    send(app, TRANSCRIPTION)

    assert not app.exception
    assert messages(app) == [("user", TRANSCRIPTION), ("assistant", ESTIMATION)]
    assert fake.models_called() == [PRIMARY]
    assert fake.calls[0]["stream"] is True
    assert "<transcripcion>" in fake.calls[0]["messages"][1]["content"]


def test_followup_keeps_the_history(use_app: UseApp) -> None:
    app, fake = use_app({PRIMARY: [streamed(ESTIMATION), streamed(REVISED)]})

    send(app, TRANSCRIPTION)
    send(app, "¿Y sin el blog?")

    assert messages(app) == [
        ("user", TRANSCRIPTION),
        ("assistant", ESTIMATION),
        ("user", "¿Y sin el blog?"),
        ("assistant", REVISED),
    ]
    sent = fake.calls[1]["messages"]
    assert [message["role"] for message in sent] == ["system", "user", "assistant", "user"]


def test_short_transcription_is_rejected_without_calling(use_app: UseApp) -> None:
    app, fake = use_app()

    send(app, "Demasiado corta")

    assert any("50 caracteres" in warning.value for warning in app.warning)
    assert messages(app) == []
    assert fake.calls == []


def test_turn_limit_is_enforced(use_app: UseApp, settings: Settings) -> None:
    limited = settings.model_copy(update={"chat_max_turns": 1})
    app, fake = use_app({PRIMARY: [streamed(ESTIMATION)]}, app_settings=limited)

    send(app, TRANSCRIPTION)
    send(app, "¿Y sin el blog?")

    assert any("nueva estimación" in warning.value for warning in app.warning)
    assert len(fake.calls) == 1
    assert len(messages(app)) == 2


def test_provider_error_shows_generic_message(use_app: UseApp, settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    app, _ = use_app({PRIMARY: [make_litellm_error("429")]}, app_settings=single)

    send(app, TRANSCRIPTION)

    assert [error.value for error in app.error] == [ERROR_MESSAGES["rate_limit"]]
    app.run()
    assert messages(app) == []


def test_failure_mid_stream_does_not_store_the_turn(use_app: UseApp) -> None:
    partial = LiteStream(streamed("## Estim")[:1], error=make_litellm_error("connection"))
    app, fake = use_app({PRIMARY: [partial], BACKUP: [streamed(ESTIMATION)]})

    send(app, TRANSCRIPTION)

    assert [error.value for error in app.error] == [ERROR_MESSAGES["connection"]]
    assert fake.models_called() == [PRIMARY]  # tras el primer fragmento no hay fallback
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
    app, _ = use_app({PRIMARY: [streamed(ESTIMATION, input_tokens=4_000, output_tokens=1_500)]})

    send(app, TRANSCRIPTION)

    metrics = {metric.label: metric.value for metric in app.sidebar.metric}
    assert metrics["Tokens de entrada"] == "4.000"
    assert metrics["Tokens de salida"] == "1.500"
    assert metrics["Coste"].endswith("USD")
    assert metrics["Latencia"].endswith(" s")
    text = sidebar_text(app)
    assert "anthropic" in text
    assert "claude-haiku-5-5" in text
    assert "stop" in text
    assert "respaldo" not in text
    assert "Aún no hay llamadas" not in text


def test_sidebar_shows_the_backup_provider(use_app: UseApp) -> None:
    app, fake = use_app(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [streamed(ESTIMATION, model="gemini-3.5-flash-lite")],
        }
    )

    send(app, TRANSCRIPTION)

    assert fake.models_called() == [PRIMARY, BACKUP]
    assert messages(app)[1] == ("assistant", ESTIMATION)
    text = sidebar_text(app)
    assert "gemini" in text
    assert "gemini-3.5-flash-lite" in text
    assert "respaldo" in text


def test_truncated_response_is_flagged(use_app: UseApp) -> None:
    app, _ = use_app({PRIMARY: [streamed(ESTIMATION, finish_reason="length")]})

    send(app, TRANSCRIPTION)

    assert any("incompleta" in warning.value for warning in app.warning)
    assert "length" in sidebar_text(app)


def test_new_estimation_clears_history_and_metrics(use_app: UseApp) -> None:
    app, _ = use_app({PRIMARY: [streamed(ESTIMATION)]})
    send(app, TRANSCRIPTION)

    app.sidebar.button[0].click().run()

    assert messages(app) == []
    assert "Aún no hay llamadas" in sidebar_text(app)


def test_missing_api_key_warns_and_does_not_call(
    use_app: UseApp, settings_without_key: Settings
) -> None:
    app, fake = use_app(app_settings=settings_without_key)

    assert any("ANTHROPIC_API_KEY" in warning.value for warning in app.warning)
    send(app, TRANSCRIPTION)

    assert fake.calls == []
    assert all(role != "assistant" for role, _ in messages(app))


def test_missing_key_of_a_gemini_primary(use_app: UseApp) -> None:
    gemini_primary = Settings(  # type: ignore[call-arg]
        _env_file=None,
        ANTHROPIC_API_KEY=FAKE_KEY,
        LLM_PROVIDER="gemini",
        LLM_MODEL="gemini-3.5-flash-lite",
    )
    app, fake = use_app(app_settings=gemini_primary)

    assert any("GEMINI_API_KEY" in warning.value for warning in app.warning)
    send(app, TRANSCRIPTION)

    assert fake.calls == []


def test_html_in_messages_is_not_interpreted(use_app: UseApp) -> None:
    answer = "## Estimación\n\n<script>alert('x')</script>"
    app, _ = use_app({PRIMARY: [streamed(answer)]})

    send(app, TRANSCRIPTION)

    blocks = [block for message in app.chat_message for block in message.markdown]
    assert blocks
    assert all(not block.proto.allow_html for block in blocks)
    assert "<script>" in messages(app)[1][1]  # se muestra como texto, no como HTML


def test_repeated_transcription_is_served_from_cache(use_app: UseApp) -> None:
    app, fake = use_app({PRIMARY: [streamed(ESTIMATION)]})
    send(app, TRANSCRIPTION)
    app.sidebar.button[0].click().run()  # Nueva estimación

    send(app, TRANSCRIPTION)

    assert fake.models_called() == [PRIMARY]
    assert messages(app) == [("user", TRANSCRIPTION), ("assistant", ESTIMATION)]
    assert "caché" in sidebar_text(app)
    metrics = {metric.label: metric.value for metric in app.sidebar.metric}
    assert metrics["Coste"] == "0.0000 USD"


def test_fresh_answer_does_not_claim_cache(use_app: UseApp) -> None:
    app, _ = use_app({PRIMARY: [streamed(ESTIMATION)]})

    send(app, TRANSCRIPTION)

    assert "caché" not in sidebar_text(app)


def test_each_turn_has_its_own_request_id(use_app: UseApp) -> None:
    app, _ = use_app({PRIMARY: [streamed(ESTIMATION), streamed(REVISED)]})

    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as first:
        send(app, TRANSCRIPTION)
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as second:
        send(app, "¿Y sin el blog?")

    def turn_ids(events: list[dict[str, object]]) -> set[object]:
        relevant = [
            e for e in events if e["event"] in {"llm_call_completed", "estimation_chat_completed"}
        ]
        assert len(relevant) == 2
        return {event.get("request_id") for event in relevant}

    first_ids, second_ids = turn_ids(first), turn_ids(second)
    assert len(first_ids) == 1 and None not in first_ids
    assert len(second_ids) == 1 and None not in second_ids
    assert first_ids != second_ids
