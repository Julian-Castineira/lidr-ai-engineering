"""Contratos de las sesiones de estimación: la memoria del proyecto, sus límites, el turno, sus
adjuntos y las respuestas HTTP."""

import uuid
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.estimation import DetailLevel, EstimationResponse, OutputFormat, ProjectType

# Límites de la memoria del proyecto. La memoria se inserta en el system prompt de los turnos
# siguientes, así que estos valores acotan cuánto texto puede fijar una conversación. Los usan la
# fusión (app/services/project_memory.py), la validación de `ProjectMetadata` y el prompt de
# extracción, que se los indica al modelo.
MAX_PROJECT_NAME_CHARS = 80
MAX_AGREED_SCOPE_CHARS = 600
MIN_TEAM_SIZE = 1
MAX_TEAM_SIZE = 200
MAX_TECHNOLOGIES = 20
MAX_TECHNOLOGY_CHARS = 60
MAX_CONSTRAINTS = 10
MAX_CONSTRAINT_CHARS = 160
MAX_REJECTED_OPTIONS = 20
MAX_REJECTED_OPTION_CHARS = 80

Technology = Annotated[str, Field(max_length=MAX_TECHNOLOGY_CHARS)]
Constraint = Annotated[str, Field(max_length=MAX_CONSTRAINT_CHARS)]
RejectedOption = Annotated[str, Field(max_length=MAX_REJECTED_OPTION_CHARS)]


class ProjectMetadata(BaseModel):
    """Memoria del proyecto de una sesión: los hechos que el usuario fija en la conversación.

    Sobrevive a la ventana del historial y se inserta en el system prompt de cada turno. Solo la
    escribe la fusión de `app/services/project_memory.py`, que sanea cada texto; es inmutable,
    así que una actualización siempre produce un objeto nuevo.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_name: str | None = Field(
        default=None,
        max_length=MAX_PROJECT_NAME_CHARS,
        description=(
            "Nombre del proyecto: el que da el usuario o, si no da ninguno, el del título de la "
            "primera estimación."
        ),
    )
    assumed_team_size: int | None = Field(
        default=None,
        ge=MIN_TEAM_SIZE,
        le=MAX_TEAM_SIZE,
        description="Número de personas del equipo que indica el usuario.",
    )
    mentioned_technologies: list[Technology] = Field(
        default_factory=list,
        max_length=MAX_TECHNOLOGIES,
        description="Tecnologías que el usuario dice que se usarán, en el orden en que las cita.",
    )
    agreed_scope: str | None = Field(
        default=None,
        max_length=MAX_AGREED_SCOPE_CHARS,
        description="Alcance del proyecto acordado en la conversación.",
    )
    explicit_constraints: list[Constraint] = Field(
        default_factory=list,
        max_length=MAX_CONSTRAINTS,
        description="Restricciones explícitas del usuario (plazo, presupuesto, normativa…).",
    )
    rejected_options: list[RejectedOption] = Field(
        default_factory=list,
        max_length=MAX_REJECTED_OPTIONS,
        description="Opciones y tecnologías que el usuario ha descartado.",
    )

    def is_empty(self) -> bool:
        """Sin ningún hecho: el system prompt omite entonces el bloque de la memoria."""
        return self == ProjectMetadata()


# Formatos de adjunto admitidos: PDF y Word (.docx).
AttachmentType = Literal["pdf", "docx"]


class AttachmentSummary(BaseModel):
    """Lo que la respuesta de un turno cuenta de cada adjunto usado: nunca su texto."""

    filename: str = Field(description="Nombre del fichero, saneado.")
    type: AttachmentType = Field(description="Formato detectado: `pdf` o `docx`.")
    pages: int | None = Field(
        ge=1, description="Páginas de un PDF. Nulo en un documento Word, que no tiene páginas."
    )
    pages_without_text: int | None = Field(
        ge=0,
        description=(
            "Páginas de un PDF de las que no se ha extraído texto (escaneadas o en blanco). "
            "Nulo en un documento Word."
        ),
    )
    chars: int = Field(
        ge=1,
        description=(
            "Caracteres que el texto del adjunto ocupa en el prompt, ya escapado: los que "
            "cuentan para el máximo del turno."
        ),
    )


@dataclass(frozen=True)
class ExtractedAttachment:
    """Adjunto de un turno, ya extraído y validado.

    `text` es el texto normalizado, sin escapar: lo escapa quien compone el prompt. `chars` es
    lo que ocupa ya escapado, que es lo que cuenta para el presupuesto del turno.
    """

    filename: str
    type: AttachmentType
    pages: int | None
    pages_without_text: int | None
    # Fuera del repr: el texto de un documento no debe acabar en un registro ni en una traza.
    text: str = field(repr=False)
    chars: int

    def summary(self) -> AttachmentSummary:
        """Resumen para la respuesta del turno, sin el texto."""
        return AttachmentSummary(
            filename=self.filename,
            type=self.type,
            pages=self.pages,
            pages_without_text=self.pages_without_text,
            chars=self.chars,
        )


@dataclass(frozen=True)
class TurnRequest:
    """Datos de un turno ya validados: el mensaje del usuario y los parámetros de la estimación.

    Los parámetros viajan en cada turno y no se guardan en la sesión, así que el usuario puede
    pedir otro formato u otro nivel de detalle a mitad de conversación. La longitud de
    `transcript` depende del turno y la comprueba el router antes de construir este objeto.
    """

    # Fuera del repr: el texto del usuario no debe acabar en un registro ni en una traza.
    transcript: str = field(repr=False)
    project_type: ProjectType
    detail_level: DetailLevel
    output_format: OutputFormat
    # Adjuntos del turno, en el orden de envío. Fuera del repr por la misma razón.
    attachments: tuple[ExtractedAttachment, ...] = field(default=(), repr=False)


class SessionStateResponse(BaseModel):
    """Estado de una sesión, sin el contenido de la conversación."""

    session_id: uuid.UUID = Field(
        description=(
            "Identificador de la sesión (UUID versión 4). Es su única credencial: quien lo "
            "conoce puede leer la memoria y continuar la conversación."
        )
    )
    turn_count: int = Field(ge=0, description="Turnos completados desde que se creó la sesión.")
    history_turns: int = Field(
        ge=0, description="Turnos que conserva el historial (como máximo, `max_turns`)."
    )
    max_turns: int = Field(
        ge=1,
        description="Máximo de turnos anteriores que lleva cada consulta (SESSION_MAX_TURNS).",
    )
    project_metadata: ProjectMetadata = Field(description="Memoria vigente del proyecto.")


class SessionEstimationResponse(EstimationResponse):
    """Respuesta de un turno: la de `POST /api/v1/estimate`, referida a la consulta de
    estimación, más cómo queda la sesión."""

    session_id: uuid.UUID = Field(description="Sesión a la que pertenece el turno.")
    turn: int = Field(ge=1, description="Número del turno dentro de la sesión, desde 1.")
    project_metadata: ProjectMetadata = Field(description="Memoria del proyecto tras el turno.")
    memory_updated: bool = Field(description="Verdadero si la memoria ha cambiado en este turno.")
    attachments: list[AttachmentSummary] = Field(
        description=(
            "Adjuntos usados en este turno, en el orden de envío y sin su texto. Vacía si el "
            "turno no llevaba ninguno."
        )
    )


# Errores propios de las sesiones. No son errores del LLM, así que no amplían `ErrorType` (el
# contrato de la pasarela); el cuerpo tiene la misma forma: {"detail": {"error_type", "message"}}.
SessionErrorType = Literal["session_not_found", "session_busy"]


class SessionErrorDetail(BaseModel):
    error_type: SessionErrorType
    message: str


class SessionErrorResponse(BaseModel):
    detail: SessionErrorDetail
