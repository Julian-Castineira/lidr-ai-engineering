"""Endpoints de las sesiones de estimación. El prefijo /api/v1 se fija al incluir el router en
main.py.

Un turno devuelve el primer error de esta lista:

1. 413: el cuerpo declara más de 32 MiB, o el formulario los supera al leerlo. Lo lanza el
   framework (`max_body_size` de la ruta) antes de resolver ninguna dependencia.
2. 400: el cuerpo no es un formulario, no se puede leer o lleva un campo de texto de más de
   1 MiB. Los dos últimos los lanza el framework al leer el cuerpo; el primero, `require_form`,
   que es la primera dependencia de la ruta.
3. 404: la sesión no existe o ha caducado. La resuelve una dependencia, así que se adelanta a la
   validación de los campos y de los adjuntos.
4. 422 `attachment_misplaced`: hay un fichero en un campo que no es `attachments`
   (`files_in_their_field`, que depende de la sesión y de la que depende `validated_turn`).
5. 422: falta un campo o un parámetro no está en su lista (FastAPI).
6. 422: el mensaje está vacío, por debajo del mínimo o por encima del máximo.
7. 422 `attachment_not_a_file`: hay texto en `attachments`.
8. 422: el número de adjuntos y, por cada uno en orden, vacío, tamaño y extensión (el extractor,
   sin leer ningún fichero ni esperar turno).
9. 422: la firma de todos los ficheros y, después, su extracción en orden.
10. 409: la sesión ya tiene un turno en curso. Va al final (`reserved_turn`, que depende de
    la sesión y del turno validado), para que la validación no reserve el turno.

Los rechazos de adjuntos tienen el formato de la validación de FastAPI, con un único error y sin
el campo `input`: ni el nombre ni el contenido de un fichero vuelven en la respuesta.

El turno en streaming hace las mismas comprobaciones, en el mismo orden y antes de abrir el
stream. Una vez abierto, un fallo del LLM ya no es un código HTTP: es un evento `error`.
"""

import uuid
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import ExitStack, closing
from typing import Annotated, Any, Literal

import anyio
import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Request,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.sse import EventSourceResponse, ServerSentEvent
from starlette.concurrency import iterate_in_threadpool
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.config import MAX_TURN_BODY_BYTES, Settings, get_settings
from app.logging_config import bind_session
from app.prompts.loader import PromptLoader, get_prompt_loader
from app.routers.estimations import (
    ERROR_RESPONSES,
    error_detail,
    get_llm_gateway,
    http_error,
    stream_closer,
    to_response,
)
from app.schemas.estimation import (
    MIN_TRANSCRIPTION_CHARS,
    DetailLevel,
    EstimationRequest,
    OutputFormat,
    ProjectType,
)
from app.schemas.session import (
    AttachmentSummary,
    SessionErrorDetail,
    SessionErrorResponse,
    SessionErrorType,
    SessionEstimationResponse,
    SessionStateResponse,
    TurnRequest,
)
from app.services.attachments import (
    AttachmentError,
    AttachmentExtractor,
    AttachmentFile,
    RejectionReason,
)
from app.services.llm_gateway import LLMGateway
from app.services.schemas import QueryError
from app.services.session_service import TurnOutcome, run_turn, stream_turn
from app.services.sessions import Session, SessionStore

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["sesiones"])

# El turno es un formulario multipart porque el mismo endpoint recibe ficheros adjuntos.
FORM_MEDIA_TYPE = "multipart/form-data"
# Campos de texto del turno y campo de sus ficheros.
TURN_FIELDS = frozenset({"transcript", "project_type", "detail_level", "output_format"})
ATTACHMENTS_FIELD = "attachments"
# Cuerpos que el framework lee como formulario. El contrato documentado es multipart; un
# formulario urlencoded lleva los mismos campos de texto y también se puede leer.
_READABLE_FORM_MEDIA_TYPES = frozenset({FORM_MEDIA_TYPE, "application/x-www-form-urlencoded"})

# Código HTTP y mensaje de los errores propios de las sesiones.
_SESSION_ERRORS: dict[SessionErrorType, tuple[int, str]] = {
    "session_not_found": (
        status.HTTP_404_NOT_FOUND,
        "La sesión no existe o ha caducado. Crea una sesión nueva para continuar.",
    ),
    "session_busy": (
        status.HTTP_409_CONFLICT,
        "La sesión tiene un turno en curso. Espera su respuesta antes de enviar otro mensaje.",
    ),
}

NOT_FOUND_RESPONSE: dict[int | str, dict[str, Any]] = {
    404: {"model": SessionErrorResponse, "description": "La sesión no existe o ha caducado."}
}
TURN_RESPONSES: dict[int | str, dict[str, Any]] = {
    **ERROR_RESPONSES,
    400: {
        "description": (
            "El cuerpo no es un formulario, no se puede leer o lleva un campo de más de 1 MiB. "
            "Se comprueba antes que la existencia de la sesión."
        )
    },
    **NOT_FOUND_RESPONSE,
    409: {"model": SessionErrorResponse, "description": "La sesión ya tiene un turno en curso."},
    413: {
        "description": (
            "El cuerpo del turno supera los 32 MiB. Se comprueba antes que cualquier otra cosa, "
            "y el formato del cuerpo de esta respuesta no forma parte del contrato."
        )
    },
}

# El turno en streaming comparte las comprobaciones previas, pero no los fallos del LLM: con el
# stream abierto, la respuesta ya es un 200 y el fallo viaja en un evento `error`.
STREAM_TURN_RESPONSES: dict[int | str, dict[str, Any]] = {
    **{code: TURN_RESPONSES[code] for code in (400, 404, 409, 413)},
    422: {"description": "Turno o adjunto inválido (antes de abrir el stream)."},
}

# Rechazos de adjuntos que no vienen del extractor: los detecta el propio router.
_FieldRejection = Literal["attachment_misplaced", "attachment_not_a_file"]
# Nombre, en `ctx`, del límite que acompaña a cada rechazo que supera uno.
_LIMIT_NAMES: dict[str, str] = {
    "too_many_attachments": "max_files",
    "attachment_too_large": "max_bytes",
    "attachment_package_too_large": "max_bytes",
    "attachment_too_many_pages": "max_pages",
    "attachments_too_long": "max_length",
    "attachment_timeout": "timeout_s",
}
_MIB = 1024 * 1024


def session_error(error_type: SessionErrorType) -> HTTPException:
    """Error HTTP propio de las sesiones, con la misma forma que los errores del LLM."""
    status_code, message = _SESSION_ERRORS[error_type]
    detail = SessionErrorDetail(error_type=error_type, message=message)
    return HTTPException(status_code=status_code, detail=detail.model_dump())


def get_session_store(request: Request) -> SessionStore:
    """Almacén de sesiones compartido, creado en el lifespan de la aplicación."""
    store: SessionStore = request.app.state.session_store
    return store


async def current_session(
    session_id: Annotated[
        uuid.UUID, Path(description="Identificador de la sesión, devuelto al crearla.")
    ],
    store: Annotated[SessionStore, Depends(get_session_store)],
) -> Session:
    """Sesión de la ruta. Una que no existe y una caducada responden el mismo 404.

    Consultar la sesión cuenta como actividad. El campo `session` de los registros ya lo ha
    vinculado `RequestIdMiddleware` a partir de la ruta.
    """
    session = store.get(str(session_id))
    if session is None:
        raise session_error("session_not_found")
    return session


async def require_form(request: Request) -> None:
    """Responde 400 a un turno cuyo cuerpo no se declara como formulario.

    El framework lee cualquier otro cuerpo (JSON, texto o ninguno) como un formulario vacío, y
    la respuesta sería un 422 por los cuatro campos que «faltan» o un 404. Es la primera
    dependencia de la ruta: el 400 se adelanta a la sesión inexistente y a toda validación.
    """
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type not in _READABLE_FORM_MEDIA_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"El cuerpo del turno debe ser un formulario {FORM_MEDIA_TYPE}.",
        )


def get_attachment_extractor(request: Request) -> AttachmentExtractor:
    """Extractor de adjuntos compartido, creado en el lifespan de la aplicación."""
    extractor: AttachmentExtractor = request.app.state.attachment_extractor
    return extractor


def _size(max_bytes: int) -> str:
    """Tamaño para un mensaje: en MiB si es un número entero de ellos, y si no en bytes."""
    return f"{max_bytes // _MIB} MiB" if max_bytes % _MIB == 0 else f"{max_bytes} bytes"


def _rejection_message(reason: str, limit: float | None) -> str:
    """Mensaje de un rechazo: qué ha pasado y qué hacer. Nunca cita el fichero ni su nombre."""
    if reason == "too_many_attachments":
        if not limit:
            return "Este servicio no admite adjuntos: envía el turno sin ficheros."
        return f"Un turno admite como máximo {limit:g} adjuntos."
    if reason == "attachment_too_large":
        return f"El adjunto supera el máximo de {_size(int(limit or 0))} por fichero."
    if reason == "attachment_package_too_large":
        return (
            f"El documento Word ocupa, descomprimido, más del máximo de {_size(int(limit or 0))}."
        )
    if reason == "attachment_too_many_pages":
        return (
            f"El PDF tiene más páginas que el máximo de {limit:g}. Envía solo las que "
            "describen el proyecto."
        )
    if reason == "attachments_too_long":
        return (
            f"El mensaje y el texto de sus adjuntos superan el máximo de {limit:g} caracteres "
            "por turno. Envía solo las partes del documento que describen el proyecto."
        )
    if reason == "attachment_timeout":
        return (
            f"La extracción del texto de los adjuntos ha superado el plazo de {limit:g} "
            "segundos. Envía un documento más corto o más sencillo."
        )
    return _PLAIN_MESSAGES[reason]


_PLAIN_MESSAGES: dict[str, str] = {
    "attachment_misplaced": (
        "Los ficheros solo se admiten en el campo attachments: se ha recibido uno en otro campo."
    ),
    "attachment_not_a_file": (
        "El campo attachments solo admite ficheros PDF o Word (.docx), no texto."
    ),
    "attachment_empty": "El adjunto está vacío. Comprueba el fichero y vuelve a enviarlo.",
    "attachment_unsupported_type": (
        "Solo se admiten documentos PDF (.pdf) y Word (.docx), y el contenido del fichero "
        "debe corresponder a su extensión."
    ),
    "attachment_encrypted": ("El PDF está cifrado o protegido. Envía una copia sin protección."),
    "attachment_unreadable": (
        "No se ha podido leer el adjunto: puede estar dañado o superar los límites de análisis "
        "del servicio. Guárdalo de nuevo como PDF o como documento Word y vuelve a enviarlo."
    ),
    "attachment_no_text": (
        "No se ha encontrado texto en el adjunto: puede ser un documento escaneado. Envía una "
        "versión con texto seleccionable o pega su contenido en el mensaje."
    ),
}


def _attachment_rejection(
    reason: RejectionReason | _FieldRejection,
    *,
    field: str = ATTACHMENTS_FIELD,
    index: int | None = None,
    limit: float | None = None,
    cause: str | None = None,
) -> RequestValidationError:
    """422 de un adjunto, con el formato de la validación de FastAPI, y su registro.

    Es el único punto que construye estos errores: un error por respuesta, sin el campo `input`
    y con la posición del adjunto en lugar de su nombre, que puede ser un dato personal. El
    registro lleva el motivo, la posición y, si el fichero no se pudo leer, la clase del error
    de la biblioteca; nunca su mensaje, que cita valores del documento.
    """
    logged: dict[str, object] = {"reason": reason, "index": index}
    if reason == "attachment_unreadable" and cause is not None:
        logged["error"] = cause
    logger.warning("session_attachments_rejected", **logged)
    error: dict[str, object] = {
        "type": reason,
        "loc": ("body", field) if index is None else ("body", field, index),
        "msg": _rejection_message(reason, limit),
    }
    if reason in _LIMIT_NAMES and limit is not None:
        # El plazo es el único límite que no es un número entero.
        value = limit if reason == "attachment_timeout" else int(limit)
        error["ctx"] = {_LIMIT_NAMES[reason]: value}
    return RequestValidationError([error])


async def files_in_their_field(
    request: Request, session: Annotated[Session, Depends(current_session)]
) -> None:
    """Rechaza un fichero enviado en un campo que no es `attachments`.

    En `transcript`, el framework respondería con el nombre y el tamaño de la subida; en un
    campo desconocido lo ignoraría, y el usuario creería que el modelo ha leído su documento.
    Depende de la sesión, para que el 404 se adelante, y `validated_turn` depende de ella, para
    que se ejecute antes de la validación de los campos. El formulario ya lo ha leído el
    framework: aquí solo se recorre.
    """
    form = await request.form()
    for name, value in form.multi_items():
        if name != ATTACHMENTS_FIELD and isinstance(value, StarletteUploadFile):
            # El nombre de un campo desconocido lo elige quien envía: no se devuelve.
            field = name if name in TURN_FIELDS else ATTACHMENTS_FIELD
            raise _attachment_rejection("attachment_misplaced", field=field)


def _is_unselected(upload: StarletteUploadFile) -> bool:
    """Parte de fichero sin nombre y sin contenido: un campo de fichero sin seleccionar."""
    return not upload.filename and not upload.size


def _parameter_description(name: str) -> str | None:
    """La descripción de `POST /api/v1/estimate`: un solo texto para los dos contratos."""
    return EstimationRequest.model_fields[name].description


def _transcript_error(error_type: str, message: str, ctx: dict[str, int]) -> RequestValidationError:
    """422 propio con el formato de la validación de FastAPI. No lleva el campo `input`: la
    respuesta no devuelve el texto enviado."""
    return RequestValidationError(
        [{"type": error_type, "loc": ("body", "transcript"), "msg": message, "ctx": ctx}]
    )


async def validated_turn(
    session: Annotated[Session, Depends(current_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    extractor: Annotated[AttachmentExtractor, Depends(get_attachment_extractor)],
    _files_in_their_field: Annotated[None, Depends(files_in_their_field)],
    transcript: Annotated[
        str,
        Form(
            media_type=FORM_MEDIA_TYPE,
            description=(
                "Mensaje del usuario. En el primer turno es la transcripción de la reunión "
                "(50 caracteres como mínimo, salvo que el turno lleve adjuntos); en los "
                "siguientes, cualquier mensaje sobre el mismo proyecto. Máximo configurable con "
                "ESTIMATION_MAX_TRANSCRIPTION_CHARS (60.000 caracteres por defecto), que "
                "comparte con el texto de los adjuntos."
            ),
        ),
    ],
    project_type: Annotated[
        ProjectType,
        Form(media_type=FORM_MEDIA_TYPE, description=_parameter_description("project_type")),
    ],
    detail_level: Annotated[
        DetailLevel,
        Form(media_type=FORM_MEDIA_TYPE, description=_parameter_description("detail_level")),
    ],
    output_format: Annotated[
        OutputFormat,
        Form(media_type=FORM_MEDIA_TYPE, description=_parameter_description("output_format")),
    ],
    attachments: Annotated[
        # Swagger UI y algunos clientes envían el campo vacío como un valor de texto: con una
        # lista de ficheros a secas sería un 422 incomprensible.
        list[UploadFile | str],
        File(
            default_factory=list,
            media_type=FORM_MEDIA_TYPE,
            description=(
                "Documentos PDF o Word (.docx) con información del proyecto. Opcional. El "
                "servicio extrae su texto, sin reconocimiento óptico, y lo entrega al modelo "
                "junto al mensaje; no conserva los ficheros. Límites configurables: "
                "ATTACHMENTS_MAX_FILES ficheros por turno (3 por defecto), "
                "ATTACHMENTS_MAX_FILE_BYTES por fichero (5 MiB) y ATTACHMENTS_MAX_PAGES "
                "páginas por PDF (100). El texto de todos, más el mensaje, no puede superar "
                "ESTIMATION_MAX_TRANSCRIPTION_CHARS."
            ),
            # El contrato es una lista de ficheros: el texto solo se tolera si está vacío.
            json_schema_extra={"items": {"type": "string", "format": "binary"}},
        ),
    ],
) -> TurnRequest:
    """Formulario del turno ya validado: el mensaje, sin los espacios de los extremos, y el
    texto extraído de sus adjuntos.

    FastAPI comprueba que los cuatro campos están y que los parámetros tienen un valor de su
    lista. Aquí se comprueba la longitud del mensaje, que depende del turno: el primero es la
    transcripción y necesita el mínimo de `POST /api/v1/estimate`, salvo que lleve adjuntos, que
    son entonces la descripción del proyecto; los siguientes pueden ser una rectificación
    corta. Después se extraen los adjuntos, de modo que su 422 sale antes de reservar el turno.
    Depende de la sesión para que el 404 se adelante a estos 422.
    """
    text = transcript.strip()
    uploads = [
        item for item in attachments if not isinstance(item, str) and not _is_unselected(item)
    ]
    first_turn = session.state().turn_count == 0
    minimum = MIN_TRANSCRIPTION_CHARS if first_turn and not uploads else 1
    maximum = settings.estimation_max_transcription_chars
    if len(text) < minimum:
        message = (
            f"El primer mensaje de la sesión necesita al menos {minimum} caracteres."
            if first_turn
            else "El mensaje no puede estar vacío."
        )
        raise _transcript_error("string_too_short", message, {"min_length": minimum})
    if len(text) > maximum:
        raise _transcript_error(
            "string_too_long",
            f"El mensaje supera el máximo de {maximum} caracteres.",
            {"max_length": maximum},
        )
    if any(isinstance(item, str) and item.strip() for item in attachments):
        raise _attachment_rejection("attachment_not_a_file")
    files = [
        AttachmentFile(filename=upload.filename or "", size=upload.size or 0, stream=upload.file)
        for upload in uploads
    ]
    try:
        extracted = await extractor.extract(files, transcript_chars=len(text))
    except AttachmentError as exc:
        # `from None`: la causa puede citar valores del documento.
        raise _attachment_rejection(
            exc.reason, index=exc.index, limit=exc.limit, cause=exc.cause
        ) from None
    return TurnRequest(
        transcript=text,
        project_type=project_type,
        detail_level=detail_level,
        output_format=output_format,
        attachments=extracted,
    )


class TurnReservation:
    """Turno validado de una sesión que ha quedado reservada para él. Se libera una sola vez.

    `Session.end_turn()` no se puede llamar dos veces. El endpoint libera en cuanto el turno
    termina y la dependencia que entrega la reserva vuelve a intentarlo al salir, por si el
    endpoint no llegó a hacerlo.
    """

    def __init__(self, session: Session, turn: TurnRequest) -> None:
        self.turn = turn
        self._session = session
        self._held = True

    def release(self) -> None:
        if self._held:
            self._held = False
            self._session.end_turn()


async def reserved_turn(
    session: Annotated[Session, Depends(current_session)],
    turn: Annotated[TurnRequest, Depends(validated_turn)],
) -> AsyncIterator[TurnReservation]:
    """Reserva el turno de la sesión, o responde 409 si ya tiene uno en curso.

    Un turno a la vez por sesión, sin esperar: dos turnos simultáneos de una conversación son
    casi siempre un doble envío, y encolarlos duplicaría el mensaje. Depende del turno validado
    para que un turno inválido no reserve nada: el 409 es la última comprobación.

    Entrega también el turno, y los endpoints lo toman de aquí en lugar de declarar
    `validated_turn` por su cuenta: con la dependencia dos veces en el árbol, FastAPI repetiría
    en el 422 los errores de los campos del formulario, que no se cachean.

    La salida de la dependencia es la red de seguridad: libera si el endpoint no lo hizo (un
    error inesperado, o un cliente que corta un stream).
    """
    if not session.try_begin_turn():
        raise session_error("session_busy")
    reservation = TurnReservation(session, turn)
    try:
        yield reservation
    finally:
        reservation.release()


def _state_response(session: Session) -> SessionStateResponse:
    state = session.state()
    return SessionStateResponse(
        session_id=uuid.UUID(session.session_id),
        turn_count=state.turn_count,
        history_turns=state.history_turns,
        max_turns=state.max_turns,
        project_metadata=state.project_metadata,
    )


def _turn_response(
    session: Session, turn: TurnRequest, outcome: TurnOutcome
) -> SessionEstimationResponse:
    """Respuesta de un turno: la de una estimación, con sus métricas, más cómo queda la sesión
    y qué adjuntos se han usado, sin su texto."""
    return SessionEstimationResponse(
        **dict(to_response(outcome.estimation)),
        session_id=uuid.UUID(session.session_id),
        turn=outcome.turn,
        project_metadata=outcome.project_metadata,
        memory_updated=outcome.memory_updated,
        attachments=[
            AttachmentSummary(
                filename=attachment.filename,
                type=attachment.type,
                pages=attachment.pages,
                pages_without_text=attachment.pages_without_text,
                chars=attachment.chars,
            )
            for attachment in turn.attachments
        ],
    )


@router.post(
    "/sessions",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionStateResponse,
    summary="Crea una sesión de estimación vacía",
    description=(
        "No lleva cuerpo ni consulta al LLM. La sesión vive en la memoria del proceso: caduca "
        "tras `SESSION_TTL_S` segundos sin actividad y se pierde si el servicio se reinicia."
    ),
)
async def create_session(
    store: Annotated[SessionStore, Depends(get_session_store)],
) -> SessionStateResponse:
    session = store.create()
    bind_session(session.session_id)
    logger.info("session_created", active_sessions=store.active_count())
    return _state_response(session)


@router.get(
    "/sessions/{session_id}",
    response_model=SessionStateResponse,
    responses=NOT_FOUND_RESPONSE,
    summary="Estado de una sesión: contadores y memoria del proyecto",
    description="No devuelve el texto de los mensajes ni de las estimaciones.",
)
async def read_session(
    session: Annotated[Session, Depends(current_session)],
) -> SessionStateResponse:
    return _state_response(session)


@router.post(
    "/sessions/{session_id}/estimate",
    response_model=SessionEstimationResponse,
    responses=TURN_RESPONSES,
    dependencies=[Depends(require_form)],
    # Techo del cuerpo entero, ficheros incluidos: la configuración garantiza que los adjuntos
    # de un turno válido caben (ver `MAX_TURN_BODY_BYTES` en app/config.py).
    max_body_size=MAX_TURN_BODY_BYTES,
    summary="Envía un mensaje a la sesión y devuelve la estimación actualizada",
    description=(
        "Compone el prompt con la memoria vigente del proyecto y consulta al LLM con los turnos "
        "anteriores que conserva la sesión, seguidos del mensaje nuevo. El mensaje puede llevar "
        "documentos PDF o Word en `attachments`: su texto se extrae en el servicio y viaja "
        "con el mensaje, también en los turnos siguientes mientras el historial lo conserve. "
        "Un adjunto no válido se rechaza con 422 y un único error, que señala el fichero por su "
        "posición. El turno solo se guarda "
        "si se obtiene la estimación; después se actualiza la memoria con los hechos del "
        "mensaje y con lo que añadan sus adjuntos, que no pueden sustituir ni retirar nada. "
        "Las métricas (`usage`, `latency_ms`, `cost_usd` y `cache_hit`) son las de la "
        "consulta de estimación. La versión del prompt es la de las sesiones "
        "(`SESSION_PROMPT_VERSION`) y no se elige por petición."
    ),
)
async def create_session_estimation(
    session: Annotated[Session, Depends(current_session)],
    reservation: Annotated[TurnReservation, Depends(reserved_turn)],
    store: Annotated[SessionStore, Depends(get_session_store)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
) -> SessionEstimationResponse:
    turn = reservation.turn
    try:
        outcome = await run_turn(
            session, turn, store=store, gateway=gateway, settings=settings, loader=loader
        )
    finally:
        # Antes de responder: el cliente puede enviar el turno siguiente nada más recibir este.
        reservation.release()
    if isinstance(outcome, QueryError):
        raise http_error(outcome)
    return _turn_response(session, turn, outcome)


@router.post(
    "/sessions/{session_id}/estimate/stream",
    response_class=EventSourceResponse,
    responses=STREAM_TURN_RESPONSES,
    dependencies=[Depends(require_form)],
    max_body_size=MAX_TURN_BODY_BYTES,
    summary="Envía un mensaje a la sesión y devuelve la estimación en streaming (SSE)",
    description=(
        "Mismo formulario, mismo prompt y mismas comprobaciones que "
        "`POST /api/v1/sessions/{session_id}/estimate`: los errores 400, 404, 409, 413 y 422 "
        "salen antes de abrir el stream. Emite un evento `delta` por fragmento de texto (JSON) "
        "y termina con `done`, que lleva la misma respuesta que el turno sin streaming, o con "
        "`error` (`error_type` y `message`) si el LLM falla o declina; en ese caso la sesión "
        "no cambia. La memoria se actualiza y el turno se guarda después del último `delta` y "
        "antes de `done`, y la sesión queda libre para el turno siguiente antes de emitirlo. "
        "Si el cliente corta la conexión antes de que termine la estimación, el turno no se "
        "guarda; si corta con la estimación ya completa, se guarda igualmente."
    ),
)
async def stream_session_estimation(
    session: Annotated[Session, Depends(current_session)],
    # La reserva se declara antes que `stream_closer`: las dependencias salen en orden inverso,
    # así que al cortar el cliente la llamada al proveedor se cierra antes de liberar la sesión.
    reservation: Annotated[TurnReservation, Depends(reserved_turn)],
    store: Annotated[SessionStore, Depends(get_session_store)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
    closer: Annotated[ExitStack, Depends(stream_closer)],
) -> AsyncIterable[ServerSentEvent]:
    # Generador asíncrono: los fragmentos, que la pasarela produce de forma síncrona, se leen en
    # el threadpool, y el cierre del turno, que es asíncrono, se espera aquí.
    turn = reservation.turn
    stream = stream_turn(
        session, turn, store=store, gateway=gateway, settings=settings, loader=loader
    )
    # Si el cliente corta, el cierre abandona la llamada al proveedor y registra la cancelación.
    fragments = closer.enter_context(closing(iter(stream.fragments)))
    async for fragment in iterate_in_threadpool(fragments):
        yield ServerSentEvent(event="delta", data=fragment)
    # La estimación ha terminado y el cliente ya la tiene entera: el turno se guarda aunque
    # corte ahora, como en el turno sin streaming. Dentro del escudo no se emite nada.
    with anyio.CancelScope(shield=True):
        outcome = await stream.finish()
    # Antes de `done`: el cliente puede enviar el turno siguiente nada más recibirlo.
    reservation.release()
    if isinstance(outcome, QueryError):
        yield ServerSentEvent(event="error", data=error_detail(outcome))
    else:
        yield ServerSentEvent(event="done", data=_turn_response(session, turn, outcome))
