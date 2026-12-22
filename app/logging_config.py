"""Registro estructurado con structlog sobre `logging` estándar.

Los eventos de la aplicación (`structlog.get_logger(__name__)`) y los de terceros (uvicorn,
LiteLLM, httpx…) salen por el mismo handler: una línea JSON por evento en test y
production, o consola legible en development (`LOG_FORMAT` lo fuerza). El contexto por
petición (`request_id` y, en las sesiones, `session`) se añade con `structlog.contextvars`.
Nunca se registra contenido: los campos con nombre sensible se sustituyen por `[REDACTED]`
como segunda barrera, y el identificador de una sesión solo aparece abreviado.
"""

import logging
import re
import sys
import uuid
from collections.abc import MutableMapping
from typing import IO, Any, Literal

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from structlog.typing import Processor

from app.config import Settings

# A nivel DEBUG estos loggers registran el cuerpo de las peticiones (la transcripción).
SDK_LOGGERS = (
    "anthropic",
    "httpx",
    "httpx2",
    "httpcore",
    "LiteLLM",
    "LiteLLM Router",
    "LiteLLM Proxy",
)
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "messages",
        "content",
        "transcription",
        "transcript",
        "prompt",
        "system",
        "estimation",
        "history",
        "project_metadata",
        "session_id",
    }
)
REDACTED = "[REDACTED]"
# El identificador de una sesión es su única credencial: los registros solo muestran su inicio,
# que basta para seguirla y deja sin revelar 90 de los 122 bits aleatorios de un UUID versión 4.
SESSION_ID_LOG_CHARS = 8
# Carácter de un segmento de ruta: cualquiera menos los que lo terminan en una URL o en un texto.
_SEGMENT_CHAR = r"""[^/?#\s"']"""
# El segmento que sigue a `/sessions/`: sus primeros caracteres (grupo 1) y el resto.
_SESSION_PATH = re.compile(
    rf"(?<=/sessions/)({_SEGMENT_CHAR}{{{SESSION_ID_LOG_CHARS}}}){_SEGMENT_CHAR}+"
)
# Marca el handler que instala configure_logging, para no tocar los de pytest o Streamlit.
_HANDLER_FLAG = "_app_structured_logging"


def redact_sensitive(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Sustituye el valor de los campos con nombre sensible (segunda barrera de privacidad)."""
    for key in SENSITIVE_KEYS.intersection(event_dict):
        event_dict[key] = REDACTED
    return event_dict


def abbreviate_session_paths(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Recorta el identificador de sesión de las rutas `/sessions/<id>` en los valores de texto.

    Uvicorn registra la ruta completa en su línea de acceso, y una traza de error puede citarla:
    sin este recorte, cada petición dejaría escrita la credencial de la sesión.
    """
    for key, value in event_dict.items():
        if isinstance(value, str) and "/sessions/" in value:
            event_dict[key] = _SESSION_PATH.sub(r"\1", value)
    return event_dict


def resolve_format(settings: Settings) -> Literal["console", "json"]:
    if settings.log_format != "auto":
        return settings.log_format
    return "console" if settings.app_env == "development" else "json"


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_sensitive,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        # El último: también recorre el texto de las trazas que acaban de renderizarse.
        abbreviate_session_paths,
    ]


def configure_logging(settings: Settings, *, stream: IO[str] | None = None) -> None:
    """Configura structlog y el handler de la raíz. Es idempotente."""
    shared = _shared_processors()
    renderer: Processor = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if resolve_format(settings) == "json"
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        # Sin caché de loggers: structlog.testing.capture_logs no intercepta los cacheados.
        cache_logger_on_first_use=False,
    )

    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=shared,
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
        )
    )
    setattr(handler, _HANDLER_FLAG, True)

    root = logging.getLogger()
    _remove_own_handlers(root)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)

    level = logging.getLevelName(settings.log_level)
    logging.getLogger("app").setLevel(level)
    for name in SDK_LOGGERS:
        logging.getLogger(name).setLevel(max(logging.WARNING, level))
    # Uvicorn instala sus propios handlers: que pase por el de la raíz para tener un formato.
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


def reset_logging() -> None:
    """Deshace configure_logging (tests): quita su handler y restaura structlog."""
    _remove_own_handlers(logging.getLogger())
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()


def _remove_own_handlers(root: logging.Logger) -> None:
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_FLAG, False):
            root.removeHandler(handler)
            handler.close()


REQUEST_ID_HEADER = "X-Request-ID"
# Formato aceptado para un identificador recibido: evita inyectar texto en los registros.
_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")


def new_request_id() -> str:
    return uuid.uuid4().hex


def bind_session(session_id: str) -> None:
    """Añade el identificador abreviado de la sesión a los registros de la petición en curso.

    Debe llamarse desde la tarea de la petición (un endpoint o una dependencia `async`): una
    dependencia síncrona se ejecuta en un hilo con una copia del contexto y el campo no
    llegaría al resto de la petición. `RequestIdMiddleware` lo retira al terminar.
    """
    structlog.contextvars.bind_contextvars(session=session_id[:SESSION_ID_LOG_CHARS])


class RequestIdMiddleware:
    """Asocia un `request_id` a cada petición HTTP y lo devuelve en `X-Request-ID`.

    Usa el de la cabecera si tiene un formato válido y si no genera uno. Se vincula con
    `contextvars`, que llegan también a los hilos de `anyio.to_thread` y del threadpool de
    Starlette. Middleware ASGI puro: no bufferiza ni envuelve la respuesta en otra tarea.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        incoming = _header(scope, REQUEST_ID_HEADER.lower())
        valid = incoming is not None and _VALID_REQUEST_ID.fullmatch(incoming) is not None
        request_id = incoming if valid and incoming is not None else new_request_id()

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        try:
            await self._app(scope, receive, send_with_header)
        finally:
            structlog.contextvars.clear_contextvars()


def _header(scope: Scope, name: str) -> str | None:
    for key, value in scope.get("headers", []):
        if key.decode("latin-1").lower() == name:
            return str(value.decode("latin-1"))
    return None
