"""Endpoints de las sesiones de estimación. El prefijo /api/v1 se fija al incluir el router en
main.py.

Orden de los errores de un turno:

1. 400: el cuerpo no es un formulario, no se puede leer o lleva un campo de más de 1 MiB. Los dos
   últimos los lanza el framework al leer el cuerpo, antes de resolver ninguna dependencia; el
   primero, `require_form`, que es la primera dependencia de la ruta.
2. 404: la sesión no existe o ha caducado. La resuelve una dependencia, así que se adelanta a la
   validación de los campos.
3. 422: falta un campo, un parámetro no está en su lista o el mensaje está fuera de límites.
4. 409: la sesión ya tiene un turno en curso.
"""

import uuid
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Form, HTTPException, Path, Request, status
from fastapi.exceptions import RequestValidationError

from app.config import Settings, get_settings
from app.logging_config import bind_session
from app.prompts.loader import PromptLoader, get_prompt_loader
from app.routers.estimations import ERROR_RESPONSES, get_llm_gateway, http_error, to_response
from app.schemas.estimation import (
    MIN_TRANSCRIPTION_CHARS,
    DetailLevel,
    EstimationRequest,
    OutputFormat,
    ProjectType,
)
from app.schemas.session import (
    SessionErrorDetail,
    SessionErrorResponse,
    SessionErrorType,
    SessionEstimationResponse,
    SessionStateResponse,
    TurnRequest,
)
from app.services.llm_gateway import LLMGateway
from app.services.schemas import QueryError
from app.services.session_service import TurnOutcome, run_turn
from app.services.sessions import Session, SessionStore

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["sesiones"])

# El turno es un formulario multipart porque el mismo endpoint recibirá ficheros adjuntos.
FORM_MEDIA_TYPE = "multipart/form-data"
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
}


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
    transcript: Annotated[
        str,
        Form(
            media_type=FORM_MEDIA_TYPE,
            description=(
                "Mensaje del usuario. En el primer turno es la transcripción de la reunión "
                "(50 caracteres como mínimo); en los siguientes, cualquier mensaje sobre el "
                "mismo proyecto. Máximo configurable con ESTIMATION_MAX_TRANSCRIPTION_CHARS "
                "(60.000 caracteres por defecto)."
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
) -> TurnRequest:
    """Formulario del turno ya validado, con el mensaje sin los espacios de los extremos.

    FastAPI comprueba que los cuatro campos están y que los parámetros tienen un valor de su
    lista. Aquí se comprueba la longitud del mensaje, que depende del turno: el primero es la
    transcripción y necesita el mínimo de `POST /api/v1/estimate`; los siguientes pueden ser una
    rectificación corta. Depende de la sesión para que el 404 se adelante a estos 422.
    """
    text = transcript.strip()
    first_turn = session.state().turn_count == 0
    minimum = MIN_TRANSCRIPTION_CHARS if first_turn else 1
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
    return TurnRequest(
        transcript=text,
        project_type=project_type,
        detail_level=detail_level,
        output_format=output_format,
    )


def _state_response(session: Session) -> SessionStateResponse:
    state = session.state()
    return SessionStateResponse(
        session_id=uuid.UUID(session.session_id),
        turn_count=state.turn_count,
        history_turns=state.history_turns,
        max_turns=state.max_turns,
        project_metadata=state.project_metadata,
    )


def _turn_response(session: Session, outcome: TurnOutcome) -> SessionEstimationResponse:
    """Respuesta de un turno: la de una estimación, con sus métricas, más cómo queda la sesión."""
    return SessionEstimationResponse(
        **dict(to_response(outcome.estimation)),
        session_id=uuid.UUID(session.session_id),
        turn=outcome.turn,
        project_metadata=outcome.project_metadata,
        memory_updated=outcome.memory_updated,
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
    summary="Envía un mensaje a la sesión y devuelve la estimación actualizada",
    description=(
        "Compone el prompt con la memoria vigente del proyecto y consulta al LLM con los turnos "
        "anteriores que conserva la sesión, seguidos del mensaje nuevo. El turno solo se guarda "
        "si se obtiene la estimación; después se actualiza la memoria con los hechos del "
        "mensaje. Las métricas (`usage`, `latency_ms`, `cost_usd` y `cache_hit`) son las de la "
        "consulta de estimación. La versión del prompt es la de las sesiones "
        "(`SESSION_PROMPT_VERSION`) y no se elige por petición."
    ),
)
async def create_session_estimation(
    session: Annotated[Session, Depends(current_session)],
    turn: Annotated[TurnRequest, Depends(validated_turn)],
    store: Annotated[SessionStore, Depends(get_session_store)],
    gateway: Annotated[LLMGateway, Depends(get_llm_gateway)],
    settings: Annotated[Settings, Depends(get_settings)],
    loader: Annotated[PromptLoader, Depends(get_prompt_loader)],
) -> SessionEstimationResponse:
    # Un turno a la vez por sesión, sin esperar: dos turnos simultáneos de una conversación son
    # casi siempre un doble envío, y encolarlos duplicaría el mensaje.
    if not session.try_begin_turn():
        raise session_error("session_busy")
    try:
        outcome = await run_turn(
            session, turn, store=store, gateway=gateway, settings=settings, loader=loader
        )
    finally:
        session.end_turn()
    if isinstance(outcome, QueryError):
        raise http_error(outcome)
    return _turn_response(session, outcome)
