"""Estimación de proyectos con arquitectura CAG: contexto precargado + una llamada al LLM.

El prompt se compone con las plantillas Jinja2 versionadas (`app/prompts/loader.py`) y la
consulta pasa por la pasarela multiproveedor (caché, reintentos y respaldo). `estimate`
devuelve la respuesta completa y `stream_estimate` la entrega por fragmentos; las dos usan el
mismo prompt y la misma clave de caché y registran las mismas métricas, nunca el contenido.
"""

from collections.abc import Generator
from dataclasses import dataclass
from typing import Literal

import structlog

from app.config import Settings, get_settings
from app.prompts.loader import PromptLoader, render_estimation_prompt
from app.schemas.estimation import EstimationRequest
from app.services.llm_gateway import GatewayStream, LLMGateway
from app.services.schemas import QueryError, QueryResult

logger = structlog.get_logger(__name__)

FinishReason = Literal["stop", "length", "other"]


@dataclass(frozen=True)
class EstimationOutcome:
    result: QueryResult
    finish_reason: FinishReason
    prompt_version: str


def to_finish_reason(stop_reason: str | None) -> FinishReason:
    """Motivo de finalización independiente del proveedor.

    Acepta los `stop_reason` de Anthropic (cliente nativo) y los ya normalizados por la
    pasarela (`stop`, `length`).
    """
    if stop_reason in ("end_turn", "stop_sequence", "stop"):
        return "stop"
    if stop_reason in ("max_tokens", "length"):
        return "length"
    return "other"


async def estimate(
    request: EstimationRequest,
    *,
    version: str,
    gateway: LLMGateway,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> EstimationOutcome | QueryError:
    """Renderiza las plantillas de `version` con los parámetros de la petición y consulta al LLM
    a través de la pasarela (con fallback), con system y user separados. Registra las métricas.

    Nunca registra la transcripción ni la estimación (pueden contener datos personales).
    Lanza `UnknownPromptVersionError` si `version` no existe: el router la valida antes.
    """
    settings = settings or get_settings()
    system, user = render_estimation_prompt(request, version, settings=settings, loader=loader)
    result = await gateway.acomplete([{"role": "user", "content": user}], system=system)
    return _complete(result, version=version, streaming=False)


class EstimationStream:
    """Fragmentos de una estimación en streaming. Al agotarse deja el resultado en `outcome`.

    La pasarela gestiona la caché, los reintentos y el respaldo antes del primer fragmento.
    Registra un único evento al terminar (o `estimation_cancelled` si se deja de consumir).
    """

    def __init__(self, inner: GatewayStream, *, version: str) -> None:
        self._inner = inner
        self._version = version
        self._outcome: EstimationOutcome | QueryError | None = None
        self._started = False

    @property
    def outcome(self) -> EstimationOutcome | QueryError | None:
        return self._outcome

    def __iter__(self) -> Generator[str, None, None]:
        if self._started:
            return
        self._started = True
        finished = False
        try:
            yield from self._inner
            finished = True
        finally:
            if not finished:
                # El cliente cortó la conexión: el stream del proveedor deja de consumirse.
                logger.info("estimation_cancelled", prompt_version=self._version, streaming=True)
        result = self._inner.result or QueryError(
            error="El stream terminó sin resultado.", error_type="api"
        )
        self._outcome = _complete(result, version=self._version, streaming=True)


def stream_estimate(
    request: EstimationRequest,
    *,
    version: str,
    gateway: LLMGateway,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> EstimationStream:
    """Como `estimate`, pero en streaming: mismo prompt y misma clave de caché."""
    settings = settings or get_settings()
    system, user = render_estimation_prompt(request, version, settings=settings, loader=loader)
    inner = gateway.stream([{"role": "user", "content": user}], system=system)
    return EstimationStream(inner, version=version)


def _complete(
    result: QueryResult | QueryError, *, version: str, streaming: bool
) -> EstimationOutcome | QueryError:
    """Registra el fin de una estimación y la traduce a su resultado."""
    if isinstance(result, QueryError):
        logger.warning(
            "estimation_failed",
            error_type=result.error_type,
            status_code=result.status_code,
            prompt_version=version,
            streaming=streaming,
        )
        return result

    finish_reason = to_finish_reason(result.stop_reason)
    logger.info(
        "estimation_completed",
        **_metrics(result),
        finish_reason=finish_reason,
        prompt_version=version,
        streaming=streaming,
    )
    return EstimationOutcome(result=result, finish_reason=finish_reason, prompt_version=version)


def _metrics(result: QueryResult) -> dict[str, object]:
    """Campos de métricas comunes a los eventos de estimación (nunca el contenido)."""
    return {
        "provider": result.provider,
        "model": result.model,
        "fallback_used": result.fallback_used,
        "cache_hit": result.cache_hit,
        "attempts": result.attempts,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": round(result.latency_ms, 1),
        "cost_usd": result.cost_usd,
        "stop_reason": result.stop_reason,
    }
