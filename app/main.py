"""Aplicación FastAPI: une configuración, registro, pasarela del LLM y routers.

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
from app.prompts.loader import ESTIMATION_USE_CASE, UnknownPromptVersionError, get_prompt_loader
from app.routers import estimations
from app.services.llm_gateway import LLMGateway

__all__ = ["SDK_LOGGERS", "app"]

DESCRIPTION = """
Estimador de proyectos de software con arquitectura **CAG** (Cache-Augmented Generation):
recibe la transcripción de una reunión con un cliente y devuelve una estimación en Markdown
(tareas, horas, costes, equipo y duración) generada por un LLM con ejemplos y tarifas
precargados en el contexto. Sin base de datos ni retrieval.

Cada respuesta lleva la cabecera `X-Request-ID` (la recibida, si es válida, o una generada),
que también identifica todos los eventos de registro de la petición.
"""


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
    # Después del arranque de uvicorn, para que sus loggers también pasen por el formato común.
    configure_logging(settings)

    # Construye la cadena de modelos y avisa de los respaldos sin clave. LiteLLM no tiene un
    # cliente persistente que cerrar.
    app.state.llm_gateway = LLMGateway.from_settings(settings)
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


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: AppEnv


@app.get("/health", response_model=HealthResponse, tags=["salud"])
async def health(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    """Estado del servicio. No consulta al LLM."""
    return HealthResponse(status="healthy", version=__version__, environment=settings.app_env)
