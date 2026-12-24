"""Aplicación FastAPI: une configuración, registro, pasarela del LLM, sesiones y routers.

Arranque: `uv run uvicorn app.main:app --reload` (documentación en /docs).
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from pydantic import BaseModel

from app import __version__
from app.config import AppEnv, Settings, api_key_variable, get_settings
from app.context.examples import load_examples
from app.logging_config import SDK_LOGGERS, RequestIdMiddleware, configure_logging
from app.prompts.loader import (
    ATTACHMENTS_VARIABLE,
    ESTIMATION_USE_CASE,
    PROJECT_MEMORY_PROMPT_VERSION,
    PROJECT_MEMORY_USE_CASE,
    PROJECT_METADATA_VARIABLE,
    PromptLoader,
    UnknownPromptVersionError,
    get_prompt_loader,
)
from app.routers import estimations, sessions
from app.services.attachments import AttachmentExtractor
from app.services.llm_gateway import LLMGateway
from app.services.sessions import build_session_store

__all__ = ["SDK_LOGGERS", "app"]

DESCRIPTION = """
Estimador de proyectos de software con arquitectura **CAG** (Cache-Augmented Generation):
recibe la transcripción de una reunión con un cliente y devuelve una estimación en Markdown
(tareas, horas, costes, equipo y duración) generada por un LLM con ejemplos y tarifas
precargados en el contexto. Sin base de datos ni retrieval.

Las **sesiones de estimación** (`/api/v1/sessions`) encadenan varios mensajes sobre un mismo
proyecto. Cada turno lleva los turnos anteriores que caben en una ventana deslizante y una
memoria del proyecto (nombre, equipo, tecnologías, alcance, restricciones y opciones
descartadas) que se actualiza con cada mensaje y con sus adjuntos, y sobrevive a la ventana.
Un turno se puede pedir también en streaming (`…/estimate/stream`, Server-Sent Events).
Las sesiones viven en la memoria del proceso: caducan por inactividad y se pierden al
reiniciar el servicio.

Cada respuesta lleva la cabecera `X-Request-ID` (la recibida, si es válida, o una generada),
que también identifica todos los eventos de registro de la petición.
"""


def _check_session_prompts(loader: PromptLoader, settings: Settings) -> None:
    """Comprueba las plantillas que usan las sesiones: las de sus turnos y las de extracción.

    La versión de los turnos debe existir y su system prompt debe recibir la memoria del
    proyecto: con una versión sin ella (la `v3`), las sesiones funcionarían sin memoria y sin
    dar ningún error. Por lo mismo, si los turnos admiten adjuntos, su mensaje de usuario debe
    recibirlos: con una versión sin ellos, los ficheros se aceptarían y se validarían, pero su
    texto no llegaría al modelo. La versión del prompt de extracción es una constante del
    código, así que su ausencia es un fallo del despliegue y no de la configuración.
    """
    version = settings.session_prompt_version
    try:
        variables = loader.template_variables(ESTIMATION_USE_CASE, version)
    except UnknownPromptVersionError as exc:
        raise RuntimeError(f"SESSION_PROMPT_VERSION no es válida: {exc}") from exc
    if PROJECT_METADATA_VARIABLE not in variables:
        raise RuntimeError(
            f"SESSION_PROMPT_VERSION no es válida: el system prompt de la versión «{version}» "
            f"no usa la memoria del proyecto (variable {PROJECT_METADATA_VARIABLE})."
        )
    if settings.attachments_max_files > 0 and ATTACHMENTS_VARIABLE not in loader.template_variables(
        ESTIMATION_USE_CASE, version, "user.j2"
    ):
        raise RuntimeError(
            f"SESSION_PROMPT_VERSION no es válida: el mensaje de usuario de la versión "
            f"«{version}» no usa los adjuntos (variable {ATTACHMENTS_VARIABLE}) y "
            f"ATTACHMENTS_MAX_FILES es {settings.attachments_max_files}. Usa una versión que "
            "los incluya o desactiva los adjuntos con ATTACHMENTS_MAX_FILES=0."
        )
    try:
        loader.check_version(PROJECT_MEMORY_USE_CASE, PROJECT_MEMORY_PROMPT_VERSION)
    except UnknownPromptVersionError as exc:
        raise RuntimeError(f"Faltan las plantillas de extracción de la memoria: {exc}") from exc


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Misma fuente de configuración que los endpoints (incluidos los overrides de los tests).
    settings = app.dependency_overrides.get(get_settings, get_settings)()
    if settings.api_key_for(settings.provider) is None:
        variable = api_key_variable(settings.provider)
        raise RuntimeError(f"Falta la variable {variable}: configúrala en .env para arrancar.")
    # Todos los roles de los ejemplos deben tener tarifa: mejor no arrancar que dar 500.
    load_examples(settings.estimation_hourly_rates)
    # La versión por defecto debe existir: si no, todas las estimaciones fallarían.
    loader = app.dependency_overrides.get(get_prompt_loader, get_prompt_loader)()
    try:
        loader.check_version(ESTIMATION_USE_CASE, settings.estimation_prompt_version)
    except UnknownPromptVersionError as exc:
        raise RuntimeError(f"ESTIMATION_PROMPT_VERSION no es válida: {exc}") from exc
    _check_session_prompts(loader, settings)
    # Después del arranque de uvicorn, para que sus loggers también pasen por el formato común.
    configure_logging(settings)

    # Construye la cadena de modelos y avisa de los respaldos sin clave. LiteLLM no tiene un
    # cliente persistente que cerrar.
    app.state.llm_gateway = LLMGateway.from_settings(settings)
    # Las sesiones viven en la memoria de este proceso: cada arranque empieza sin ninguna, y
    # el servicio debe ejecutarse con un solo worker (ver app/services/sessions.py).
    app.state.session_store = build_session_store(settings)
    # Extrae el texto de los adjuntos de los turnos, con los límites de la configuración y dos
    # extracciones a la vez como mucho (ver app/services/attachments.py).
    app.state.attachment_extractor = AttachmentExtractor.from_settings(settings)
    yield


app = FastAPI(
    title="Estimador CAG",
    description=DESCRIPTION,
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(RequestIdMiddleware)
# El prefijo de versión se define solo aquí, no en el router.
app.include_router(estimations.router, prefix="/api/v1")
app.include_router(sessions.router, prefix="/api/v1")


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: AppEnv


@app.get("/health", response_model=HealthResponse, tags=["salud"])
async def health(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    """Estado del servicio. No consulta al LLM."""
    return HealthResponse(status="healthy", version=__version__, environment=settings.app_env)
