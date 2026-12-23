"""Memoria del proyecto de una sesión: delta que propone el LLM y fusión determinista.

El modelo solo propone cambios (`MemoryUpdate`); quien escribe en la memoria es `merge`, código
puro que sanea cada texto, aplica los límites y resuelve las rectificaciones. Así la memoria se
puede probar sin red y dos proveedores que clasifican distinto un mismo mensaje («descartamos
Rails» como tecnología retirada o como opción rechazada) dejan la misma memoria.

Los hechos proceden de los mensajes del usuario y de los documentos que adjunta, con distinta
autoridad: lo que sale de un documento solo se añade, y al principio de cada lista, que es lo
primero que se descarta (`merge_additions`); retirar, sustituir o descartar un hecho es cosa
del mensaje del usuario (`merge`). Esa frontera la pone el código y no el prompt, porque un
documento puede venir de un tercero y la memoria vuelve al system prompt de los turnos
siguientes. De la
estimación solo se toma el nombre de su título, y solo cuando el proyecto aún no tiene nombre
(`with_title_name`): un supuesto del modelo que entrara en la memoria volvería a él en el turno
siguiente como hecho acordado.

La extracción (`extract_update`) es la única función que consulta al LLM. Es tolerante a fallos:
la memoria es una ayuda, y una estimación ya obtenida no debe perderse por ella.
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings, get_settings
from app.prompts.loader import PROJECT_MEMORY_PROMPT_VERSION, PromptLoader, render_memory_prompt
from app.schemas.session import (
    MAX_AGREED_SCOPE_CHARS,
    MAX_CONSTRAINT_CHARS,
    MAX_CONSTRAINTS,
    MAX_PROJECT_NAME_CHARS,
    MAX_REJECTED_OPTION_CHARS,
    MAX_REJECTED_OPTIONS,
    MAX_TEAM_SIZE,
    MAX_TECHNOLOGIES,
    MAX_TECHNOLOGY_CHARS,
    MIN_TEAM_SIZE,
    ExtractedAttachment,
    ProjectMetadata,
)
from app.services.llm_gateway import LLMGateway
from app.services.schemas import OutputSchema, QueryError, result_metrics

logger = structlog.get_logger(__name__)

ExtractionFailure = Literal["provider_error", "truncated", "invalid_output"]
# De qué procede una extracción: del mensaje del usuario solo, o también de sus adjuntos.
ExtractionSource = Literal["message", "attachments"]

# Título que exige el formato de salida del prompt de estimación: `## Estimación: <nombre>`.
# Los espacios no incluyen el salto de línea: el nombre debe estar en la línea del título.
_TITLE = re.compile(r"^ {0,3}##[ \t]*Estimación:[ \t]*(.+?)[ \t\r]*$", re.MULTILINE)
_ANGLE_BRACKETS = "<>"


class MemoryUpdate(BaseModel):
    """Cambios que un mensaje del usuario introduce en la memoria (contrato con el LLM).

    Es un delta: `null` o una lista vacía significan «sin cambio», de modo que el modelo no puede
    borrar un hecho por omitirlo; las bajas son explícitas. Todos los campos son obligatorios y
    el esquema no lleva restricciones de longitud ni de rango, porque la salida estructurada de
    Anthropic las rechaza con un 400: los límites los aplica `merge`. La validación es estricta:
    un campo de tipo incorrecto invalida la salida en lugar de convertirse.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    project_name: str | None = Field(
        description="Nombre que el usuario da al proyecto; null si no lo da ni lo cambia."
    )
    assumed_team_size: int | None = Field(
        description="Número de personas del equipo que indica el usuario; null si no lo indica."
    )
    agreed_scope: str | None = Field(
        description=(
            "Alcance del proyecto en una o dos frases; null si el mensaje no lo define ni lo "
            "cambia."
        )
    )
    technologies_added: list[str] = Field(
        description="Tecnologías que el usuario dice que se usarán."
    )
    technologies_removed: list[str] = Field(
        description="Tecnologías que el usuario retira o deja de usar."
    )
    constraints_added: list[str] = Field(
        description="Restricciones explícitas nuevas (plazo, presupuesto, normativa)."
    )
    constraints_removed: list[str] = Field(description="Restricciones que el usuario retira.")
    options_rejected: list[str] = Field(
        description="Opciones que el usuario descarta de forma explícita."
    )

    @classmethod
    def empty(cls) -> "MemoryUpdate":
        """Delta sin cambios: el de un mensaje que no fija ni retira ningún hecho."""
        return cls(
            project_name=None,
            assumed_team_size=None,
            agreed_scope=None,
            technologies_added=[],
            technologies_removed=[],
            constraints_added=[],
            constraints_removed=[],
            options_rejected=[],
        )


# Esquema de salida que se pide al proveedor, en modo estricto: el JSON Schema del delta.
MEMORY_UPDATE_SCHEMA = OutputSchema(name="memory_update", schema=MemoryUpdate.model_json_schema())


async def extract_update(
    current: ProjectMetadata,
    message: str,
    *,
    attachments: Sequence[ExtractedAttachment] = (),
    gateway: LLMGateway,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> MemoryUpdate | None:
    """Pregunta al LLM qué cambios introducen `message` y sus adjuntos en la memoria `current`.

    El modelo recibe solo la memoria vigente, el mensaje del usuario y el texto de los
    documentos que adjunta, nunca la estimación. La consulta pasa por la pasarela: reintentos,
    respaldo y caché, con el esquema en la clave.

    Quien llama decide cómo se aplica el resultado: el de una consulta con adjuntos, solo como
    alta (`merge_additions`). Los eventos dicen de qué procede la extracción (`source`).

    Devuelve `None`, sin lanzar, si la extracción falla: error del proveedor o negativa
    (`provider_error`), salida cortada por el límite de tokens (`truncated`) o salida que no
    cumple el esquema (`invalid_output`). Los eventos llevan métricas y la causa, nunca la
    memoria, el mensaje ni la salida del modelo.
    """
    settings = settings or get_settings()
    source: ExtractionSource = "attachments" if attachments else "message"
    system, user = render_memory_prompt(current, message, attachments=attachments, loader=loader)
    result = await gateway.acomplete(
        [{"role": "user", "content": user}],
        system=system,
        max_tokens=settings.session_memory_max_tokens,
        effort=settings.session_memory_effort,
        output_schema=MEMORY_UPDATE_SCHEMA,
    )
    if isinstance(result, QueryError):
        _log_failure(
            "provider_error",
            source,
            error_type=result.error_type,
            status_code=result.status_code,
        )
        return None

    metrics = result_metrics(result)
    if result.stop_reason == "length":
        # Con el límite de tokens alcanzado el JSON está cortado o incompleto: no se usa.
        _log_failure("truncated", source, **metrics)
        return None
    try:
        update = MemoryUpdate.model_validate_json(result.content)
    except ValidationError as exc:
        # Solo los tipos de error: el mensaje de Pydantic incluye los valores recibidos.
        error_types = sorted({error["type"] for error in exc.errors(include_input=False)})
        _log_failure("invalid_output", source, validation_errors=error_types, **metrics)
        return None

    logger.info(
        "session_memory_extracted",
        source=source,
        **metrics,
        prompt_version=PROJECT_MEMORY_PROMPT_VERSION,
    )
    return update


def _log_failure(reason: ExtractionFailure, source: ExtractionSource, **fields: object) -> None:
    logger.warning(
        "session_memory_extraction_failed",
        reason=reason,
        source=source,
        prompt_version=PROJECT_MEMORY_PROMPT_VERSION,
        **fields,
    )


def sanitize_text(value: str, max_chars: int) -> str | None:
    """Deja un texto apto para el system prompt, o `None` si no queda nada.

    El resultado ocupa una sola línea, no contiene `<` ni `>` (no puede cerrar el bloque de la
    memoria ni abrir una sección falsa) ni caracteres de control o de formato invisibles
    (categorías Unicode C*), no tiene espacios en los extremos y mide `max_chars` como máximo.
    """
    # Primero los espacios: un salto de línea es un carácter de control y, de eliminarlo sin
    # más, uniría las dos palabras que separa.
    one_line = " ".join(value.split())
    visible = "".join(
        char
        for char in one_line
        if char not in _ANGLE_BRACKETS and not unicodedata.category(char).startswith("C")
    )
    cleaned = " ".join(visible.split())[:max_chars].rstrip()
    return cleaned or None


def merge(current: ProjectMetadata, update: MemoryUpdate) -> ProjectMetadata:
    """Aplica un delta a la memoria y devuelve la memoria nueva, sin modificar sus entradas.

    - Un escalar válido sustituye al anterior; uno ausente, vacío o fuera de rango lo conserva.
    - Las listas acumulan sin duplicados (sin distinguir mayúsculas), con la primera grafía y el
      orden de mención; una lista llena descarta sus elementos más antiguos.
    - Las tecnologías retiradas y las opciones rechazadas van a `rejected_options` y salen de
      las tecnologías. Una tecnología añadida sale de `rejected_options`.
    - Si un elemento llega a la vez como añadido y como retirado, gana la retirada.
    - Entre las dos listas se compara con `_technology_key`: una opción descartada admite más
      caracteres que una tecnología, y debe coincidir con la que se guardó recortada.
    """
    added = _stored_spelling(
        _clean_items(update.technologies_added, MAX_TECHNOLOGY_CHARS),
        current.rejected_options,
        MAX_TECHNOLOGY_CHARS,
    )
    removed = _stored_spelling(
        _clean_items(update.technologies_removed, MAX_TECHNOLOGY_CHARS),
        current.mentioned_technologies,
        MAX_REJECTED_OPTION_CHARS,
    )
    rejected = _stored_spelling(
        _clean_items(update.options_rejected, MAX_REJECTED_OPTION_CHARS),
        current.mentioned_technologies,
        MAX_REJECTED_OPTION_CHARS,
    )

    dropped = {_technology_key(item) for item in [*removed, *rejected]}
    technologies = [
        item
        for item in _unique([*current.mentioned_technologies, *added])
        if _technology_key(item) not in dropped
    ]
    readopted = {_technology_key(item) for item in added} - dropped
    rejected_options = _unique(
        [
            *(item for item in current.rejected_options if _technology_key(item) not in readopted),
            *removed,
            *rejected,
        ]
    )

    constraints_removed = _keys(_clean_items(update.constraints_removed, MAX_CONSTRAINT_CHARS))
    constraints = [
        item
        for item in _unique(
            [
                *current.explicit_constraints,
                *_clean_items(update.constraints_added, MAX_CONSTRAINT_CHARS),
            ]
        )
        if _key(item) not in constraints_removed
    ]

    team_size = update.assumed_team_size
    if team_size is None or not MIN_TEAM_SIZE <= team_size <= MAX_TEAM_SIZE:
        team_size = current.assumed_team_size

    return ProjectMetadata(
        project_name=_clean(update.project_name, MAX_PROJECT_NAME_CHARS) or current.project_name,
        assumed_team_size=team_size,
        mentioned_technologies=technologies[-MAX_TECHNOLOGIES:],
        agreed_scope=_clean(update.agreed_scope, MAX_AGREED_SCOPE_CHARS) or current.agreed_scope,
        explicit_constraints=constraints[-MAX_CONSTRAINTS:],
        rejected_options=rejected_options[-MAX_REJECTED_OPTIONS:],
    )


def merge_additions(
    current: ProjectMetadata, update: MemoryUpdate, *, retracted: MemoryUpdate | None = None
) -> ProjectMetadata:
    """Aplica de un delta solo lo que añade: es lo máximo que puede hacer un documento adjunto.

    Un documento puede venir de un tercero, así que lo que el modelo extrae de él no toca lo que
    ya está en la memoria, obedezca o no el modelo a lo que el documento diga:

    - Un escalar solo rellena un campo vacío; nunca sustituye a uno existente.
    - Tecnologías y restricciones se añaden mientras su lista tenga hueco, en su orden: un
      elemento nuevo no desplaza a uno anterior.
    - Lo añadido entra al principio de su lista. `merge` descarta por el principio cuando una
      lista se llena, así que el orden hace de prioridad: lo que aporta un documento se
      descarta antes que lo que fija el usuario.
    - Las retiradas y las opciones descartadas se ignoran, y una tecnología que el usuario
      descartó no vuelve a adoptarse.
    - Tampoco repone lo que retira `retracted`, el delta del mensaje del mismo turno, que ya
      está aplicado en `current`.

    El resto (saneado, límites de longitud, duplicados) lo hace `merge`.
    """
    withheld_technologies = {
        _technology_key(item)
        for item in [*current.mentioned_technologies, *current.rejected_options]
    }
    withheld_constraints = _keys(current.explicit_constraints)
    if retracted is not None:
        withheld_technologies |= {
            _technology_key(item)
            for item in _clean_items(
                [*retracted.technologies_removed, *retracted.options_rejected],
                MAX_REJECTED_OPTION_CHARS,
            )
        }
        withheld_constraints |= _keys(
            _clean_items(retracted.constraints_removed, MAX_CONSTRAINT_CHARS)
        )
    technologies = [
        item
        for item in _unique(_clean_items(update.technologies_added, MAX_TECHNOLOGY_CHARS))
        if _technology_key(item) not in withheld_technologies
    ]
    constraints = [
        item
        for item in _unique(_clean_items(update.constraints_added, MAX_CONSTRAINT_CHARS))
        if _key(item) not in withheld_constraints
    ]
    free_technologies = max(MAX_TECHNOLOGIES - len(current.mentioned_technologies), 0)
    free_constraints = max(MAX_CONSTRAINTS - len(current.explicit_constraints), 0)
    additions = MemoryUpdate(
        project_name=update.project_name if current.project_name is None else None,
        assumed_team_size=(update.assumed_team_size if current.assumed_team_size is None else None),
        agreed_scope=update.agreed_scope if current.agreed_scope is None else None,
        technologies_added=technologies[:free_technologies],
        technologies_removed=[],
        constraints_added=constraints[:free_constraints],
        constraints_removed=[],
        options_rejected=[],
    )
    merged = merge(current, additions)
    return merged.model_copy(
        update={
            "mentioned_technologies": _new_first(
                current.mentioned_technologies, merged.mentioned_technologies
            ),
            "explicit_constraints": _new_first(
                current.explicit_constraints, merged.explicit_constraints
            ),
        }
    )


def name_from_title(estimation: str) -> str | None:
    """Nombre del proyecto del título `## Estimación: <nombre>`, saneado; `None` si no lo hay."""
    match = _TITLE.search(estimation)
    return None if match is None else sanitize_text(match.group(1), MAX_PROJECT_NAME_CHARS)


def with_title_name(current: ProjectMetadata, estimation: str) -> ProjectMetadata:
    """Completa el nombre del proyecto con el del título de la estimación, solo si falta.

    Es lo único que la memoria toma de la respuesta del modelo: una etiqueta que da continuidad
    a la conversación cuando el usuario no nombra el proyecto.
    """
    if current.project_name is not None:
        return current
    name = name_from_title(estimation)
    if name is None:
        return current
    return ProjectMetadata(**{**current.model_dump(), "project_name": name})


def changed_fields(before: ProjectMetadata, after: ProjectMetadata) -> list[str]:
    """Nombres de los campos que difieren entre dos memorias; nunca sus valores."""
    return [
        name
        for name in ProjectMetadata.model_fields
        if getattr(before, name) != getattr(after, name)
    ]


def _clean(value: str | None, max_chars: int) -> str | None:
    return None if value is None else sanitize_text(value, max_chars)


def _clean_items(items: Iterable[str], max_chars: int) -> list[str]:
    cleaned = (sanitize_text(item, max_chars) for item in items)
    return [item for item in cleaned if item is not None]


def _key(item: str) -> str:
    """Clave de comparación: las listas no distinguen mayúsculas de minúsculas."""
    return item.casefold()


def _keys(items: Iterable[str]) -> set[str]:
    return {_key(item) for item in items}


def _technology_key(item: str) -> str:
    """Clave para comparar un elemento con las tecnologías, que se guardan recortadas.

    Recorta igual que `sanitize_text` con el límite de una tecnología. Sin ello, una tecnología
    de nombre largo no coincidiría con la opción descartada del mismo nombre, que admite más
    caracteres, y quedaría en las dos listas a la vez.
    """
    return _key(item[:MAX_TECHNOLOGY_CHARS].rstrip())


def _unique(items: Iterable[str]) -> list[str]:
    """Sin duplicados, con la primera grafía de cada elemento y en el orden de mención."""
    first: dict[str, str] = {}
    for item in items:
        first.setdefault(_key(item), item)
    return list(first.values())


def _new_first(before: list[str], after: list[str]) -> list[str]:
    """`after` con los elementos que no estaban en `before` delante de los que sí."""
    known = _keys(before)
    return [
        *(item for item in after if _key(item) not in known),
        *(item for item in after if _key(item) in known),
    ]


def _stored_spelling(items: list[str], stored: Iterable[str], max_chars: int) -> list[str]:
    """Usa la grafía con la que un elemento ya está guardado en la otra lista, si cabe."""
    spellings = {_technology_key(item): item for item in stored}
    result = []
    for item in items:
        spelling = spellings.get(_technology_key(item))
        result.append(spelling if spelling is not None and len(spelling) <= max_chars else item)
    return result
