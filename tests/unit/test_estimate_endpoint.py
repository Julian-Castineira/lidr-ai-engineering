"""POST /api/v1/estimate con el LLM simulado: contrato, errores, fallback y registro."""

from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.routers.estimations import get_llm_gateway
from app.routers.estimations import router as estimations_router
from app.services.llm_gateway import LLMGateway
from tests.conftest import FakeLiteLLM, LiteScript, make_litellm_error, make_model_response

TRANSCRIPTION = (
    "Cliente: necesitamos una landing para captar alumnos conectada a HubSpot y un blog "
    "para publicar noticias dos veces al mes. Contacto: Ana Pérez, ana@ejemplo.test."
)
ESTIMATION = "## Estimación: Landing\n\n| Tarea | Rol | Horas | Coste (EUR) |"
PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"


@pytest.fixture(autouse=True)
def fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def primary_only(*responses: LiteScript) -> FakeLiteLLM:
    return FakeLiteLLM({PRIMARY: list(responses)})


def build_client(settings: Settings, fake: FakeLiteLLM) -> TestClient:
    gateway = LLMGateway.from_settings(
        settings, completion=fake.completion, acompletion=fake.acompletion, asleep=fake.asleep
    )
    app = FastAPI()
    app.include_router(estimations_router, prefix="/api/v1")
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def post(client: TestClient, transcription: str = TRANSCRIPTION) -> dict[str, object]:
    response = client.post("/api/v1/estimate", json={"transcription": transcription})
    return {"status": response.status_code, "body": response.json()}


def test_successful_estimation(settings: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION, input_tokens=4_000, output_tokens=1_000))

    result = post(build_client(settings, fake))

    assert result["status"] == 200
    body = result["body"]
    assert isinstance(body, dict)
    assert body["estimation"] == ESTIMATION
    assert body["model"] == "claude-haiku-5-5"
    assert body["provider"] == "anthropic"
    assert body["fallback_used"] is False
    assert body["cache_hit"] is False
    assert body["usage"] == {"input_tokens": 4_000, "output_tokens": 1_000, "total_tokens": 5_000}
    assert body["finish_reason"] == "stop"
    assert body["latency_ms"] >= 0
    assert body["cost_usd"] == pytest.approx(0.0009)
    assert body["created_at"].endswith("Z")


def test_llm_receives_context_and_transcription(settings: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION))

    post(build_client(settings, fake))

    system, user = fake.calls[0]["messages"]
    assert system["role"] == "system"
    assert "estimador experto" in system["content"]
    assert "### Ejemplo 5" in system["content"]
    assert TRANSCRIPTION not in system["content"]
    assert user["role"] == "user"
    assert f"<transcripcion>\n{TRANSCRIPTION}\n</transcripcion>" in user["content"]


def test_model_without_price_returns_null_cost(settings: Settings) -> None:
    # Sin precio ni el modelo devuelto ni el configurado (que es el de reserva del cálculo).
    unpriced = settings.model_copy(update={"model": "modelo-sin-precio"})
    fake = FakeLiteLLM(
        {
            "anthropic/modelo-sin-precio": [
                make_model_response(ESTIMATION, model="modelo-sin-precio")
            ]
        }
    )

    result = post(build_client(unpriced, fake))

    assert result["status"] == 200
    assert result["body"]["cost_usd"] is None  # type: ignore[index]


@pytest.mark.parametrize(
    ("stop_reason", "finish_reason"),
    [("stop", "stop"), ("length", "length"), ("tool_calls", "other")],
)
def test_finish_reason_is_normalized(
    settings: Settings, stop_reason: str, finish_reason: str
) -> None:
    fake = primary_only(make_model_response(ESTIMATION, finish_reason=stop_reason))

    result = post(build_client(settings, fake))

    assert result["status"] == 200
    assert result["body"]["finish_reason"] == finish_reason  # type: ignore[index]


def test_truncation_is_logged(settings: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION, finish_reason="length"))

    with capture_logs() as events:
        post(build_client(settings, fake))

    assert "llm_response_truncated" in [event["event"] for event in events]


@pytest.mark.parametrize(
    "body",
    [
        {"transcription": "demasiado corta"},
        {"transcription": " " * 100},
        {"transcription": "a" * 60_001},
        {},
        {"transcription": TRANSCRIPTION, "model": "otro"},
    ],
)
def test_invalid_requests_do_not_call_the_llm(settings: Settings, body: dict[str, str]) -> None:
    fake = FakeLiteLLM()
    client = build_client(settings, fake)

    response = client.post("/api/v1/estimate", json=body)

    assert response.status_code == 422
    assert fake.calls == []


def test_max_length_comes_from_injected_settings(settings: Settings) -> None:
    limited = settings.model_copy(update={"estimation_max_transcription_chars": 200})
    fake = primary_only(make_model_response(ESTIMATION))
    client = build_client(limited, fake)

    too_long = client.post("/api/v1/estimate", json={"transcription": "a" * 201})
    at_limit = client.post("/api/v1/estimate", json={"transcription": "a" * 200})

    assert too_long.status_code == 422
    error = too_long.json()["detail"][0]
    assert error["loc"] == ["body", "transcription"]
    assert "200" in error["msg"]
    # La respuesta de error no devuelve la transcripción.
    assert "a" * 201 not in too_long.text
    assert at_limit.status_code == 200
    assert len(fake.calls) == 1


def test_invalid_utf8_body_is_400(settings: Settings) -> None:
    fake = FakeLiteLLM()

    response = build_client(settings, fake).post(
        "/api/v1/estimate",
        content=b'{"transcription": "\xe9\xe9"}',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 400
    assert fake.calls == []


def test_non_json_body_is_rejected(settings: Settings) -> None:
    fake = FakeLiteLLM()

    response = build_client(settings, fake).post(
        "/api/v1/estimate", content=b"no es json", headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert fake.calls == []


@pytest.mark.parametrize(
    ("error", "status", "error_type"),
    [
        (make_litellm_error("401"), 502, "authentication"),
        (make_litellm_error("403"), 502, "permission"),
        (make_litellm_error("404"), 502, "not_found"),
        (make_litellm_error("400"), 502, "bad_request"),
        (make_litellm_error("429"), 503, "rate_limit"),
        (make_litellm_error("500"), 502, "server"),
        (make_litellm_error("529"), 502, "server"),
        (make_litellm_error("timeout"), 504, "timeout"),
        (make_litellm_error("connection"), 502, "connection"),
        (make_litellm_error("418"), 502, "api"),
    ],
)
def test_provider_errors_are_translated(
    settings: Settings, error: Exception, status: int, error_type: str
) -> None:
    # Un solo modelo y sin reintentos: el error del proveedor llega tal cual al endpoint.
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    result = post(build_client(single, primary_only(error)))

    assert result["status"] == status
    detail = result["body"]["detail"]  # type: ignore[index]
    assert detail["error_type"] == error_type
    assert detail["message"]
    # El mensaje es genérico: nunca el texto literal del proveedor.
    assert str(getattr(error, "message", error)) not in detail["message"]
    assert "error " not in detail["message"]


def test_refusal_is_422(settings: Settings) -> None:
    fake = primary_only(make_model_response(None, finish_reason="content_filter"))

    result = post(build_client(settings, fake))

    assert result["status"] == 422
    assert result["body"]["detail"]["error_type"] == "refusal"  # type: ignore[index]


def test_missing_key_is_503(settings_without_key: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION))

    result = post(build_client(settings_without_key, fake))

    assert result["status"] == 503
    assert result["body"]["detail"]["error_type"] == "configuration"  # type: ignore[index]
    assert fake.calls == []


def test_backup_serves_the_estimation(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [make_model_response(ESTIMATION, model="gemini-3.5-flash-lite")],
        }
    )

    result = post(build_client(settings, fake))

    assert result["status"] == 200
    body = result["body"]
    assert isinstance(body, dict)
    assert (body["provider"], body["model"]) == ("gemini", "gemini-3.5-flash-lite")
    assert body["fallback_used"] is True


def test_all_providers_failed_is_503(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("500")],
            BACKUP: [make_litellm_error("503", model="gemini-3.5-flash-lite", provider="gemini")],
        }
    )

    result = post(build_client(settings, fake))

    assert result["status"] == 503
    detail = result["body"]["detail"]  # type: ignore[index]
    assert detail["error_type"] == "all_providers_failed"
    assert "error 500" not in detail["message"]


def test_success_is_logged_without_transcription(settings: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION, input_tokens=4_000, output_tokens=1_000))

    with capture_logs() as events:
        post(build_client(settings, fake))

    (completed,) = [e for e in events if e["event"] == "estimation_completed"]
    assert completed["log_level"] == "info"
    assert completed["provider"] == "anthropic"
    assert completed["model"] == "claude-haiku-5-5"
    assert (completed["fallback_used"], completed["cache_hit"]) == (False, False)
    assert completed["attempts"] == 1
    assert (completed["input_tokens"], completed["output_tokens"]) == (4_000, 1_000)
    assert completed["latency_ms"] >= 0
    assert completed["cost_usd"] == pytest.approx(0.0009)
    assert completed["finish_reason"] == "stop"
    assert completed["prompt_version"] == "v2"
    logged = str(events)
    assert "Ana Pérez" not in logged
    assert "ana@ejemplo.test" not in logged
    assert ESTIMATION not in logged


def test_failure_is_logged_without_transcription(settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    fake = primary_only(make_litellm_error("429"))

    with capture_logs() as events:
        post(build_client(single, fake))

    (failed,) = [e for e in events if e["event"] == "estimation_failed"]
    assert (failed["log_level"], failed["error_type"]) == ("warning", "rate_limit")
    assert "Ana Pérez" not in str(events)


def test_rates_from_settings_reach_the_prompt(settings: Settings) -> None:
    custom = settings.model_copy(
        update={
            "estimation_hourly_rates": {**settings.estimation_hourly_rates, "QA": Decimal("40")}
        }
    )
    fake = primary_only(make_model_response(ESTIMATION))

    post(build_client(custom, fake))

    assert "- QA: 40,00 EUR/h" in fake.calls[0]["messages"][0]["content"]


def test_repeated_estimation_is_served_from_cache(settings: Settings) -> None:
    fake = primary_only(make_model_response(ESTIMATION, input_tokens=4_000, output_tokens=1_000))
    client = build_client(settings, fake)

    first = post(client)
    second = post(client)

    assert (first["status"], second["status"]) == (200, 200)
    first_body, second_body = first["body"], second["body"]
    assert isinstance(first_body, dict)
    assert isinstance(second_body, dict)
    assert first_body["cache_hit"] is False
    assert second_body["cache_hit"] is True
    assert second_body["estimation"] == ESTIMATION
    assert second_body["cost_usd"] == 0
    assert second_body["usage"]["total_tokens"] == 5_000
    assert len(fake.calls) == 1


def test_cache_can_be_disabled(settings: Settings) -> None:
    disabled = settings.model_copy(update={"cache_enabled": False})
    fake = primary_only(make_model_response(ESTIMATION), make_model_response(ESTIMATION))
    client = build_client(disabled, fake)

    post(client)
    second = post(client)

    assert second["body"]["cache_hit"] is False  # type: ignore[index]
    assert len(fake.calls) == 2
