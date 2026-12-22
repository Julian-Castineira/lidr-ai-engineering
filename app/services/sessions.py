"""Estado de las sesiones de estimación: historial acotado, sesión y almacén en memoria.

Una sesión es una conversación sobre un mismo proyecto. Guarda los turnos completados dentro de
una ventana (`ConversationHistory`), la memoria del proyecto y cuántos turnos lleva.

Las sesiones viven en la memoria del proceso (`InMemorySessionStore`). Se acepta que sean
volátiles porque:

- el ejercicio pide un diccionario en memoria en esta fase;
- una sesión es una conversación de minutos: perderla al reiniciar cuesta repetir un mensaje;
- no guarda ningún dato que deba sobrevivir al proceso.

La consecuencia es que las sesiones se pierden al reiniciar el servicio y no se comparten entre
procesos: el servicio debe ejecutarse con un solo worker. `SessionStore` aísla el almacenamiento:
`save()` marca el único punto de guardado de un turno, donde un backend compartido serializaría
la sesión. El candado de turno es local al proceso; con un backend compartido habría que
sustituirlo por uno distribuido.
"""

import threading
import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.config import Settings
from app.schemas.session import ProjectMetadata
from app.services.schemas import ChatMessage


@dataclass(frozen=True)
class _Turn:
    """Turno completado: el mensaje de usuario tal como se envió al modelo y su estimación."""

    # Fuera del repr: el contenido de la conversación no debe acabar en un registro.
    user_message: str = field(repr=False)
    estimation: str = field(repr=False)

    @property
    def chars(self) -> int:
        return len(self.user_message) + len(self.estimation)


class ConversationHistory:
    """Ventana deslizante de turnos completos, con un máximo de turnos y otro de caracteres.

    Guarda turnos enteros (mensaje de usuario y estimación), así que la lista de mensajes es
    siempre una alternancia que empieza por el usuario: la ventana nunca deja una respuesta sin
    su pregunta. El system prompt no forma parte del historial: se genera en cada turno y la
    ventana no puede descartarlo.

    No es seguro entre hilos por sí mismo: `Session` lo protege con su candado.
    """

    def __init__(self, max_turns: int, max_chars: int) -> None:
        self._max_turns = max_turns
        self._max_chars = max_chars
        self._turns: deque[_Turn] = deque()
        self._chars = 0

    def __len__(self) -> int:
        """Número de turnos que conserva."""
        return len(self._turns)

    @property
    def max_turns(self) -> int:
        return self._max_turns

    @property
    def chars(self) -> int:
        """Caracteres que ocupan los mensajes y las estimaciones que conserva."""
        return self._chars

    def append_turn(self, user_message: str, estimation: str) -> None:
        """Añade un turno y descarta los más antiguos mientras se supere algún límite.

        El turno recién añadido se conserva siempre, aunque él solo supere el presupuesto de
        caracteres: es lo que el cliente acaba de recibir.
        """
        turn = _Turn(user_message, estimation)
        self._turns.append(turn)
        self._chars += turn.chars
        while len(self._turns) > 1 and (
            len(self._turns) > self._max_turns or self._chars > self._max_chars
        ):
            self._chars -= self._turns.popleft().chars

    def to_messages_list(self) -> list[ChatMessage]:
        """Mensajes de los turnos conservados, en orden; una lista nueva en cada llamada."""
        messages: list[ChatMessage] = []
        for turn in self._turns:
            messages.append({"role": "user", "content": turn.user_message})
            messages.append({"role": "assistant", "content": turn.estimation})
        return messages


@dataclass(frozen=True)
class SessionState:
    """Foto coherente de una sesión en un instante, sin el contenido del historial."""

    turn_count: int
    history_turns: int
    history_chars: int
    max_turns: int
    # Fuera del repr: son datos del usuario y no deben acabar en un registro.
    project_metadata: ProjectMetadata = field(repr=False)


class Session:
    """Una conversación de estimación: historial, memoria del proyecto y contador de turnos.

    `commit_turn()` es el único método que la modifica, y lo hace bajo un candado interno: una
    lectura del estado nunca ve un turno a medias. El candado de turno (`try_begin_turn()` y
    `end_turn()`) es otro: impide que dos turnos de la misma sesión se procesen a la vez, sin
    bloquear las lecturas.
    """

    def __init__(self, session_id: str, history: ConversationHistory) -> None:
        self._session_id = session_id
        self._history = history
        self._project_metadata = ProjectMetadata()
        self._turn_count = 0
        self._state_lock = threading.Lock()
        # threading.Lock y no asyncio.Lock: el turno en streaming se ejecuta en un hilo, y puede
        # cerrarlo un hilo distinto del que lo abrió.
        self._turn_lock = threading.Lock()

    @property
    def session_id(self) -> str:
        return self._session_id

    def state(self) -> SessionState:
        """Contadores y memoria vigentes, leídos de una vez."""
        with self._state_lock:
            return self._snapshot()

    def messages(self) -> list[ChatMessage]:
        """Mensajes del historial que acompañan a la consulta del turno siguiente."""
        with self._state_lock:
            return self._history.to_messages_list()

    def try_begin_turn(self) -> bool:
        """Reserva la sesión para un turno sin esperar; falso si ya hay uno en curso."""
        return self._turn_lock.acquire(blocking=False)

    def end_turn(self) -> None:
        """Libera la sesión. Solo debe llamarlo quien obtuvo verdadero de `try_begin_turn()`."""
        self._turn_lock.release()

    def commit_turn(
        self, *, user_message: str, estimation: str, project_metadata: ProjectMetadata
    ) -> SessionState:
        """Guarda un turno completado, con la memoria que deja, y devuelve el estado nuevo.

        `user_message` es el mensaje tal como se envió al modelo, ya renderizado: así la
        repetición es idéntica y la clave de caché de los turnos siguientes es estable.
        """
        with self._state_lock:
            self._history.append_turn(user_message, estimation)
            self._project_metadata = project_metadata
            self._turn_count += 1
            return self._snapshot()

    def _snapshot(self) -> SessionState:
        return SessionState(
            turn_count=self._turn_count,
            history_turns=len(self._history),
            history_chars=self._history.chars,
            max_turns=self._history.max_turns,
            project_metadata=self._project_metadata,
        )


class SessionStore(Protocol):
    """Almacén de sesiones. Crear, consultar y guardar cuentan como actividad de la sesión."""

    def create(self) -> Session:
        """Crea una sesión vacía con un identificador nuevo."""
        ...

    def get(self, session_id: str) -> Session | None:
        """La sesión con ese identificador, o `None` si no existe o ha caducado."""
        ...

    def save(self, session: Session) -> None:
        """Guarda la sesión tras un turno, aunque el almacén la hubiera descartado."""
        ...

    def active_count(self) -> int:
        """Número de sesiones que no han caducado."""
        ...


def _new_session_id() -> str:
    return str(uuid.uuid4())


class InMemorySessionStore:
    """Sesiones en un diccionario del proceso, con caducidad por inactividad y un máximo.

    Al superar el máximo descarta la sesión de actividad más antigua en lugar de rechazar la
    creación: con el rechazo, una sola ráfaga de creaciones dejaría a todos sin poder abrir
    sesiones durante el TTL. Es el patrón de `InMemoryCache`, con el reloj y el generador de
    identificadores inyectables para los tests.
    """

    def __init__(
        self,
        *,
        max_sessions: int,
        ttl_s: int,
        max_turns: int,
        max_history_chars: int,
        clock: Callable[[], float] = time.monotonic,
        id_factory: Callable[[], str] = _new_session_id,
    ) -> None:
        self._max_sessions = max_sessions
        self._ttl_s = ttl_s
        self._max_turns = max_turns
        self._max_history_chars = max_history_chars
        self._clock = clock
        self._id_factory = id_factory
        # Ordenado por última actividad: la primera sesión es la que antes caduca y la que se
        # descarta al superar el máximo.
        self._sessions: OrderedDict[str, tuple[float, Session]] = OrderedDict()
        # Los endpoints síncronos y el turno en streaming se ejecutan en hilos.
        self._lock = threading.Lock()

    @property
    def max_sessions(self) -> int:
        return self._max_sessions

    @property
    def ttl_s(self) -> int:
        return self._ttl_s

    def create(self) -> Session:
        session = Session(
            self._id_factory(), ConversationHistory(self._max_turns, self._max_history_chars)
        )
        with self._lock:
            self._drop_expired()
            self._touch(session)
        return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return None
            expires_at, session = entry
            if self._clock() >= expires_at:
                del self._sessions[session_id]
                return None
            self._touch(session)
            return session

    def save(self, session: Session) -> None:
        # En memoria solo renueva la actividad: el objeto ya está actualizado. Si el máximo o la
        # caducidad lo habían descartado durante el turno, vuelve a guardarse: el cliente ha
        # recibido ese turno.
        with self._lock:
            self._touch(session)

    def active_count(self) -> int:
        with self._lock:
            self._drop_expired()
            return len(self._sessions)

    def _touch(self, session: Session) -> None:
        """Registra actividad: renueva la caducidad y aplica el máximo de sesiones."""
        self._sessions[session.session_id] = (self._clock() + self._ttl_s, session)
        self._sessions.move_to_end(session.session_id)
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)

    def _drop_expired(self) -> None:
        """Elimina las sesiones caducadas, que están al principio (misma caducidad para todas)."""
        now = self._clock()
        while self._sessions:
            session_id, (expires_at, _) = next(iter(self._sessions.items()))
            if now < expires_at:
                return
            del self._sessions[session_id]


def build_session_store(settings: Settings) -> InMemorySessionStore:
    """Almacén en memoria con los límites de la configuración (`SESSION_*`)."""
    return InMemorySessionStore(
        max_sessions=settings.session_max_sessions,
        ttl_s=settings.session_ttl_s,
        max_turns=settings.session_max_turns,
        max_history_chars=settings.session_max_history_chars,
    )
