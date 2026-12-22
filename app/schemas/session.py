"""Contratos de las sesiones de estimación: la memoria del proyecto, sus límites y el turno."""

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType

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
