"""Estado de la conversación que muestra la interfaz, y sus transiciones.

La interfaz guarda un `Conversation` en `st.session_state` y lo pinta en cada ejecución del
script. Aquí no hay Streamlit ni red: abrir la sesión, empezar un envío, completarlo, fallar y
resincronizar son métodos que se prueban solos.

La conversación de verdad vive en el servicio. La interfaz solo conoce los turnos que ha
recibido enteros, así que vigila que su cuenta coincida con la del servicio: si el servicio ha
guardado un turno que ella no ha visto, lo que pinta ya no es lo que el modelo recuerda.
"""

from dataclasses import dataclass, field

from app.schemas.session import ProjectMetadata, SessionStateResponse
from app.ui.estimation_client import (
    EstimationFailure,
    EstimationOutcome,
    EstimationSuccess,
    SessionOutcome,
)


@dataclass(frozen=True)
class CompletedTurn:
    """Turno que el servicio ha completado. De los adjuntos se guarda el nombre, no el fichero."""

    message: str
    attachment_names: tuple[str, ...]
    result: EstimationSuccess


@dataclass
class Conversation:
    """Lo que la interfaz sabe de una sesión del servicio."""

    session_id: str | None = None
    turns: list[CompletedTurn] = field(default_factory=list)
    memory: ProjectMetadata = field(default_factory=ProjectMetadata)
    # Resultado del último envío: sus métricas si se completó o su aviso si falló.
    last: EstimationOutcome | None = None
    # Turnos que el servicio ha guardado, según su última respuesta.
    known_turns: int = 0
    # Hay un envío del que no se sabe si el servicio ha guardado el turno.
    pending: bool = False
    # El servicio ha guardado un turno que la interfaz no ha recibido entero.
    out_of_sync: bool = False

    def open(self, session: SessionStateResponse) -> None:
        """Adopta la sesión que acaba de crear el servicio."""
        self.session_id = str(session.session_id)
        self.memory = session.project_metadata
        self.known_turns = session.turn_count

    def begin_send(self) -> None:
        """Antes de enviar un turno: si el envío no llega a terminar, habrá que preguntar al
        servicio qué ha sido de él. El resultado anterior deja de ser el último."""
        self.pending = True
        self.last = None

    def complete(
        self, message: str, attachment_names: tuple[str, ...], result: EstimationSuccess
    ) -> None:
        """El servicio ha completado el turno: se añade a la conversación con su memoria."""
        response = result.response
        if response.turn > self.known_turns + 1:
            # El servicio ha guardado antes un turno que aquí no se ha visto entero.
            self.out_of_sync = True
        self.turns.append(CompletedTurn(message, attachment_names, result))
        self.memory = response.project_metadata
        self.known_turns = response.turn
        self.last = result
        self.pending = False

    def fail(self, failure: EstimationFailure) -> None:
        """El envío no ha terminado con el evento final. Sigue pendiente hasta `resync`: el
        servicio puede haber guardado el turno aunque la respuesta no haya llegado entera."""
        self.last = failure

    def resync(self, state: SessionOutcome) -> None:
        """Compara con el estado de la sesión que devuelve el servicio. Si la consulta ha
        fallado no hay con qué comparar, y no se vuelve a intentar."""
        self.pending = False
        if isinstance(state, SessionStateResponse) and state.turn_count > self.known_turns:
            self.known_turns = state.turn_count
            self.memory = state.project_metadata
            self.out_of_sync = True
