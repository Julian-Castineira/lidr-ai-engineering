"""Estimación de proyectos con arquitectura CAG: contexto precargado + una llamada al LLM.

El prompt se compone con las plantillas Jinja2 versionadas (`app/prompts/loader.py`) y la
consulta pasa por la pasarela multiproveedor (caché, reintentos y respaldo). `estimate`
devuelve la respuesta completa y `stream_estimate` la entrega por fragmentos; las dos usan el
mismo prompt y la misma clave de caché y registran las mismas métricas, nunca el contenido.
`query_estimation` y `stream_estimation` son esas dos formas de consultar con el prompt ya
compuesto, que es como las usan los turnos de una sesión.
"""

from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import Literal

import structlog

from app.config import Settings, get_settings
from app.prompts.loader import PromptLoader, render_estimation_prompt
from app.schemas.estimation import EstimationRequest
from app.services.llm_gateway import GatewayStream, LLMGateway
from app.services.schemas import ChatMessage, QueryError, QueryResult, result_metrics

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
    return await query_estimation(
        [{"role": "user", "content": user}], system=system, version=version, gateway=gateway
    )


async def query_estimation(
    messages: Sequence[ChatMessage],
    *,
    system: str,
    version: str,
    gateway: LLMGateway,
) -> EstimationOutcome | QueryError:
    """Consulta una estimación con el prompt ya compuesto y registra sus métricas.

    `messages` es la conversación completa: un único mensaje en una estimación sin sesión, o el
    historial de la sesión seguido del mensaje nuevo. `version` es la de las plantillas con las
    que se compuso el prompt; aquí solo se registra y se devuelve.
    """
    result = await gateway.acomplete(messages, system=system)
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
    return stream_estimation(
        [{"role": "user", "content": user}], system=system, version=version, gateway=gateway
    )


def stream_estimation(
    messages: Sequence[ChatMessage],
    *,
    system: str,
    version: str,
    gateway: LLMGateway,
) -> EstimationStream:
    """Como `query_estimation`, pero en streaming: misma conversación y misma clave de caché."""
    return EstimationStream(gateway.stream(messages, system=system), version=version)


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
        **result_metrics(result),
        finish_reason=finish_reason,
        prompt_version=version,
        streaming=streaming,
    )
    return EstimationOutcome(result=result, finish_reason=finish_reason, prompt_version=version)
