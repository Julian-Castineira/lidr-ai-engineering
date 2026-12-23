"""Único punto donde el servicio toca las plantillas de prompts.

Cada caso de uso tiene una carpeta con una subcarpeta por versión (`<caso>/v<N>/`) que contiene
`system.j2`, `user.j2` y `examples.j2` (incluida desde el system). Una versión publicada no se
edita: un cambio de contenido crea la siguiente.

La versión puede llegar de una petición HTTP y acaba formando parte de una ruta, así que se
comprueba contra las carpetas existentes antes de cargar ninguna plantilla. Los valores del
contexto se insertan tal cual (sin autoescape) y nunca se compilan como plantilla.

Las estimaciones sin sesión y los turnos de una sesión comparten el constructor del contexto:
desde la `v4`, las plantillas reciben además la memoria del proyecto y si el mensaje es de
seguimiento. Las versiones anteriores no usan esas variables y su salida no cambia.

El prompt de extracción de la memoria (`project_memory`) tiene la versión fijada en código: su
salida la valida un esquema que cambia con el código, no con la configuración.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path

import structlog
from jinja2 import Environment, FileSystemLoader, StrictUndefined, meta

from app.config import DEFAULT_ESTIMATION_PROMPT_VERSION, Settings, get_settings
from app.context.examples import example_view, format_eur, load_examples
from app.schemas.estimation import DetailLevel, EstimationRequest, OutputFormat, ProjectType
from app.schemas.session import (
    MAX_AGREED_SCOPE_CHARS,
    MAX_CONSTRAINT_CHARS,
    MAX_PROJECT_NAME_CHARS,
    MAX_REJECTED_OPTION_CHARS,
    MAX_TEAM_SIZE,
    MAX_TECHNOLOGY_CHARS,
    MIN_TEAM_SIZE,
    AttachmentType,
    ExtractedAttachment,
    ProjectMetadata,
    TurnRequest,
)

logger = structlog.get_logger(__name__)

TEMPLATE_FILES = ("system.j2", "user.j2", "examples.j2")
VERSION_PATTERN = re.compile(r"v[1-9][0-9]*")
PROMPTS_DIR = Path(__file__).resolve().parent

ESTIMATION_USE_CASE = "estimation"
PROJECT_MEMORY_USE_CASE = "project_memory"
PROJECT_MEMORY_PROMPT_VERSION = "v1"
TRANSCRIPTION_TAG = "transcripcion"
# Variable con la que las plantillas de estimación reciben la memoria del proyecto. Una
# versión cuyo system prompt no la usa no sirve para las sesiones.
PROJECT_METADATA_VARIABLE = "project_metadata"
# Variable con los adjuntos del turno, que usa el mensaje de usuario de las versiones que los
# admiten.
ATTACHMENTS_VARIABLE = "attachments"
_ATTACHMENT_TYPE_NAMES: dict[AttachmentType, str] = {"pdf": "PDF", "docx": "Word"}

# Nombre de un adjunto en el prompt y en la respuesta: longitud máxima, nombre que se usa si no
# queda ninguno y caracteres que nunca conserva (los que abren etiquetas o entidades, las
# comillas y los separadores de ruta).
MAX_FILENAME_CHARS = 100
DEFAULT_ATTACHMENT_NAME = "adjunto"
_FILENAME_FORBIDDEN = frozenset("<>&\"'`/\\")
_FILENAME_EXTENSION = re.compile(r"\.[0-9A-Za-z]{1,10}")

# Límites que el prompt de extracción indica al modelo: los mismos que aplica la fusión.
_MEMORY_LIMITS = {
    "project_name_chars": MAX_PROJECT_NAME_CHARS,
    "min_team_size": MIN_TEAM_SIZE,
    "max_team_size": MAX_TEAM_SIZE,
    "agreed_scope_chars": MAX_AGREED_SCOPE_CHARS,
    "technology_chars": MAX_TECHNOLOGY_CHARS,
    "constraint_chars": MAX_CONSTRAINT_CHARS,
    "rejected_option_chars": MAX_REJECTED_OPTION_CHARS,
}


class UnknownPromptVersionError(ValueError):
    """La versión pedida no es una de las disponibles para el caso de uso."""

    def __init__(self, use_case: str, version: str, available: tuple[str, ...]) -> None:
        self.use_case = use_case
        self.version = version
        self.available = available
        listed = ", ".join(available) or "ninguna"
        super().__init__(
            f"La versión de prompt «{version}» no existe para «{use_case}». "
            f"Versiones disponibles: {listed}."
        )


class PromptLoader:
    """Descubre las versiones de cada caso de uso y renderiza sus plantillas."""

    def __init__(self, root: Path = PROMPTS_DIR) -> None:
        self._root = root
        self._versions: dict[str, tuple[str, ...]] = {}
        self._source = FileSystemLoader(root, encoding="utf-8")
        self._env = Environment(
            loader=self._source,
            undefined=StrictUndefined,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=False,
            autoescape=False,
        )

    def available_versions(self, use_case: str) -> tuple[str, ...]:
        """Versiones completas (las tres plantillas) del caso de uso, en orden numérico.

        Se calculan una vez por instancia: una versión nueva exige reiniciar el proceso.
        """
        if use_case not in self._versions:
            folder = self._root / use_case
            found = (
                [
                    entry.name
                    for entry in folder.iterdir()
                    if entry.is_dir()
                    and VERSION_PATTERN.fullmatch(entry.name)
                    and all((entry / name).is_file() for name in TEMPLATE_FILES)
                ]
                if folder.is_dir()
                else []
            )
            self._versions[use_case] = tuple(sorted(found, key=lambda name: int(name[1:])))
        return self._versions[use_case]

    def check_version(self, use_case: str, version: str) -> None:
        """Lanza `UnknownPromptVersionError` si `version` no está disponible."""
        available = self.available_versions(use_case)
        if version not in available:
            raise UnknownPromptVersionError(use_case, version, available)

    def template_variables(
        self, use_case: str, version: str, template: str = "system.j2"
    ) -> frozenset[str]:
        """Variables que una plantilla espera del contexto: las que usa sin declararlas.

        Solo ve las que la plantilla usa directamente; no sigue sus `include`. Lanza
        `UnknownPromptVersionError` si la versión no existe.
        """
        if template not in TEMPLATE_FILES:
            raise ValueError(f"La plantilla debe ser una de: {', '.join(TEMPLATE_FILES)}.")
        self.check_version(use_case, version)
        source, _, _ = self._source.get_source(self._env, f"{use_case}/{version}/{template}")
        return frozenset(meta.find_undeclared_variables(self._env.parse(source)))

    def render(
        self,
        use_case: str,
        version: str,
        context: Mapping[str, object],
        *,
        fingerprint_context: Mapping[str, object] | None = None,
    ) -> tuple[str, str]:
        """System prompt y mensaje de usuario de la versión pedida, con su evento de registro.

        Registra la huella del system prompt, nunca su texto ni nada derivado del mensaje de
        usuario (que contiene los datos de la petición). Si el system prompt incluye datos
        derivados de los mensajes del usuario, `fingerprint_context` es el mismo contexto sin
        ellos: la huella se calcula entonces sobre el system prompt renderizado con él.
        """
        self.check_version(use_case, version)
        system_template = self._env.get_template(f"{use_case}/{version}/system.j2")
        system = system_template.render(context)
        user = self._env.get_template(f"{use_case}/{version}/user.j2").render(context)
        fingerprint = (
            system if fingerprint_context is None else system_template.render(fingerprint_context)
        )
        logger.info(
            "prompt_rendered",
            template=use_case,
            prompt_version=version,
            system_sha256=hashlib.sha256(fingerprint.encode("utf-8")).hexdigest(),
        )
        return system, user


_default_loader = PromptLoader()


def get_prompt_loader() -> PromptLoader:
    """Loader de las plantillas del repositorio, compartido por todo el proceso."""
    return _default_loader


def neutralize_closing_tag(text: str) -> str:
    """Evita que la etiqueta de cierre dentro del texto cierre el bloque antes de tiempo."""
    return text.replace(f"</{TRANSCRIPTION_TAG}>", f"</ {TRANSCRIPTION_TAG}>")


def escape_attachment_text(text: str) -> str:
    """Texto de un adjunto tal como entra en el prompt: sin `&`, `<` ni `>` literales.

    Con los tres escritos como entidades, ningún texto de un documento puede cerrar su bloque,
    abrir otro ni imitar una sección del prompt. El `&` va primero para no escapar dos veces.
    """
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sanitize_filename(name: str) -> str:
    """Nombre de un adjunto apto para el prompt y para la respuesta. Es idempotente.

    Conserva solo el último componente de la ruta, en una línea, sin los caracteres que abren
    etiquetas o entidades, sin comillas ni caracteres de control o invisibles, con los espacios
    repetidos reducidos a uno y con `MAX_FILENAME_CHARS` como máximo, manteniendo la extensión.
    Si no queda nada antes de la extensión, usa `DEFAULT_ATTACHMENT_NAME`.
    """
    last = re.split(r"[/\\]", name)[-1]
    kept = (
        " " if char.isspace() else char
        for char in last
        if char not in _FILENAME_FORBIDDEN
        # Los espacios en blanco de control (tabulador, salto de línea) se eliminan con el resto
        # de la categoría C*; los demás, como el de no separación, pasan a un espacio normal.
        and not unicodedata.category(char).startswith("C")
    )
    cleaned = " ".join("".join(kept).split())
    stem, dot, suffix = cleaned.rpartition(".")
    extension = f".{suffix}" if dot and _FILENAME_EXTENSION.fullmatch(f".{suffix}") else ""
    if not extension:
        stem = cleaned
    stem = stem[: MAX_FILENAME_CHARS - len(extension)].strip()
    return (stem or DEFAULT_ATTACHMENT_NAME) + extension


def attachment_views(attachments: Sequence[ExtractedAttachment]) -> list[dict[str, object]]:
    """Adjuntos de un turno tal como los presentan las plantillas, en su orden y numerados.

    Aquí se escapa el contenido y se sanea otra vez el nombre: lo hace quien compone el prompt,
    para que ningún punto de llamada pueda insertar el texto de un documento sin escapar.
    """
    return [
        {
            "index": index,
            "source": _attachment_source(attachment),
            "content": escape_attachment_text(attachment.text),
        }
        for index, attachment in enumerate(attachments, start=1)
    ]


def _attachment_source(attachment: ExtractedAttachment) -> str:
    """Línea que identifica un adjunto: nombre saneado, tipo y, en un PDF, sus páginas."""
    name = sanitize_filename(attachment.filename)
    kind = _ATTACHMENT_TYPE_NAMES[attachment.type]
    if attachment.pages is None:
        return f"{name} ({kind})"
    unit = "página" if attachment.pages == 1 else "páginas"
    return f"{name} ({kind}, {attachment.pages} {unit})"


def render_estimation_prompt(
    request: EstimationRequest,
    version: str = DEFAULT_ESTIMATION_PROMPT_VERSION,
    *,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> tuple[str, str]:
    """`(system, user)` de la estimación con la versión de plantillas pedida.

    Los cálculos (costes y totales de los ejemplos, formato de las tarifas) y el saneado de la
    transcripción se hacen aquí; la plantilla solo los presenta. Lanza
    `UnknownPromptVersionError` si la versión no existe.
    """
    context = _estimation_context(
        text=request.transcription,
        project_type=request.project_type,
        detail_level=request.detail_level,
        output_format=request.output_format,
        settings=settings or get_settings(),
    )
    return (loader or get_prompt_loader()).render(ESTIMATION_USE_CASE, version, context)


def render_session_prompt(
    turn: TurnRequest,
    version: str | None = None,
    *,
    project_metadata: ProjectMetadata,
    follow_up: bool,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> tuple[str, str]:
    """`(system, user)` de un turno de una sesión, con la memoria vigente del proyecto.

    `follow_up` distingue el mensaje del primer turno (la transcripción) del de los siguientes
    (un mensaje nuevo sobre el mismo proyecto). Los adjuntos del turno van en su bloque, al
    principio del mensaje de usuario. La versión por defecto es la de las sesiones
    (`SESSION_PROMPT_VERSION`). La huella registrada se calcula sin la memoria, que son datos
    del usuario: identifica la versión, la configuración y los parámetros del turno.
    """
    settings = settings or get_settings()
    context = _estimation_context(
        text=turn.transcript,
        project_type=turn.project_type,
        detail_level=turn.detail_level,
        output_format=turn.output_format,
        settings=settings,
        project_metadata=project_metadata,
        follow_up=follow_up,
        attachments=turn.attachments,
    )
    return (loader or get_prompt_loader()).render(
        ESTIMATION_USE_CASE,
        version or settings.session_prompt_version,
        context,
        fingerprint_context={**context, PROJECT_METADATA_VARIABLE: None},
    )


def render_memory_prompt(
    project_metadata: ProjectMetadata,
    message: str,
    *,
    attachments: Sequence[ExtractedAttachment] = (),
    loader: PromptLoader | None = None,
) -> tuple[str, str]:
    """`(system, user)` de la extracción de la memoria para un mensaje del usuario.

    El system prompt es estático: instrucciones, límites de cada campo y ejemplos; no contiene
    nada de la petición, así que su huella lo identifica sin exponer datos. Todo lo demás
    viaja en el mensaje de usuario: los adjuntos del turno, en el mismo bloque y con el mismo
    escapado que en la consulta de estimación; la memoria vigente, como JSON en una línea; y
    el mensaje, dentro de su bloque y con la etiqueta de cierre neutralizada. Sin adjuntos no
    hay bloque.
    """
    context = {
        "limits": _MEMORY_LIMITS,
        "memory": json.dumps(project_metadata.model_dump(), ensure_ascii=False),
        "message": neutralize_closing_tag(message),
        ATTACHMENTS_VARIABLE: attachment_views(attachments),
    }
    return (loader or get_prompt_loader()).render(
        PROJECT_MEMORY_USE_CASE, PROJECT_MEMORY_PROMPT_VERSION, context
    )


def _estimation_context(
    *,
    text: str,
    project_type: ProjectType,
    detail_level: DetailLevel,
    output_format: OutputFormat,
    settings: Settings,
    project_metadata: ProjectMetadata | None = None,
    follow_up: bool = False,
    attachments: Sequence[ExtractedAttachment] = (),
) -> dict[str, object]:
    """Contexto de las plantillas de estimación, con o sin sesión.

    `project_metadata` es nulo cuando no hay memoria o está vacía: la plantilla omite entonces
    su bloque. Sus valores llegan saneados por la fusión (`app/services/project_memory.py`).
    Los adjuntos van siempre, vacíos en la estimación sin sesión, porque las plantillas se
    renderizan con `StrictUndefined`; su texto se escapa aquí y solo aparece en el mensaje de
    usuario.
    """
    rates = settings.estimation_hourly_rates
    memory = (
        None
        if project_metadata is None or project_metadata.is_empty()
        else project_metadata.model_dump()
    )
    return {
        "project_type": project_type.value,
        "detail_level": detail_level.value,
        "output_format": output_format.value,
        "transcription": neutralize_closing_tag(text),
        "rates": [{"role": role, "amount": format_eur(rate)} for role, rate in rates.items()],
        "examples": [example_view(example, rates) for example in load_examples(rates)],
        PROJECT_METADATA_VARIABLE: memory,
        "follow_up": follow_up,
        ATTACHMENTS_VARIABLE: attachment_views(attachments),
    }
