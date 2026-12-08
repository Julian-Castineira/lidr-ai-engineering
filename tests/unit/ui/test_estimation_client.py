"""Cliente HTTP de la interfaz contra un servicio simulado con `httpx.MockTransport`."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from app.schemas.estimation import DetailLevel, EstimationRequest, OutputFormat, ProjectType
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    STREAM_PATH,
    EstimationClient,
    EstimationFailure,
    EstimationSuccess,
)

BASE_URL = "http://servicio.test:8000"
REQUEST = EstimationRequest(
    transcription="Cliente: necesitamos una landing con formulario conectado a HubSpot y un blog.",
    project_type=ProjectType.DATA_PIPELINE,
    detail_level=DetailLevel.DETAILED,
    output_format=OutputFormat.PHASES_TABLE,
)
FRAGMENTS = ["## Estimación: Landing\n\n", '| Fase | "Semanas" |', "\n| Diseño | 1 |"]


def done_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "estimation": "".join(FRAGMENTS),
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "fallback_used": False,
        "cache_hit": False,
        "prompt_version": "v3",
        "usage": {"input_tokens": 4000, "output_tokens": 1500},
        "finish_reason": "stop",
        "latency_ms": 812.5,
        "cost_usd": 0.0011,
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


def run(client: EstimationClient, request_id: str = "rid-1") -> tuple[list[str], Any]:
    stream = client.stream_estimate(REQUEST, request_id=request_id)
    fragments = list(stream)
    return fragments, stream.outcome


def test_request_body_header_and_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return sse_response(ok_stream(), request_id=request.headers["X-Request-ID"])

    run(make_client(handler), request_id="form-42")

    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == f"{BASE_URL}{STREAM_PATH}"
    assert request.headers["X-Request-ID"] == "form-42"
    assert json.loads(request.content) == {
        "transcription": REQUEST.transcription,
        "project_type": "data_pipeline",
        "detail_level": "detailed",
        "output_format": "phases_table",
    }


def test_stream_yields_fragments_and_success() -> None:
    fragments, outcome = run(make_client(lambda _: sse_response(ok_stream(), request_id="srv-9")))

    assert fragments == FRAGMENTS
    assert isinstance(outcome, EstimationSuccess)
    assert outcome.request_id == "srv-9"
    assert outcome.response.estimation == "".join(FRAGMENTS)
    assert outcome.response.prompt_version == "v3"
    assert outcome.response.usage.total_tokens == 5500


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
    ],
    ids=["sin-evento-final", "evento-desconocido", "done-invalido"],
)
def test_malformed_streams_are_unexpected(text: str) -> None:
    _, outcome = run(make_client(lambda _: sse_response(text)))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unexpected"


def test_validation_422_lists_messages_with_fields() -> None:
    detail = [
        {"type": "string_too_short", "loc": ["body", "transcription"], "msg": "Muy corta."},
        {"type": "prompt_version", "loc": ["query", "prompt_version"], "msg": "No existe v9."},
    ]
    handler = lambda _: httpx.Response(422, json={"detail": detail})  # noqa: E731

    fragments, outcome = run(make_client(handler))

    assert fragments == []
    assert outcome == EstimationFailure(
        kind="validation", message="transcription: Muy corta.\nprompt_version: No existe v9."
    )


def test_error_object_with_message_is_a_service_failure() -> None:
    detail = {"error_type": "refusal", "message": "El modelo ha declinado."}
    handler = lambda _: httpx.Response(422, json={"detail": detail})  # noqa: E731

    _, outcome = run(make_client(handler))

    assert outcome == EstimationFailure(kind="service", message="El modelo ha declinado.")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(200, json={"estimation": "no es un stream"}),
    ],
    ids=["500-no-json", "200-sin-sse"],
)
def test_unexpected_responses_name_the_status(response: httpx.Response) -> None:
    _, outcome = run(make_client(lambda _: response))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unexpected"
    assert f"HTTP {response.status_code}" in outcome.message


def test_unreachable_service_explains_how_to_start_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    _, outcome = run(make_client(handler))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "unreachable"
    assert BASE_URL in outcome.message
    assert "uv run uvicorn app.main:app" in outcome.message


def test_read_timeout_names_the_seconds() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    _, outcome = run(make_client(handler, timeout_s=45))

    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "timeout"
    assert "45 s" in outcome.message


def test_total_deadline_is_enforced_while_reading() -> None:
    ticks: Iterator[float] = iter([0.0, 10.0, 70.0, 200.0, 300.0, 400.0, 500.0])

    fragments, outcome = run(
        make_client(lambda _: sse_response(ok_stream()), timeout_s=60, clock=lambda: next(ticks))
    )

    assert len(fragments) < len(FRAGMENTS)
    assert isinstance(outcome, EstimationFailure)
    assert outcome.kind == "timeout"
    assert "60 s" in outcome.message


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
