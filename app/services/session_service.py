"""Turno de una sesión de estimación: compone el prompt, consulta al LLM y guarda el turno.

Un turno consulta primero la estimación (system prompt con la memoria vigente, historial de la
sesión y mensaje nuevo) y, si la obtiene, extrae los hechos para actualizar la memoria: una
consulta para el mensaje y, si el turno lleva adjuntos, otra para lo que estos aportan, que
solo puede añadir. La sesión se modifica en un único punto, al final: un turno que falla la
deja exactamente como estaba.
"""

from dataclasses import dataclass, field

import structlog

from app.config import Settings, get_settings
from app.prompts.loader import PromptLoader, render_session_prompt
from app.schemas.session import ProjectMetadata, TurnRequest
from app.services.estimation_service import EstimationOutcome, query_estimation
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import (
    changed_fields,
    extract_update,
    merge,
    merge_additions,
    with_title_name,
)
from app.services.schemas import ChatMessage, QueryError
from app.services.sessions import Session, SessionStore

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class TurnOutcome:
    """Turno completado: la estimación con sus métricas y cómo queda la sesión."""

    estimation: EstimationOutcome
    turn: int
    # Fuera del repr: son datos del usuario y no deben acabar en un registro.
    project_metadata: ProjectMetadata = field(repr=False)
    memory_updated: bool


async def run_turn(
    session: Session,
    turn: TurnRequest,
    *,
    store: SessionStore,
    gateway: LLMGateway,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> TurnOutcome | QueryError:
    """Ejecuta un turno de `session` y lo guarda solo si se obtiene la estimación.

    Quien llama debe tener reservada la sesión con `Session.try_begin_turn()`: con el turno
    reservado, el estado que se lee al empezar sigue vigente al guardar.

    Si la estimación falla devuelve el `QueryError` y no toca la sesión ni consulta la
    extracción. Si falla una extracción, el turno se guarda igual y la memoria no incorpora
    los hechos de esa consulta. Toda estimación obtenida se guarda, también la truncada: el
    historial refleja lo que el cliente ha recibido.
    """
    settings = settings or get_settings()
    version = settings.session_prompt_version
    before = session.state()
    system, user = render_session_prompt(
        turn,
        version,
        project_metadata=before.project_metadata,
        # El primer mensaje es la transcripción; los siguientes, mensajes sobre el mismo proyecto.
        follow_up=before.turn_count > 0,
        settings=settings,
        loader=loader,
    )
    new_message: ChatMessage = {"role": "user", "content": user}
    outcome = await query_estimation(
        [*session.messages(), new_message], system=system, version=version, gateway=gateway
    )
    if isinstance(outcome, QueryError):
        return outcome

    estimation = outcome.result.content
    memory = await _updated_memory(
        before.project_metadata, turn, estimation, gateway, settings, loader
    )
    changed = changed_fields(before.project_metadata, memory)
    # Único punto de guardado del turno: mensaje tal como se envió, estimación y memoria.
    after = session.commit_turn(user_message=user, estimation=estimation, project_metadata=memory)
    store.save(session)
    logger.info(
        "session_turn_completed",
        turn=after.turn_count,
        history_turns=after.history_turns,
        history_chars=after.history_chars,
        memory_updated=bool(changed),
        changed_fields=changed,
    )
    return TurnOutcome(
        estimation=outcome,
        turn=after.turn_count,
        project_metadata=memory,
        memory_updated=bool(changed),
    )


async def _updated_memory(
    current: ProjectMetadata,
    turn: TurnRequest,
    estimation: str,
    gateway: LLMGateway,
    settings: Settings,
    loader: PromptLoader | None,
) -> ProjectMetadata:
    """Memoria tras el turno: los hechos de su mensaje y de sus adjuntos y, si falta, el nombre
    del título.

    Con adjuntos hay dos extracciones, una detrás de otra y las dos sobre la memoria anterior
    al turno. La primera lee solo el mensaje y se aplica sin limitaciones: es la única con
    autoridad para retirar o sustituir, y no recibe nada que proceda de los documentos de
    este turno. La segunda lee los documentos y su resultado solo se añade, después, a la
    memoria que deja el mensaje: un documento puede venir de un tercero y no debe poder
    retirar ni sustituir lo que fijó el usuario, ni reponer lo que acaba de retirar, obedezca
    o no el modelo a lo que diga. Si una falla, se aplica la otra.

    Ninguna recibe el mensaje renderizado ni la estimación, de la que solo se usa el título,
    después de aplicar lo que diga el usuario.
    """
    update = await extract_update(
        current, turn.transcript, gateway=gateway, settings=settings, loader=loader
    )
    memory = current if update is None else merge(current, update)
    if turn.attachments:
        additions = await extract_update(
            current,
            turn.transcript,
            attachments=turn.attachments,
            gateway=gateway,
            settings=settings,
            loader=loader,
        )
        if additions is not None:
            memory = merge_additions(memory, additions, retracted=update)
    return with_title_name(memory, estimation)
