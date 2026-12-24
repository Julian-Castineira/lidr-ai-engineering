"""Registro estructurado con structlog sobre `logging` estándar.

Los eventos de la aplicación (`structlog.get_logger(__name__)`) y los de terceros (uvicorn,
LiteLLM, httpx…) salen por el mismo handler: una línea JSON por evento en test y
production, o consola legible en development (`LOG_FORMAT` lo fuerza). El contexto por
petición (`request_id` y, en las sesiones, `session`) se añade con `structlog.contextvars`.
Nunca se registra contenido: los campos con nombre sensible se sustituyen por `[REDACTED]`
como segunda barrera, el identificador de una sesión solo aparece abreviado, también en la
URL que registra el servidor HTTP, y las bibliotecas que citan lo que analizan (el formulario
de un turno, un PDF adjunto) no escriben sus avisos.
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
from structlog.typing import EventDict, Processor, ProcessorReturnValue, WrappedLogger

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
# El analizador de formularios cita en sus avisos bytes del cuerpo recibido (`got 65 at index
# 2`). No aportan nada que no diga ya el 400 de la respuesta, así que solo pasan sus errores.
FORM_PARSER_LOGGER = "python_multipart"
# La biblioteca de extracción de PDF cita en sus avisos y en sus errores valores del documento
# que analiza (nombres de objetos, cadenas, metadatos). No pasa ninguno: lo que hace falta para
# operar lo dice el evento session_attachments_rejected, con la clase del error.
PDF_LIBRARY_LOGGER = "pypdf"
_ABOVE_CRITICAL = logging.CRITICAL + 1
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
        "attachments",
        "filename",
    }
)
REDACTED = "[REDACTED]"
# El identificador de una sesión es su única credencial: los registros solo muestran su inicio,
# que basta para seguirla y deja sin revelar 90 de los 122 bits aleatorios de un UUID versión 4.
SESSION_ID_LOG_CHARS = 8
# Carácter de un segmento de ruta: cualquiera menos los que lo terminan en una URL o en un texto.
# También lo terminan la barra invertida y los caracteres de control, porque el recorte se hace
# sobre la línea ya renderizada y no puede llevarse el escape de una comilla ni un salto de línea.
_SEGMENT_CHAR = r"""[^/?#\s"'\\\x00-\x1f\x7f]"""
# El segmento que sigue a `/sessions/`: sus primeros caracteres (grupo 1) y el resto.
_SESSION_PATH = re.compile(
    rf"(?<=/sessions/)({_SEGMENT_CHAR}{{{SESSION_ID_LOG_CHARS}}}){_SEGMENT_CHAR}+"
)
# Un identificador con forma de UUID: 32 dígitos hexadecimales, con sus guiones o sin ellos. Lo
# delimita cualquier carácter que no sea un dígito hexadecimal, y también un escape de URL
# (`%2F`), que acaba en dos de ellos.
_HEX = "[0-9A-Fa-f]"
_UUID_SHAPED = re.compile(
    rf"(?:(?<!{_HEX})|(?<=%{_HEX}{{2}}))"
    rf"{_HEX}{{8}}(?:-?{_HEX}{{4}}){{3}}-?{_HEX}{{12}}(?!{_HEX})"
)
# El logger raíz del servidor HTTP: `uvicorn.access`, `uvicorn.error` y `uvicorn.asgi` cuelgan
# de él.
SERVER_LOGGER = "uvicorn"
# Marca el handler que instala configure_logging, para no tocar los de pytest o Streamlit.
_HANDLER_FLAG = "_app_structured_logging"


def redact_sensitive(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Sustituye el valor de los campos con nombre sensible (segunda barrera de privacidad)."""
    for key in SENSITIVE_KEYS.intersection(event_dict):
        event_dict[key] = REDACTED
    return event_dict


def abbreviate_session_paths(text: str) -> str:
    """Recorta el identificador de sesión de las rutas `/sessions/<id>` de un texto."""
    return _SESSION_PATH.sub(r"\1", text) if "/sessions/" in text else text


def _abbreviating_session_paths(renderer: Processor) -> Processor:
    """Envuelve el renderer para recortar las rutas de sesión de cada línea ya escrita.

    Uvicorn registra la ruta completa en su línea de acceso, y una traza, un valor anidado o el
    repr de un objeto pueden citarla: sin el recorte, la credencial de la sesión quedaría en los
    registros. Se aplica al texto final y no campo a campo para que no dependa de dónde ni con
    qué tipo aparece la ruta en el evento.
    """

    def render(
        logger: WrappedLogger, method_name: str, event_dict: EventDict
    ) -> ProcessorReturnValue:
        rendered = renderer(logger, method_name, event_dict)
        return abbreviate_session_paths(rendered) if isinstance(rendered, str) else rendered

    return render


def _abbreviated(match: re.Match[str]) -> str:
    return match.group(0)[:SESSION_ID_LOG_CHARS]


def abbreviate_server_identifiers(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Recorta los identificadores con forma de UUID del mensaje de los registros del servidor.

    El servidor HTTP registra la URL entera de cada petición: en la línea de acceso, en la de
    un intento de conexión WebSocket y en las trazas ASGI. El recorte de `/sessions/<id>` no
    alcanza al identificador que el cliente escribe en otro sitio (la query, una ruta mal
    escrita), así que aquí se recorta por su forma. Solo el mensaje y solo en esos registros:
    el `request_id`, que por defecto es un UUID, tiene que llegar entero para correlacionar.
    """
    name, event = event_dict.get("logger"), event_dict.get("event")
    if isinstance(name, str) and isinstance(event, str) and name.partition(".")[0] == SERVER_LOGGER:
        event_dict["event"] = _UUID_SHAPED.sub(_abbreviated, event)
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
        abbreviate_server_identifiers,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_sensitive,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]


def configure_logging(settings: Settings, *, stream: IO[str] | None = None) -> None:
    """Configura structlog y el handler de la raíz. Es idempotente."""
    shared = _shared_processors()
    renderer = _abbreviating_session_paths(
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
    logging.getLogger(FORM_PARSER_LOGGER).setLevel(logging.ERROR)
    logging.getLogger(PDF_LIBRARY_LOGGER).setLevel(_ABOVE_CRITICAL)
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
# Los separadores que admite ese formato no cuentan al buscar un identificador dentro de él.
_REQUEST_ID_SEPARATOR = re.compile(r"[._-]")


def new_request_id() -> str:
    return uuid.uuid4().hex


def _url_identifiers(scope: Scope) -> set[str]:
    """Identificadores con forma de UUID de la URL de una petición, en hexadecimal."""
    query = scope.get("query_string", b"").decode("latin-1")
    url = f"{scope.get('path', '')}?{query}"
    return {match.group(0).replace("-", "").lower() for match in _UUID_SHAPED.finditer(url)}


def _repeats_url_identifier(request_id: str, scope: Scope) -> bool:
    """Si un `X-Request-ID` contiene un identificador de la URL de su petición.

    El servidor recorta esos identificadores en la URL que registra. El `request_id` se
    escribe en todos los eventos de la petición y vuelve en la respuesta: si repitiera uno,
    el recorte no serviría de nada. Es el descuido verosímil de un cliente que correlaciona
    sus turnos con el identificador de la sesión. Se compara sin separadores ni mayúsculas.
    """
    flat = _REQUEST_ID_SEPARATOR.sub("", request_id).lower()
    return any(identifier in flat for identifier in _url_identifiers(scope))


def _accepted_request_id(scope: Scope) -> str | None:
    """El `X-Request-ID` recibido, si sirve: formato válido y sin repetir la URL."""
    incoming = _header(scope, REQUEST_ID_HEADER.lower())
    if incoming is None or _VALID_REQUEST_ID.fullmatch(incoming) is None:
        return None
    return None if _repeats_url_identifier(incoming, scope) else incoming


def bind_session(session_id: str) -> None:
    """Añade el identificador abreviado de la sesión a los registros de la petición en curso.

    `RequestIdMiddleware` lo hace con la sesión de la ruta y lo retira al terminar. Solo hay que
    llamarla al crear una sesión, cuyo identificador no viene en la ruta, y desde la tarea de la
    petición (un endpoint `async`): una función síncrona se ejecuta en un hilo con una copia del
    contexto y el campo no llegaría al resto de la petición.
    """
    structlog.contextvars.bind_contextvars(session=session_id[:SESSION_ID_LOG_CHARS])


# El segmento que sigue a `/sessions/` en la ruta de una petición.
_SESSION_SEGMENT = re.compile(r"/sessions/([^/]+)")


def session_of_path(path: str) -> str | None:
    """Identificador de sesión, en su forma canónica, de una ruta `…/sessions/<uuid>…`.

    `None` si la ruta no nombra una sesión o si el segmento no es un UUID: esa petición no
    pertenece a ninguna sesión y el endpoint la rechaza.
    """
    match = _SESSION_SEGMENT.search(path)
    if match is None:
        return None
    try:
        return str(uuid.UUID(match.group(1)))
    except ValueError:
        return None


class RequestIdMiddleware:
    """Asocia un `request_id` a cada petición HTTP y lo devuelve en `X-Request-ID`.

    Usa el de la cabecera si tiene un formato válido y no repite un identificador de la URL
    de la petición, y si no genera uno. Se vincula con `contextvars`, que llegan también a
    los hilos de `anyio.to_thread` y del threadpool de Starlette. Middleware ASGI puro: no
    bufferiza ni envuelve la respuesta en otra tarea.

    Si la ruta nombra una sesión, vincula también su identificador abreviado (`session`). Se
    hace aquí y no en el endpoint porque el framework lee el formulario de un turno antes de
    resolver sus dependencias: el 400 de un formulario ilegible se registraría sin la sesión.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        request_id = _accepted_request_id(scope) or new_request_id()

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        session_id = session_of_path(scope.get("path", ""))
        if session_id is not None:
            bind_session(session_id)
        try:
            await self._app(scope, receive, send_with_header)
        finally:
            structlog.contextvars.clear_contextvars()


def _header(scope: Scope, name: str) -> str | None:
    for key, value in scope.get("headers", []):
        if key.decode("latin-1").lower() == name:
            return str(value.decode("latin-1"))
    return None
