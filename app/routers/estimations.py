"""Endpoint de estimación. El prefijo /api/v1 se fija al incluir el router en main.py."""

from collections.abc import Iterable, Iterator
from contextlib import ExitStack, closing
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.config import Settings, get_settings
from app.prompts.loader import (
    ESTIMATION_USE_CASE,
    PromptLoader,
    UnknownPromptVersionError,
    get_prompt_loader,
)
from app.schemas.estimation import (
    ErrorDetail,
    ErrorResponse,
    EstimationRequest,
    EstimationResponse,
    TokenUsage,
)
from app.services.estimation_service import EstimationOutcome, estimate, stream_estimate
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ERROR_MESSAGES, ErrorType, QueryError

router = APIRouter(tags=["estimaciones"])

# Código HTTP por categoría de error. 502: falla el proveedor del que dependemos, no nosotros.
HTTP_STATUS_BY_ERROR: dict[ErrorType, int] = {
    "validation": 422,
    "refusal": 422,
    "rate_limit": 503,
    "configuration": 503,
    "timeout": 504,
    "authentication": 502,
    "permission": 502,
    "not_found": 502,
    "bad_request": 502,
    "server": 502,
    "connection": 502,
    "api": 502,
    "all_providers_failed": 503,
}


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorResponse, "description": description}
    for status, description in [
        (422, "Petición inválida o estimación declinada por el modelo."),
        (502, "Fallo del proveedor de IA."),
        (503, "Proveedor limitado, todos los proveedores caídos o servicio mal configurado."),
        (504, "Timeout del proveedor de IA."),
    ]
}


def get_llm_gateway(request: Request) -> LLMGateway:
    """Pasarela multiproveedor compartida, creada en el lifespan de la aplicación."""
    gateway: LLMGateway = request.app.state.llm_gateway
    return gateway


def validated_request(
    body: EstimationRequest, settings: Annotated[Settings, Depends(get_settings)]
) -> EstimationRequest:
    """Cuerpo validado, también contra el máximo configurado. Al ser una dependencia, el 422
    sale antes de abrir el stream; tiene el formato de la validación de FastAPI y no devuelve
    la entrada."""
    limit = settings.estimation_max_transcription_chars
    if len(body.transcription) > limit:
        raise RequestValidationError(
            [
                {
                    "type": "string_too_long",
                    "loc": ("body", "transcription"),
                    "msg": f"La transcripción supera el máximo de {limit} caracteres.",
                    "ctx": {"max_length": limit},
                }
            ]
        )
    return body


def resolved_prompt_version(
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
    prompt_version: Annotated[
        str | None,
        Query(
            description=(
                "Versión de las plantillas del prompt (por ejemplo, v3). Sin ella se usa "
                "ESTIMATION_PROMPT_VERSION. Una versión que no existe devuelve 422 con las "
                "disponibles."
            ),
        ),
    ] = None,
) -> str:
    """Versión pedida en la query o, sin ella, la configurada (validada al arrancar).

    Una versión pedida que no existe es un 422 con el formato de la validación de FastAPI,
    antes de llamar al LLM. La configurada no se traduce: si fallara, sería un error interno.
    """
    if prompt_version is None:
        return settings.estimation_prompt_version
    try:
        loader.check_version(ESTIMATION_USE_CASE, prompt_version)
    except UnknownPromptVersionError as exc:
        raise RequestValidationError(
            [
                {
                    "type": "prompt_version",
                    "loc": ("query", "prompt_version"),
                    "msg": str(exc),
                    "ctx": {"available": list(exc.available)},
                }
            ]
        ) from exc
    return prompt_version


def http_error(error: QueryError) -> HTTPException:
    """Error HTTP de un fallo del LLM: código por categoría y mensaje genérico."""
    return HTTPException(
        status_code=HTTP_STATUS_BY_ERROR[error.error_type],
        detail=error_detail(error).model_dump(),
    )


def error_detail(error: QueryError) -> ErrorDetail:
    """Cuerpo de un fallo del LLM, sin el mensaje literal del proveedor."""
    return ErrorDetail(error_type=error.error_type, message=ERROR_MESSAGES[error.error_type])


def to_response(outcome: EstimationOutcome) -> EstimationResponse:
    """Respuesta HTTP de una estimación obtenida, con sus métricas."""
    result = outcome.result
    return EstimationResponse(
        estimation=result.content,
        model=result.model,
        provider=result.provider,
        fallback_used=result.fallback_used,
        cache_hit=result.cache_hit,
        prompt_version=outcome.prompt_version,
        usage=TokenUsage(input_tokens=result.input_tokens, output_tokens=result.output_tokens),
        finish_reason=outcome.finish_reason,
        latency_ms=result.latency_ms,
        cost_usd=result.cost_usd,
    )


@router.post(
    "/estimate",
    response_model=EstimationResponse,
    responses=ERROR_RESPONSES,
    summary="Estima un proyecto a partir de la transcripción de una reunión",
)
async def create_estimation(
    body: Annotated[EstimationRequest, Depends(validated_request)],
    version: Annotated[str, Depends(resolved_prompt_version)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
) -> EstimationResponse:
    outcome = await estimate(
        body, version=version, gateway=gateway, settings=settings, loader=loader
    )
    if isinstance(outcome, QueryError):
        raise http_error(outcome)
    return to_response(outcome)


def stream_closer() -> Iterator[ExitStack]:
    """Cierra al final de la petición lo que el endpoint en streaming registre.

    FastAPI itera el generador del endpoint en el threadpool y, si el cliente corta la
    conexión, lo abandona sin cerrarlo: el cierre quedaría en manos del recolector de basura.
    La salida de esta dependencia se ejecuta después de que termine el stream, tanto si acaba
    bien como si se corta, así que el cierre es determinista.
    """
    with ExitStack() as stack:
        yield stack


@router.post(
    "/estimate/stream",
    response_class=EventSourceResponse,
    responses={422: {"description": "Petición inválida (antes de abrir el stream)."}},
    summary="Estima un proyecto en streaming (Server-Sent Events)",
    description=(
        "Mismo cuerpo, validación y `prompt_version` que `POST /api/v1/estimate`. Emite un "
        "evento `delta` por fragmento de texto (JSON) y termina con `done` (la misma respuesta "
        "que `POST /api/v1/estimate`) o con `error` (`error_type` y `message`). Los errores de "
        "validación son un 422 antes de abrir el stream."
    ),
)
def stream_estimation(
    body: Annotated[EstimationRequest, Depends(validated_request)],
    version: Annotated[str, Depends(resolved_prompt_version)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
    closer: Annotated[ExitStack, Depends(stream_closer)],
) -> Iterable[ServerSentEvent]:
    # Función síncrona: FastAPI la ejecuta en el threadpool y la pasarela itera sin bloquear.
    stream = stream_estimate(
        body, version=version, gateway=gateway, settings=settings, loader=loader
    )
    # Si el cliente corta, el cierre abandona la llamada al proveedor y registra la cancelación.
    fragments = closer.enter_context(closing(iter(stream)))
    for fragment in fragments:
        yield ServerSentEvent(event="delta", data=fragment)
    outcome = stream.outcome
    if isinstance(outcome, EstimationOutcome):
        yield ServerSentEvent(event="done", data=to_response(outcome))
    else:
        error = outcome or QueryError(error="El stream terminó sin resultado.", error_type="api")
        yield ServerSentEvent(event="error", data=error_detail(error))
