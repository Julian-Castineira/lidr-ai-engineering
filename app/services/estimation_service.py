"""Estimación de proyectos con arquitectura CAG: contexto precargado + una llamada al LLM.

El endpoint compone el prompt con las plantillas Jinja2 versionadas (`app/prompts/loader.py`).
El chat usa todavía el prompt `v2` (`estimation_system.v2.md`, con su sección de repreguntas),
que se retira cuando el formulario sustituya al chat.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Literal

import structlog

from app.config import Settings, get_settings
from app.context.examples import ESTIMATION_EXAMPLES, format_eur, load_examples, render_example
from app.prompts.loader import (
    TRANSCRIPTION_TAG,
    PromptLoader,
    neutralize_closing_tag,
    render_estimation_prompt,
)
from app.schemas.estimation import MIN_TRANSCRIPTION_CHARS, EstimationRequest
from app.services.llm_gateway import GatewayStream, LLMGateway
from app.services.schemas import ChatMessage, QueryError, QueryResult

logger = structlog.get_logger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
# Prompt del chat (string.Template): no es la versión del endpoint, que sale de las plantillas.
CHAT_PROMPT_VERSION = "v2"

FinishReason = Literal["stop", "length", "other"]


@dataclass(frozen=True)
class EstimationPrompt:
    system: str
    user_message: str
    prompt_version: str


@dataclass(frozen=True)
class EstimationOutcome:
    result: QueryResult
    finish_reason: FinishReason
    prompt_version: str


@dataclass(frozen=True)
class ChatRequest:
    system: str
    messages: list[ChatMessage]
    prompt_version: str


class ChatInputError(ValueError):
    """Entrada del chat no válida; el mensaje se puede mostrar tal cual al usuario."""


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

    def __iter__(self) -> Iterator[str]:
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


@lru_cache
def _load_template(version: str) -> Template:
    path = PROMPTS_DIR / f"estimation_system.{version}.md"
    return Template(path.read_text(encoding="utf-8"))


def _examples_section(num_examples: int, settings: Settings) -> str:
    if num_examples == 0:
        return ""
    examples = load_examples(settings.estimation_hourly_rates)[:num_examples]
    blocks = [
        f"### Ejemplo {index}\n\n{render_example(example, settings.estimation_hourly_rates)}"
        for index, example in enumerate(examples, start=1)
    ]
    return "\n## Ejemplos\n\n" + "\n\n---\n\n".join(blocks) + "\n"


def _user_message(transcription: str) -> str:
    # Mismo texto que app/prompts/estimation/v3/user.j2 (un test lo comprueba).
    return (
        "Estima el proyecto descrito en esta transcripción de reunión:\n\n"
        f"<{TRANSCRIPTION_TAG}>\n{neutralize_closing_tag(transcription)}\n"
        f"</{TRANSCRIPTION_TAG}>"
    )


def build_system_prompt(
    *,
    num_examples: int = len(ESTIMATION_EXAMPLES),
    use_examples: bool = True,
    settings: Settings | None = None,
) -> str:
    """System prompt del chat, `v2` (rol, tarifas, ejemplos, formato, repreguntas)."""
    settings = settings or get_settings()
    available = len(ESTIMATION_EXAMPLES)
    if not 0 <= num_examples <= available:
        raise ValueError(
            f"num_examples debe estar entre 0 y {available} (recibido {num_examples})."
        )

    rates = "\n".join(
        f"- {role}: {format_eur(rate)} EUR/h"
        for role, rate in settings.estimation_hourly_rates.items()
    )
    return _load_template(CHAT_PROMPT_VERSION).substitute(
        rates=rates,
        examples=_examples_section(num_examples if use_examples else 0, settings),
    )


def build_estimation_prompt(
    transcription: str,
    *,
    num_examples: int = len(ESTIMATION_EXAMPLES),
    use_examples: bool = True,
    settings: Settings | None = None,
) -> EstimationPrompt:
    """System prompt (rol, tarifas, ejemplos, formato) y mensaje de usuario con la transcripción.

    Es determinista: las mismas entradas producen exactamente el mismo prompt.
    """
    system = build_system_prompt(
        num_examples=num_examples, use_examples=use_examples, settings=settings
    )
    return EstimationPrompt(
        system=system,
        user_message=_user_message(transcription),
        prompt_version=CHAT_PROMPT_VERSION,
    )


def _thousands(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def _validate_history(history: Sequence[ChatMessage], settings: Settings) -> None:
    if not history:
        raise ChatInputError("La conversación está vacía.")
    for index, message in enumerate(history):
        expected = "user" if index % 2 == 0 else "assistant"
        if message["role"] != expected:
            raise ChatInputError("La conversación debe alternar usuario y asistente.")
    if history[-1]["role"] != "user":
        raise ChatInputError("El último mensaje de la conversación debe ser del usuario.")

    user_turns = (len(history) + 1) // 2
    if user_turns > settings.chat_max_turns:
        raise ChatInputError(
            f"Se ha alcanzado el máximo de {settings.chat_max_turns} mensajes por conversación. "
            "Empieza una nueva estimación."
        )


def build_chat_request(
    history: Sequence[ChatMessage], *, settings: Settings | None = None
) -> ChatRequest:
    """Mensajes del chat: la transcripción delimitada como primer turno y después las repreguntas.

    `history` es la conversación tal como la ve el usuario, terminada en su nuevo mensaje.
    El system prompt es el `v2` del chat. Lanza `ChatInputError` si la
    entrada incumple algún límite, sin llamar al LLM.
    """
    settings = settings or get_settings()
    _validate_history(history, settings)

    transcription = history[0]["content"].strip()
    max_chars = settings.estimation_max_transcription_chars
    if len(transcription) < MIN_TRANSCRIPTION_CHARS:
        raise ChatInputError(
            f"La transcripción debe tener al menos {MIN_TRANSCRIPTION_CHARS} caracteres."
        )
    if len(transcription) > max_chars:
        raise ChatInputError(
            f"La transcripción no puede superar los {_thousands(max_chars)} caracteres."
        )

    prompt = build_estimation_prompt(transcription, settings=settings)
    messages: list[ChatMessage] = [{"role": "user", "content": prompt.user_message}]
    for message in history[1:]:
        content = message["content"].strip()
        if message["role"] == "user":
            if not content:
                raise ChatInputError("La repregunta está vacía.")
            if len(content) > settings.chat_max_followup_chars:
                raise ChatInputError(
                    "La repregunta no puede superar los "
                    f"{_thousands(settings.chat_max_followup_chars)} caracteres."
                )
            messages.append({"role": "user", "content": neutralize_closing_tag(content)})
        else:
            messages.append({"role": "assistant", "content": content})

    return ChatRequest(
        system=prompt.system, messages=messages, prompt_version=prompt.prompt_version
    )


def log_chat_turn(result: QueryResult | QueryError, *, prompt_version: str, turn: int) -> None:
    """Registra las métricas de un turno del chat; nunca su texto ni el de la respuesta."""
    if isinstance(result, QueryError):
        logger.warning(
            "estimation_chat_failed",
            error_type=result.error_type,
            status_code=result.status_code,
            prompt_version=prompt_version,
            turn=turn,
        )
        return
    logger.info(
        "estimation_chat_completed",
        **_metrics(result),
        finish_reason=to_finish_reason(result.stop_reason),
        prompt_version=prompt_version,
        turn=turn,
    )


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
