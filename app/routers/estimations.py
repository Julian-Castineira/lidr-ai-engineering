"""Endpoint de estimación. El prefijo /api/v1 se fija al incluir el router en main.py."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError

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
from app.services.estimation_service import estimate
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


def _check_max_length(transcription: str, settings: Settings) -> None:
    """422 con el mismo formato que la validación de FastAPI, sin devolver la entrada."""
    limit = settings.estimation_max_transcription_chars
    if len(transcription) > limit:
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


def _resolve_prompt_version(requested: str | None, settings: Settings, loader: PromptLoader) -> str:
    """Versión pedida en la query o, sin ella, la configurada (validada al arrancar).

    Una versión pedida que no existe es un 422 con el formato de la validación de FastAPI,
    antes de llamar al LLM. La configurada no se traduce: si fallara, sería un error interno.
    """
    if requested is None:
        return settings.estimation_prompt_version
    try:
        loader.check_version(ESTIMATION_USE_CASE, requested)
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
    return requested


def _http_error(error: QueryError) -> HTTPException:
    detail = ErrorDetail(error_type=error.error_type, message=ERROR_MESSAGES[error.error_type])
    return HTTPException(
        status_code=HTTP_STATUS_BY_ERROR[error.error_type], detail=detail.model_dump()
    )


@router.post(
    "/estimate",
    response_model=EstimationResponse,
    responses=ERROR_RESPONSES,
    summary="Estima un proyecto a partir de la transcripción de una reunión",
)
async def create_estimation(
    body: EstimationRequest,
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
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
) -> EstimationResponse:
    _check_max_length(body.transcription, settings)
    version = _resolve_prompt_version(prompt_version, settings, loader)
    outcome = await estimate(
        body, version=version, gateway=gateway, settings=settings, loader=loader
    )
    if isinstance(outcome, QueryError):
        raise _http_error(outcome)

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
