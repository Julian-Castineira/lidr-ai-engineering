"""Contratos de salida del servicio de LLM."""

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field


class ChatMessage(TypedDict):
    """Mensaje de una conversación (usuario o asistente) con contenido de texto."""

    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class OutputSchema:
    """Esquema de salida de una consulta con respuesta JSON: un nombre y su JSON Schema.

    La pasarela lo traduce al formato del proveedor y lo pide en modo estricto. Devuelve el JSON
    como texto del resultado: validar su contenido corresponde a quien consulta.
    """

    name: str
    schema: dict[str, Any]


ErrorType = Literal[
    "configuration",
    "validation",
    "authentication",
    "permission",
    "not_found",
    "bad_request",
    "rate_limit",
    "server",
    "timeout",
    "connection",
    "refusal",
    "api",
    "all_providers_failed",
]

# Mensajes genéricos para el usuario (API e interfaz): el mensaje original del proveedor solo va
# al registro.
ERROR_MESSAGES: dict[ErrorType, str] = {
    "validation": "La petición no es válida.",
    "refusal": "El modelo ha declinado generar la estimación para esta transcripción.",
    "rate_limit": "El proveedor de IA está limitando las peticiones. Inténtalo más tarde.",
    "configuration": "El servicio no está configurado correctamente.",
    "timeout": "El proveedor de IA no ha respondido a tiempo.",
    "authentication": "El servicio no ha podido autenticarse con el proveedor de IA.",
    "permission": "El servicio no tiene permiso para usar el proveedor de IA.",
    "not_found": "El modelo configurado no está disponible en el proveedor de IA.",
    "bad_request": "El proveedor de IA ha rechazado la petición.",
    "server": "El proveedor de IA no está disponible en este momento.",
    "connection": "No se ha podido conectar con el proveedor de IA.",
    "api": "Error inesperado del proveedor de IA.",
    "all_providers_failed": "Ningún proveedor de IA está disponible. Inténtalo más tarde.",
}


class QueryResult(BaseModel):
    """Respuesta correcta del LLM con sus métricas.

    `model_dump()` incluye los campos del dict de la lección (content, model, id,
    input_tokens, output_tokens, stop_reason, cost_usd) más los de observabilidad.
    """

    content: str
    model: str  # modelo exacto que sirvió la respuesta
    provider: str = "anthropic"
    id: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    stop_reason: str | None
    stop_sequence: str | None = None
    cost_usd: float | None
    latency_ms: float = Field(ge=0)
    # Tipos de bloque en el orden recibido (p. ej. ["thinking", "text"]).
    block_types: list[str] = Field(default_factory=list)
    # Texto de los bloques de razonamiento; vacío si el modelo no lo devuelve visible.
    thinking: list[str] = Field(default_factory=list)
    # Pasarela multiproveedor: si respondió un respaldo y cuántas llamadas hicieron falta
    # (0 en un acierto de caché, que no llama al proveedor).
    fallback_used: bool = False
    attempts: int = Field(default=1, ge=0)
    # Respuesta servida desde la caché de respuestas, sin llamar al proveedor.
    cache_hit: bool = False


def result_metrics(result: QueryResult) -> dict[str, object]:
    """Métricas de una respuesta para los eventos de registro; nunca su contenido."""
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


class QueryError(BaseModel):
    """Fallo de una consulta: configuración, validación, negativa o error del proveedor."""

    error: str
    error_type: ErrorType
    status_code: int | None = None
