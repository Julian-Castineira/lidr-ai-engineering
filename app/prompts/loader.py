"""Único punto donde el servicio toca las plantillas de prompts.

Cada caso de uso tiene una carpeta con una subcarpeta por versión (`<caso>/v<N>/`) que contiene
`system.j2`, `user.j2` y `examples.j2` (incluida desde el system). Una versión publicada no se
edita: un cambio de contenido crea la siguiente.

La versión puede llegar de una petición HTTP y acaba formando parte de una ruta, así que se
comprueba contra las carpetas existentes antes de cargar ninguna plantilla. Los valores del
contexto se insertan tal cual (sin autoescape) y nunca se compilan como plantilla.
"""

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path

import structlog
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app.config import DEFAULT_ESTIMATION_PROMPT_VERSION, Settings, get_settings
from app.context.examples import example_view, format_eur, load_examples
from app.schemas.estimation import EstimationRequest

logger = structlog.get_logger(__name__)

TEMPLATE_FILES = ("system.j2", "user.j2", "examples.j2")
VERSION_PATTERN = re.compile(r"v[1-9][0-9]*")
PROMPTS_DIR = Path(__file__).resolve().parent

ESTIMATION_USE_CASE = "estimation"
TRANSCRIPTION_TAG = "transcripcion"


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
        self._env = Environment(
            loader=FileSystemLoader(root, encoding="utf-8"),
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

    def render(self, use_case: str, version: str, context: Mapping[str, object]) -> tuple[str, str]:
        """System prompt y mensaje de usuario de la versión pedida, con su evento de registro.

        Registra la huella del system prompt, nunca su texto ni nada derivado del mensaje de
        usuario (que contiene los datos de la petición).
        """
        self.check_version(use_case, version)
        system = self._env.get_template(f"{use_case}/{version}/system.j2").render(context)
        user = self._env.get_template(f"{use_case}/{version}/user.j2").render(context)
        logger.info(
            "prompt_rendered",
            template=use_case,
            prompt_version=version,
            system_sha256=hashlib.sha256(system.encode("utf-8")).hexdigest(),
        )
        return system, user


_default_loader = PromptLoader()


def get_prompt_loader() -> PromptLoader:
    """Loader de las plantillas del repositorio, compartido por todo el proceso."""
    return _default_loader


def neutralize_closing_tag(text: str) -> str:
    """Evita que la etiqueta de cierre dentro del texto cierre el bloque antes de tiempo."""
    return text.replace(f"</{TRANSCRIPTION_TAG}>", f"</ {TRANSCRIPTION_TAG}>")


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
    settings = settings or get_settings()
    rates = settings.estimation_hourly_rates
    context = {
        "project_type": request.project_type.value,
        "detail_level": request.detail_level.value,
        "output_format": request.output_format.value,
        "transcription": neutralize_closing_tag(request.transcription),
        "rates": [{"role": role, "amount": format_eur(rate)} for role, rate in rates.items()],
        "examples": [example_view(example, rates) for example in load_examples(rates)],
    }
    return (loader or get_prompt_loader()).render(ESTIMATION_USE_CASE, version, context)
