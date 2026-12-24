"""Turno de una sesión de estimación: compone el prompt, consulta al LLM y guarda el turno.

Un turno consulta primero la estimación (system prompt con la memoria vigente, historial de la
sesión y mensaje nuevo) y, si la obtiene, extrae los hechos para actualizar la memoria: una
consulta para el mensaje y, si el turno lleva adjuntos, otra para lo que estos aportan, que
solo puede añadir. La sesión se modifica en un único punto, al final: un turno que falla la
deja exactamente como estaba.

`run_turn` devuelve la estimación completa y `stream_turn` la entrega por fragmentos. Los dos
preparan el mismo prompt y terminan en el mismo guardado; solo cambia cómo se consulta la
estimación.
"""

from dataclasses import dataclass, field

import structlog

from app.config import Settings, get_settings
from app.prompts.loader import PromptLoader, render_session_prompt
from app.schemas.session import ProjectMetadata, TurnRequest
from app.services.estimation_service import (
    EstimationOutcome,
    EstimationStream,
    query_estimation,
    stream_estimation,
)
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import (
    changed_fields,
    extract_update,
    merge,
    merge_additions,
    with_title_name,
)
from app.services.schemas import ChatMessage, QueryError
from app.services.sessions import Session, SessionState, SessionStore

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class TurnOutcome:
    """Turno completado: la estimación con sus métricas y cómo queda la sesión."""

    estimation: EstimationOutcome
    turn: int
    # Fuera del repr: son datos del usuario y no deben acabar en un registro.
    project_metadata: ProjectMetadata = field(repr=False)
    memory_updated: bool


@dataclass(frozen=True)
class _PreparedTurn:
    """Lo que un turno fija antes de consultar: el estado del que parte y su prompt."""

    version: str
    before: SessionState
    # Fuera del repr: el prompt lleva la memoria, el historial y el mensaje del usuario.
    system: str = field(repr=False)
    user: str = field(repr=False)
    messages: list[ChatMessage] = field(repr=False)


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
    prepared = _prepare_turn(session, turn, settings, loader)
    outcome = await query_estimation(
        prepared.messages, system=prepared.system, version=prepared.version, gateway=gateway
    )
    if isinstance(outcome, QueryError):
        return outcome
    return await _complete_turn(
        session,
        turn,
        prepared,
        outcome,
        store=store,
        gateway=gateway,
        settings=settings,
        loader=loader,
    )


class TurnStream:
    """Turno en streaming: los fragmentos de la estimación y, al agotarlos, su cierre.

    `fragments` se itera una vez. `finish()` hace con la estimación terminada lo mismo que
    `run_turn`: actualiza la memoria y guarda el turno, o devuelve el `QueryError` sin
    tocar la sesión. Si los fragmentos no se han agotado (el cliente cortó), no hay
    estimación que guardar y `finish()` devuelve un error sin consultar nada.
    """

    def __init__(
        self,
        session: Session,
        turn: TurnRequest,
        prepared: _PreparedTurn,
        fragments: EstimationStream,
        *,
        store: SessionStore,
        gateway: LLMGateway,
        settings: Settings,
        loader: PromptLoader | None,
    ) -> None:
        self._session = session
        self._turn = turn
        self._prepared = prepared
        self._fragments = fragments
        self._store = store
        self._gateway = gateway
        self._settings = settings
        self._loader = loader
        self._result: TurnOutcome | QueryError | None = None

    @property
    def fragments(self) -> EstimationStream:
        return self._fragments

    async def finish(self) -> TurnOutcome | QueryError:
        """Cierra el turno. Llamarlo otra vez devuelve el mismo resultado sin repetir nada."""
        if self._result is None:
            self._result = await self._finish()
        return self._result

    async def _finish(self) -> TurnOutcome | QueryError:
        outcome = self._fragments.outcome
        if outcome is None:
            return QueryError(error="El stream no terminó.", error_type="api")
        if isinstance(outcome, QueryError):
            return outcome
        return await _complete_turn(
            self._session,
            self._turn,
            self._prepared,
            outcome,
            store=self._store,
            gateway=self._gateway,
            settings=self._settings,
            loader=self._loader,
        )


def stream_turn(
    session: Session,
    turn: TurnRequest,
    *,
    store: SessionStore,
    gateway: LLMGateway,
    settings: Settings | None = None,
    loader: PromptLoader | None = None,
) -> TurnStream:
    """Como `run_turn`, pero en streaming: mismo prompt, misma clave de caché y mismo guardado.

    Quien llama debe tener reservada la sesión hasta que `finish()` termine o se abandonen
    los fragmentos.
    """
    settings = settings or get_settings()
    prepared = _prepare_turn(session, turn, settings, loader)
    fragments = stream_estimation(
        prepared.messages, system=prepared.system, version=prepared.version, gateway=gateway
    )
    return TurnStream(
        session,
        turn,
        prepared,
        fragments,
        store=store,
        gateway=gateway,
        settings=settings,
        loader=loader,
    )


def _prepare_turn(
    session: Session, turn: TurnRequest, settings: Settings, loader: PromptLoader | None
) -> _PreparedTurn:
    """Compone el prompt del turno con la memoria vigente y el historial de la sesión."""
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
    return _PreparedTurn(
        version=version,
        before=before,
        system=system,
        user=user,
        messages=[*session.messages(), new_message],
    )


async def _complete_turn(
    session: Session,
    turn: TurnRequest,
    prepared: _PreparedTurn,
    outcome: EstimationOutcome,
    *,
    store: SessionStore,
    gateway: LLMGateway,
    settings: Settings,
    loader: PromptLoader | None,
) -> TurnOutcome:
    """Actualiza la memoria y guarda el turno de una estimación ya obtenida."""
    before = prepared.before
    estimation = outcome.result.content
    memory = await _updated_memory(
        before.project_metadata, turn, estimation, gateway, settings, loader
    )
    changed = changed_fields(before.project_metadata, memory)
    # Único punto de guardado del turno: mensaje tal como se envió, estimación y memoria.
    after = session.commit_turn(
        user_message=prepared.user, estimation=estimation, project_metadata=memory
    )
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
