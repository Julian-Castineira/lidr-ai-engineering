"""Contratos de `POST /api/v1/estimate` y de las respuestas de error."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.services.schemas import ErrorType

MIN_TRANSCRIPTION_CHARS = 50

FinishReason = Literal["stop", "length", "other"]


class ProjectType(StrEnum):
    """Tipo de proyecto que se estima; la plantilla lo nombra en el rol del estimador."""

    MOBILE_APP = "mobile_app"
    WEB_SAAS = "web_saas"
    INTERNAL_TOOL = "internal_tool"
    DATA_PIPELINE = "data_pipeline"


class DetailLevel(StrEnum):
    """Extensión de la estimación: número de filas o fases y supuestos que se piden."""

    SUMMARY = "summary"
    MEDIUM = "medium"
    DETAILED = "detailed"


class OutputFormat(StrEnum):
    """Forma de la estimación: tabla de fases, tabla de partidas o texto en párrafos."""

    PHASES_TABLE = "phases_table"
    LINE_ITEMS = "line_items"
    NARRATIVE = "narrative"


class EstimationRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        json_schema_extra={
            "examples": [
                {
                    "transcription": (
                        "Cliente: necesitamos una landing para captar alumnos conectada a "
                        "HubSpot y un blog para publicar noticias dos veces al mes."
                    ),
                    "project_type": "web_saas",
                    "detail_level": "medium",
                    "output_format": "line_items",
                }
            ]
        },
    )

    # El máximo es configurable (ESTIMATION_MAX_TRANSCRIPTION_CHARS) y lo comprueba el
    # router con la configuración inyectada, no un literal del esquema.
    transcription: str = Field(
        min_length=MIN_TRANSCRIPTION_CHARS,
        description=(
            "Transcripción de la reunión con el cliente (texto plano). Máximo configurable "
            "con ESTIMATION_MAX_TRANSCRIPTION_CHARS (60.000 caracteres por defecto)."
        ),
    )
    project_type: ProjectType = Field(description="Tipo de proyecto que se estima.")
    detail_level: DetailLevel = Field(
        description=(
            "summary: como máximo 5 filas o fases; medium: supuestos generales; "
            "detailed: supuestos y rango de confianza por fase o partida."
        )
    )
    output_format: OutputFormat = Field(
        description=(
            "phases_table: tabla por fases; line_items: tabla de tareas con rol, horas y "
            "coste; narrative: tres párrafos."
        )
    )


class TokenUsage(BaseModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class EstimationResponse(BaseModel):
    estimation: str = Field(description="Estimación en Markdown generada por el LLM.")
    model: str = Field(description="Modelo exacto que sirvió la respuesta.")
    provider: str = Field(description="Proveedor que sirvió la respuesta (anthropic o gemini).")
    fallback_used: bool = Field(
        default=False,
        description="Verdadero si el proveedor principal falló y respondió un respaldo.",
    )
    cache_hit: bool = Field(
        default=False,
        description="Verdadero si la estimación salió de la caché sin llamar al LLM (coste 0).",
    )
    prompt_version: str = Field(description="Versión de las plantillas del prompt usada.")
    usage: TokenUsage
    finish_reason: FinishReason = Field(
        description="stop: terminó de forma natural; length: truncada por max_tokens."
    )
    latency_ms: float = Field(ge=0, description="Latencia de la llamada al LLM.")
    cost_usd: float | None = Field(description="Coste estimado; nulo si el modelo no tiene precio.")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ErrorDetail(BaseModel):
    error_type: ErrorType
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail
