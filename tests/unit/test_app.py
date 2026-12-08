"""Aplicación completa: arranque, /health, OpenAPI y configuración del registro."""

import logging
from collections.abc import Callable, Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import __version__
from app.config import Settings, get_settings
from app.main import SDK_LOGGERS, app
from app.routers.estimations import get_llm_gateway
from app.services.llm_gateway import LLMGateway
from tests.conftest import FAKE_GEMINI_KEY, FAKE_KEY, FakeLiteLLM, make_model_response

ESTIMATION_PARAMS = {
    "project_type": "web_saas",
    "detail_level": "medium",
    "output_format": "line_items",
}
TRANSCRIPTION = "Cliente: queremos una landing con formulario conectado al CRM y un blog sencillo."


def make_settings(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


@pytest.fixture
def use_settings() -> Iterator[Callable[[Callable[[], Settings]], None]]:
    def apply(factory: Callable[[], Settings]) -> None:
        app.dependency_overrides[get_settings] = factory

    yield apply
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def use_fake_gateway(settings: Settings, fake: FakeLiteLLM) -> None:
    gateway = LLMGateway.from_settings(
        settings, completion=fake.completion, acompletion=fake.acompletion
    )
    app.dependency_overrides[get_llm_gateway] = lambda: gateway


def test_health(use_settings: Callable[[Callable[[], Settings]], None]) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY, APP_ENV="test")
    fake = FakeLiteLLM()
    use_settings(lambda: settings)
    use_fake_gateway(settings, fake)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "version": __version__, "environment": "test"}
    assert fake.calls == []


def test_openapi_and_docs(use_settings: Callable[[Callable[[], Settings]], None]) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with TestClient(app) as client:
        schema = client.get("/openapi.json").json()
        docs = client.get("/docs")

    assert docs.status_code == 200
    assert schema["info"]["title"] == "Estimador CAG"
    assert schema["info"]["version"] == __version__
    assert schema["info"]["description"]
    assert set(schema["paths"]) == {"/api/v1/estimate", "/api/v1/estimate/stream", "/health"}
    operation = schema["paths"]["/api/v1/estimate"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "EstimationRequest"
    )
    assert {"200", "422", "502", "503", "504"} <= set(operation["responses"])
    response_schema = schema["components"]["schemas"]["EstimationResponse"]
    assert {"fallback_used", "cache_hit"} <= set(response_schema["properties"])


def test_startup_fails_without_api_key(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings())

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"), TestClient(app):
        pass


def test_startup_with_gemini_as_primary_requires_its_key(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY, LLM_PROVIDER="gemini", LLM_MODEL="gemini-3.5-flash-lite"
        )
    )

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"), TestClient(app):
        pass


# Los tests de este fichero usan caplog a propósito, y no structlog.testing.capture_logs:
# comprueban la salida real tras configurar el registro en el lifespan (structlog sobre
# logging estándar), no solo los eventos emitidos.
def test_startup_without_backup_key_warns_and_serves(
    use_settings: Callable[[Callable[[], Settings]], None], caplog: pytest.LogCaptureFixture
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with caplog.at_level(logging.WARNING), TestClient(app):
        gateway = app.state.llm_gateway
        assert [route.provider for route in gateway.routes] == ["anthropic"]

    assert "GEMINI_API_KEY" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_startup_builds_the_full_chain(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, GEMINI_API_KEY=FAKE_GEMINI_KEY))

    with TestClient(app):
        chain = [route.litellm_model for route in app.state.llm_gateway.routes]

    assert chain == ["anthropic/claude-haiku-5-5", "gemini/gemini-3.5-flash-lite"]


def test_startup_fails_with_invalid_configuration(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValidationError, match="LLM_PROVIDER"), TestClient(app):
        pass


def test_startup_fails_when_an_example_role_has_no_rate(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESTIMATION_HOURLY_RATES", '{"desarrollo": 60}')
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValueError, match="diseño"), TestClient(app):
        pass


def test_startup_fails_with_unknown_prompt_version(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESTIMATION_PROMPT_VERSION", "v99")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "ESTIMATION_PROMPT_VERSION" in message
    assert "v99" in message
    assert "v3" in message


def test_startup_error_does_not_reveal_secrets(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValidationError) as exc_info, TestClient(app):
        pass

    assert FAKE_KEY not in str(exc_info.value)


def test_log_level_warning_hides_info(
    use_settings: Callable[[Callable[[], Settings]], None], caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY, LOG_LEVEL="WARNING")
    use_settings(lambda: settings)
    use_fake_gateway(
        settings,
        FakeLiteLLM({"anthropic/claude-haiku-5-5": [make_model_response("## Estimación")]}),
    )

    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        response = client.post(
            "/api/v1/estimate", json={"transcription": TRANSCRIPTION, **ESTIMATION_PARAMS}
        )

    assert response.status_code == 200
    assert not any("estimation_completed" in record.getMessage() for record in caplog.records)


def test_debug_level_keeps_sdk_loggers_quiet(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    # A nivel DEBUG los SDK y LiteLLM registrarían el cuerpo de la petición (la transcripción).
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, LOG_LEVEL="DEBUG"))

    assert {"LiteLLM", "LiteLLM Router", "LiteLLM Proxy"} <= set(SDK_LOGGERS)
    with TestClient(app):
        assert logging.getLogger("app").getEffectiveLevel() == logging.DEBUG
        for name in SDK_LOGGERS:
            assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
