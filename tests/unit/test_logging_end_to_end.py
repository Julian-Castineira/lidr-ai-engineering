"""Salida real del registro en una estimación completa: JSON, correlación y sin contenido."""

import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app
from app.routers.estimations import get_llm_gateway
from app.services.llm_gateway import LLMGateway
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
