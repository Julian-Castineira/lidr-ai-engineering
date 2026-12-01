"""Estimación de proyectos con arquitectura CAG: contexto precargado + una llamada al LLM."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Literal

from app.config import Settings, get_settings
from app.context.examples import ESTIMATION_EXAMPLES, format_eur, load_examples, render_example
from app.schemas.estimation import MIN_TRANSCRIPTION_CHARS
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ChatMessage, QueryError, QueryResult

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
PROMPT_VERSION = "v2"
TRANSCRIPTION_TAG = "transcripcion"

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
    transcription: str,
    *,
    gateway: LLMGateway,
    settings: Settings | None = None,
) -> EstimationOutcome | QueryError:
    """Construye el contexto CAG, consulta al LLM a través de la pasarela (con fallback) y
    registra las métricas de la llamada.

    Nunca registra la transcripción ni la estimación (pueden contener datos personales).
    """
    settings = settings or get_settings()
    prompt = build_estimation_prompt(transcription, settings=settings)
    result = await gateway.acomplete(
        [{"role": "user", "content": prompt.user_message}], system=prompt.system
    )
    if isinstance(result, QueryError):
        logger.warning(
            "estimation_failed error_type=%s status_code=%s prompt_version=%s",
            result.error_type,
            result.status_code,
            prompt.prompt_version,
        )
        return result

    finish_reason = to_finish_reason(result.stop_reason)
    logger.info(
        "estimation_completed provider=%s model=%s fallback_used=%s cache_hit=%s attempts=%d "
        "input_tokens=%d output_tokens=%d latency_ms=%.0f cost_usd=%s finish_reason=%s "
        "stop_reason=%s prompt_version=%s",
        result.provider,
        result.model,
        result.fallback_used,
        result.cache_hit,
        result.attempts,
        result.input_tokens,
        result.output_tokens,
        result.latency_ms,
        result.cost_usd,
        finish_reason,
        result.stop_reason,
        prompt.prompt_version,
    )
    return EstimationOutcome(
        result=result, finish_reason=finish_reason, prompt_version=prompt.prompt_version
    )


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


def _neutralize_closing_tag(text: str) -> str:
    # La etiqueta de cierre dentro del texto no debe poder cerrar el bloque antes de tiempo.
    return text.replace(f"</{TRANSCRIPTION_TAG}>", f"</ {TRANSCRIPTION_TAG}>")


def _user_message(transcription: str) -> str:
    return (
        "Estima el proyecto descrito en esta transcripción de reunión:\n\n"
        f"<{TRANSCRIPTION_TAG}>\n{_neutralize_closing_tag(transcription)}\n"
        f"</{TRANSCRIPTION_TAG}>"
    )


def build_system_prompt(
    *,
    num_examples: int = len(ESTIMATION_EXAMPLES),
    use_examples: bool = True,
    settings: Settings | None = None,
) -> str:
    """System prompt vigente (rol, tarifas, ejemplos, formato y restricciones)."""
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
    return _load_template(PROMPT_VERSION).substitute(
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
        prompt_version=PROMPT_VERSION,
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
    El system prompt es el mismo que el del endpoint. Lanza `ChatInputError` si la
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
            messages.append({"role": "user", "content": _neutralize_closing_tag(content)})
        else:
            messages.append({"role": "assistant", "content": content})

    return ChatRequest(
        system=prompt.system, messages=messages, prompt_version=prompt.prompt_version
    )


def log_chat_turn(result: QueryResult | QueryError, *, prompt_version: str, turn: int) -> None:
    """Registra las métricas de un turno del chat; nunca su texto ni el de la respuesta."""
    if isinstance(result, QueryError):
        logger.warning(
            "estimation_chat_failed error_type=%s status_code=%s prompt_version=%s turn=%d",
            result.error_type,
            result.status_code,
            prompt_version,
            turn,
        )
        return
    logger.info(
        "estimation_chat_completed provider=%s model=%s fallback_used=%s cache_hit=%s "
        "input_tokens=%d output_tokens=%d latency_ms=%.0f cost_usd=%s finish_reason=%s "
        "stop_reason=%s prompt_version=%s turn=%d",
        result.provider,
        result.model,
        result.fallback_used,
        result.cache_hit,
        result.input_tokens,
        result.output_tokens,
        result.latency_ms,
        result.cost_usd,
        to_finish_reason(result.stop_reason),
        result.stop_reason,
        prompt_version,
        turn,
    )
