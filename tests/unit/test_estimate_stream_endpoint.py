"""POST /api/v1/estimate/stream con el LLM simulado: eventos SSE, errores, caché y registro."""

import json
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.logging_config import RequestIdMiddleware
from app.routers.estimations import get_llm_gateway
from app.routers.estimations import router as estimations_router
from app.schemas.estimation import EstimationRequest, EstimationResponse
from app.services.estimation_service import stream_estimate
from app.services.llm_gateway import LLMGateway
from tests.conftest import (
    ClosableLiteStream,
    FakeLiteLLM,
    LiteScript,
    LiteStream,
    make_litellm_error,
    make_model_response,
    make_stream_chunks,
)

TRANSCRIPTION = (
    "Cliente: necesitamos una landing para captar alumnos conectada a HubSpot y un blog "
    "para publicar noticias dos veces al mes. Contacto: Ana Pérez, ana@ejemplo.test."
)
FRAGMENTS = [
    "## Estimación: Landing\n\n",
    '| Tarea | Rol | "Horas" |',
    "\n| Diseño | diseño | 10 |",
]
PARAMS = {"project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}
PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
STREAM_URL = "/api/v1/estimate/stream"


@pytest.fixture(autouse=True)
def fresh_settings() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def build_client(settings: Settings, fake: FakeLiteLLM) -> TestClient:
    gateway = LLMGateway.from_settings(
        settings,
        completion=fake.completion,
        acompletion=fake.acompletion,
        sleep=fake.sleep,
        asleep=fake.asleep,
    )
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    app.include_router(estimations_router, prefix="/api/v1")
    app.dependency_overrides[get_llm_gateway] = lambda: gateway
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def body(**overrides: str) -> dict[str, str]:
    return {"transcription": TRANSCRIPTION, **PARAMS, **overrides}


def parse_events(text: str) -> list[tuple[str, Any]]:
    """Eventos SSE (`event`, `data` decodificado) en orden, sin comentarios de keep-alive."""
    events = []
    for block in text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if line and not line.startswith(":")
        )
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


def stream(client: TestClient, payload: dict[str, str] | None = None, **kwargs: Any) -> Any:
    return client.post(STREAM_URL, json=payload or body(), **kwargs)


def streaming(*fragments: str, **kwargs: Any) -> list[Any]:
    return make_stream_chunks(list(fragments), **kwargs)


def primary_only(*responses: LiteScript) -> FakeLiteLLM:
    return FakeLiteLLM({PRIMARY: list(responses)})


def test_fragments_are_streamed_and_done_has_the_full_response(settings: Settings) -> None:
    fake = primary_only(streaming(*FRAGMENTS, input_tokens=4_000, output_tokens=1_000))

    response = stream(build_client(settings, fake))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_events(response.text)
    assert [name for name, _ in events] == ["delta", "delta", "delta", "done"]
    assert [data for name, data in events if name == "delta"] == FRAGMENTS
    done = EstimationResponse.model_validate(events[-1][1])
    assert done.estimation == "".join(FRAGMENTS)
    assert done.prompt_version == "v3"
    assert done.provider == "anthropic"
    assert done.model == "claude-haiku-5-5"
    assert done.cache_hit is False
    assert done.usage.input_tokens == 4_000
    assert done.usage.output_tokens == 1_000
    assert done.cost_usd is not None
    assert done.finish_reason == "stop"
    # Mismo system y mismo mensaje de usuario que el endpoint sin streaming.
    (call,) = fake.calls
    assert call["stream"] is True
    assert TRANSCRIPTION in call["messages"][-1]["content"]


@pytest.mark.parametrize(
    ("payload", "params"),
    [
        (
            {
                "transcription": TRANSCRIPTION,
                "detail_level": "medium",
                "output_format": "line_items",
            },
            None,
        ),
        (body(transcription="x" * 60_001), None),
        (body(), {"prompt_version": "v99"}),
    ],
    ids=["sin-project_type", "demasiado-larga", "version-desconocida"],
)
def test_invalid_requests_are_422_before_the_stream(
    settings: Settings, payload: dict[str, str], params: dict[str, str] | None
) -> None:
    fake = primary_only()
    client = build_client(settings, fake)

    response = client.post(STREAM_URL, json=payload, params=params)
    plain = client.post("/api/v1/estimate", json=payload, params=params)

    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == plain.json()
    assert fake.calls == []


def test_all_providers_failing_before_text_is_a_single_error_event(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("503") for _ in range(3)],
            BACKUP: [make_litellm_error("503", provider="gemini") for _ in range(3)],
        }
    )

    events = parse_events(stream(build_client(settings, fake)).text)

    assert events == [
        (
            "error",
            {
                "error_type": "all_providers_failed",
                "message": "Ningún proveedor de IA está disponible. Inténtalo más tarde.",
            },
        )
    ]


def test_failure_mid_stream_ends_with_an_error_event(settings: Settings) -> None:
    broken = LiteStream(
        streaming(*FRAGMENTS[:2], input_tokens=None)[:2], error=make_litellm_error("connection")
    )
    fake = primary_only(broken)

    response = stream(build_client(settings, fake))

    events = parse_events(response.text)
    assert [name for name, _ in events] == ["delta", "delta", "error"]
    assert events[-1][1]["error_type"] == "connection"
    assert "error connection del proveedor" not in response.text


def test_repeated_estimation_is_served_from_cache(settings: Settings) -> None:
    fake = primary_only(streaming(*FRAGMENTS))
    client = build_client(settings, fake)

    first = parse_events(stream(client).text)
    second = parse_events(stream(client).text)

    assert len(fake.calls) == 1
    done = EstimationResponse.model_validate(second[-1][1])
    assert done.cache_hit is True
    assert done.cost_usd == 0
    assert "".join(data for name, data in second if name == "delta") == "".join(FRAGMENTS)
    assert done.estimation == EstimationResponse.model_validate(first[-1][1]).estimation


def test_cache_is_shared_with_the_plain_endpoint(settings: Settings) -> None:
    fake = primary_only(make_model_response("".join(FRAGMENTS)))
    client = build_client(settings, fake)

    plain = client.post("/api/v1/estimate", json=body())
    events = parse_events(stream(client).text)

    assert plain.status_code == 200
    assert len(fake.calls) == 1
    assert EstimationResponse.model_validate(events[-1][1]).cache_hit is True


def test_completion_is_logged_once_without_content(settings: Settings) -> None:
    fake = primary_only(streaming(*FRAGMENTS))

    with capture_logs() as events:
        stream(build_client(settings, fake))

    estimation_events = [e for e in events if e["event"].startswith("estimation_")]
    assert [e["event"] for e in estimation_events] == ["estimation_completed"]
    (completed,) = estimation_events
    assert completed["streaming"] is True
    assert completed["prompt_version"] == "v3"
    for field in ("provider", "model", "input_tokens", "output_tokens", "cost_usd", "cache_hit"):
        assert field in completed
    logged = repr(events)
    assert "Ana Pérez" not in logged
    assert "Landing" not in logged


def test_failure_is_logged_once(settings: Settings) -> None:
    broken = LiteStream(
        streaming(FRAGMENTS[0], input_tokens=None)[:1], error=make_litellm_error("connection")
    )
    fake = primary_only(broken)

    with capture_logs() as events:
        stream(build_client(settings, fake))

    estimation_events = [e for e in events if e["event"].startswith("estimation_")]
    assert [e["event"] for e in estimation_events] == ["estimation_failed"]
    assert estimation_events[0]["error_type"] == "connection"
    assert estimation_events[0]["streaming"] is True


def test_request_id_reaches_the_events_logged_while_streaming(settings: Settings) -> None:
    fake = primary_only(streaming(*FRAGMENTS))

    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as events:
        response = stream(build_client(settings, fake), headers={"X-Request-ID": "form-1"})

    assert response.headers["X-Request-ID"] == "form-1"
    (completed,) = [e for e in events if e["event"] == "estimation_completed"]
    assert completed["request_id"] == "form-1"


def test_openapi_documents_the_stream_endpoint(settings: Settings) -> None:
    schema = build_client(settings, primary_only()).get("/openapi.json").json()

    operation = schema["paths"][STREAM_URL]["post"]
    assert [p["name"] for p in operation["parameters"]] == ["prompt_version"]
    request_ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert request_ref.endswith("/EstimationRequest")
    assert "text/event-stream" in operation["responses"]["200"]["content"]


def test_closing_the_stream_early_is_logged_as_cancelled(settings: Settings) -> None:
    fake = primary_only(streaming(*FRAGMENTS), streaming(*FRAGMENTS))
    gateway = LLMGateway.from_settings(settings, completion=fake.completion, sleep=fake.sleep)
    request = EstimationRequest(transcription=TRANSCRIPTION, **PARAMS)  # type: ignore[arg-type]

    with capture_logs() as events:
        fragments = iter(stream_estimate(request, version="v3", gateway=gateway, settings=settings))
        assert next(fragments) == FRAGMENTS[0]
        fragments.close()  # type: ignore[attr-defined]

    names = [e["event"] for e in events if e["event"].startswith("estimation_")]
    assert names == ["estimation_cancelled"]
    # No se guardó en la caché: la misma petición vuelve a llamar al proveedor.
    again = stream_estimate(request, version="v3", gateway=gateway, settings=settings)
    assert "".join(again) == "".join(FRAGMENTS)
    assert len(fake.calls) == 2


@pytest.mark.anyio
async def test_client_disconnect_cancels_the_provider_call(settings: Settings) -> None:
    """Corte real de la conexión (ASGI `http.disconnect`) tras el primer fragmento.

    FastAPI abandona el generador del endpoint sin cerrarlo; la dependencia `stream_closer`
    lo cierra al terminar la petición, así que el registro y el cierre no dependen del GC.
    """
    chunks = make_stream_chunks([f"parte {n} " for n in range(30)])
    provider = ClosableLiteStream(chunks, delay_s=0.05)
    app = build_client(settings, primary_only(provider)).app
    request_body = json.dumps(body()).encode("utf-8")
    first_delta = anyio.Event()
    request_sent = False

    async def receive() -> dict[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": request_body, "more_body": False}
        await first_delta.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body" and b"event: delta" in message.get("body", b""):
            first_delta.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": STREAM_URL,
        "raw_path": STREAM_URL.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"x-request-id", b"corte-1")],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }

    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as events:
        with anyio.fail_after(10):
            await app(scope, receive, send)  # type: ignore[arg-type]

    assert first_delta.is_set()
    assert provider.closed
    assert provider.consumed < len(chunks)
    names = [e["event"] for e in events]
    assert "estimation_cancelled" in names
    assert "estimation_completed" not in names
    assert "estimation_failed" not in names
    assert "llm_cache_store" not in names
    (cancelled,) = [e for e in events if e["event"] == "estimation_cancelled"]
    assert cancelled["request_id"] == "corte-1"
