"""Cliente HTTP del servicio de estimación para la interfaz de Streamlit.

Crea una sesión (`POST /api/v1/sessions`), lee su estado (`GET /api/v1/sessions/{id}`) y envía
cada turno a `POST /api/v1/sessions/{id}/estimate/stream` como formulario multipart, con sus
adjuntos. Lee los Server-Sent Events del turno (`delta`, `done`, `error`) y traduce cualquier
fallo a un `EstimationFailure` con un mensaje que se puede mostrar tal cual. No importa la
pasarela ni los servicios: la interfaz es un cliente más de la API.
"""

import json
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any, Literal

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.schemas.estimation import DetailLevel, ErrorDetail, OutputFormat, ProjectType
from app.schemas.session import SessionEstimationResponse, SessionStateResponse

SESSIONS_PATH = "/api/v1/sessions"
ATTACHMENTS_FIELD = "attachments"
REQUEST_ID_HEADER = "X-Request-ID"
UVICORN_COMMAND = "uv run uvicorn app.main:app"

PROJECT_TYPE_LABELS: dict[ProjectType, str] = {
    ProjectType.MOBILE_APP: "Aplicación móvil",
    ProjectType.WEB_SAAS: "Producto SaaS web",
    ProjectType.INTERNAL_TOOL: "Herramienta interna",
    ProjectType.DATA_PIPELINE: "Pipeline de datos",
}
DETAIL_LEVEL_LABELS: dict[DetailLevel, str] = {
    DetailLevel.SUMMARY: "Resumen",
    DetailLevel.MEDIUM: "Medio",
    DetailLevel.DETAILED: "Detallado",
}
OUTPUT_FORMAT_LABELS: dict[OutputFormat, str] = {
    OutputFormat.LINE_ITEMS: "Partidas (tarea, rol y horas)",
    OutputFormat.PHASES_TABLE: "Tabla de fases",
    OutputFormat.NARRATIVE: "Narrativa",
}

# Tipo MIME de cada parte, por la extensión del fichero. El servicio no lo usa: decide el
# tipo de un adjunto por su extensión y por la firma de su contenido.
_MIME_BY_EXTENSION = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
_DEFAULT_MIME = "application/octet-stream"

# Errores propios de las sesiones (`error_type` del servicio) y el fallo con que se presentan.
_SESSION_FAILURES: dict[str, "FailureKind"] = {
    "session_not_found": "session_expired",
    "session_busy": "session_busy",
}

FailureKind = Literal[
    "unreachable",
    "timeout",
    "validation",
    "service",
    "unexpected",
    "session_expired",
    "session_busy",
    "too_large",
]


@dataclass(frozen=True)
class Attachment:
    """Documento que el usuario adjunta a un turno."""

    filename: str
    content: bytes = field(repr=False)


@dataclass(frozen=True)
class EstimationSuccess:
    response: SessionEstimationResponse
    request_id: str


@dataclass(frozen=True)
class EstimationFailure:
    kind: FailureKind
    message: str


EstimationOutcome = EstimationSuccess | EstimationFailure
SessionOutcome = SessionStateResponse | EstimationFailure


class _Failed(Exception):
    """Fin anticipado de la lectura con un fallo ya traducido."""

    def __init__(self, failure: EstimationFailure) -> None:
        super().__init__(failure.message)
        self.failure = failure


class EstimationClient:
    """Cliente de las sesiones del servicio. `transport` y `clock` se inyectan en los tests."""

    def __init__(
        self,
        base_url: str,
        timeout_s: float,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._clock = clock
        # Timeout de httpx por operación (conexión, lectura entre bytes); el plazo total del
        # envío lo mide el propio cliente, porque el ping SSE renueva las lecturas.
        self._http = httpx.Client(base_url=self._base_url, timeout=timeout_s, transport=transport)

    @classmethod
    def from_settings(
        cls, settings: Settings, *, transport: httpx.BaseTransport | None = None
    ) -> "EstimationClient":
        return cls(
            settings.estimation_api_url, settings.estimation_api_timeout_s, transport=transport
        )

    def create_session(self) -> SessionOutcome:
        """Crea una sesión vacía en el servicio. No consulta al modelo."""
        return self._session_call("POST", SESSIONS_PATH, expected_status=201)

    def session_state(self, session_id: uuid.UUID | str) -> SessionOutcome:
        """Estado de la sesión: contadores y memoria del proyecto."""
        return self._session_call("GET", f"{SESSIONS_PATH}/{session_id}", expected_status=200)

    def stream_turn(
        self,
        session_id: uuid.UUID | str,
        *,
        transcript: str,
        project_type: ProjectType,
        detail_level: DetailLevel,
        output_format: OutputFormat,
        attachments: Sequence[Attachment] = (),
        request_id: str,
    ) -> "TurnStream":
        """Envía un turno a la sesión y devuelve los fragmentos de su estimación."""
        fields = {
            "transcript": transcript,
            "project_type": project_type.value,
            "detail_level": detail_level.value,
            "output_format": output_format.value,
        }
        return TurnStream(self, str(session_id), fields, tuple(attachments), request_id)

    def _session_call(self, method: str, path: str, *, expected_status: int) -> SessionOutcome:
        try:
            response = self._http.request(method, path)
            if response.status_code != expected_status:
                return _error_response(response)
            return SessionStateResponse.model_validate(response.json())
        except (ValidationError, ValueError):
            return _unexpected(expected_status)
        except httpx.ConnectError:
            return self._unreachable_failure()
        except httpx.TimeoutException:
            return self._timeout_failure()
        except httpx.HTTPError:
            return _interrupted()

    def _timeout_failure(self) -> EstimationFailure:
        return EstimationFailure(
            kind="timeout",
            message=(
                f"El servicio ha tardado más de {self._timeout_s:g} s en responder. "
                "Vuelve a intentarlo."
            ),
        )

    def _unreachable_failure(self) -> EstimationFailure:
        return EstimationFailure(
            kind="unreachable",
            message=(
                f"El servicio de estimación no responde en {self._base_url}. "
                f"Levántalo con `{UVICORN_COMMAND}`."
            ),
        )


class TurnStream:
    """Fragmentos de texto de la estimación; al agotarse deja el resultado en `outcome`.

    Si el servicio falla a mitad, los fragmentos ya entregados no forman una estimación:
    el resultado es un `EstimationFailure`. Si la lectura se abandona antes de agotarse,
    `outcome` queda sin valor: no se sabe si el servicio ha guardado el turno.
    """

    def __init__(
        self,
        client: EstimationClient,
        session_id: str,
        fields: dict[str, str],
        attachments: tuple[Attachment, ...],
        request_id: str,
    ) -> None:
        self._client = client
        self._session_id = session_id
        self._fields = fields
        self._attachments = attachments
        self._request_id = request_id
        self._outcome: EstimationOutcome | None = None

    @property
    def outcome(self) -> EstimationOutcome | None:
        return self._outcome

    def _form(self) -> list[tuple[str, tuple[str | None, bytes | str, str | None]]]:
        """Partes del formulario. Con el nombre de fichero nulo, httpx envía un campo de texto:
        así el cuerpo es siempre `multipart/form-data`, también sin adjuntos."""
        parts: list[tuple[str, tuple[str | None, bytes | str, str | None]]] = [
            (name, (None, value, None)) for name, value in self._fields.items()
        ]
        parts += [
            (ATTACHMENTS_FIELD, (attachment.filename, attachment.content, _mime(attachment)))
            for attachment in self._attachments
        ]
        return parts

    def __iter__(self) -> Iterator[str]:
        client = self._client
        deadline = client._clock() + client._timeout_s
        filenames = [attachment.filename for attachment in self._attachments]
        try:
            with client._http.stream(
                "POST",
                f"{SESSIONS_PATH}/{self._session_id}/estimate/stream",
                files=self._form(),
                headers={REQUEST_ID_HEADER: self._request_id},
            ) as response:
                if response.status_code != 200:
                    response.read()
                    raise _Failed(_error_response(response, filenames))
                if not response.headers.get("content-type", "").startswith("text/event-stream"):
                    raise _Failed(_unexpected(response.status_code))
                request_id = response.headers.get(REQUEST_ID_HEADER, self._request_id)
                for name, data in _events(response.iter_lines(), deadline, client):
                    if name == "delta" and isinstance(data, str):
                        yield data
                    elif name == "done":
                        self._outcome = EstimationSuccess(
                            SessionEstimationResponse.model_validate(data), request_id
                        )
                        return
                    elif name == "error":
                        detail = ErrorDetail.model_validate(data)
                        raise _Failed(EstimationFailure(kind="service", message=detail.message))
                    else:
                        raise _Failed(_unexpected(response.status_code))
                raise _Failed(
                    EstimationFailure(
                        kind="unexpected",
                        message="El servicio terminó la respuesta sin completar la estimación.",
                    )
                )
        except _Failed as exc:
            self._outcome = exc.failure
        except (ValidationError, ValueError):
            self._outcome = _unexpected(200)
        except httpx.ConnectError:
            self._outcome = client._unreachable_failure()
        except httpx.TimeoutException:
            self._outcome = client._timeout_failure()
        except httpx.HTTPError:
            self._outcome = _interrupted()


def _mime(attachment: Attachment) -> str:
    return _MIME_BY_EXTENSION.get(PurePath(attachment.filename).suffix.lower(), _DEFAULT_MIME)


def _events(
    lines: Iterator[str], deadline: float, client: EstimationClient
) -> Iterator[tuple[str, Any]]:
    """Eventos SSE (nombre y `data` decodificado). Corta con timeout si se supera el plazo."""
    name: str | None = None
    data: list[str] = []
    for line in lines:
        if client._clock() > deadline:
            raise _Failed(client._timeout_failure())
        if not line:
            if name is not None:
                yield name, json.loads("\n".join(data))
            name, data = None, []
        elif line.startswith(":"):
            continue  # comentario: ping de keep-alive
        else:
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                name = value
            elif field == "data":
                data.append(value)


def _error_response(response: httpx.Response, filenames: Sequence[str] = ()) -> EstimationFailure:
    """Respuesta de error del servicio: un 413, un 422 de validación o un objeto de error.

    `filenames` son los nombres de los adjuntos enviados, en orden: el servicio señala un
    adjunto rechazado por su posición, para no devolver su nombre, y aquí se le pone.
    """
    if response.status_code == 413:
        # El cuerpo de un 413 no forma parte del contrato del servicio.
        return EstimationFailure(
            kind="too_large",
            message=(
                "El envío supera el tamaño máximo que admite el servicio. "
                "Quita algún adjunto o envía documentos más pequeños."
            ),
        )
    try:
        body = response.json()
    except ValueError:
        return _unexpected(response.status_code)
    detail = body.get("detail") if isinstance(body, dict) else None
    if response.status_code == 422 and isinstance(detail, list):
        lines = [_validation_line(error, filenames) for error in detail]
        return EstimationFailure(kind="validation", message="\n".join(lines))
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        kind = _SESSION_FAILURES.get(str(detail.get("error_type")), "service")
        return EstimationFailure(kind=kind, message=detail["message"])
    return _unexpected(response.status_code)


def _validation_line(error: Any, filenames: Sequence[str]) -> str:
    """Un error de validación del servicio, precedido del campo o del adjunto al que se refiere."""
    if not isinstance(error, dict):
        return str(error)
    loc = [part for part in error.get("loc", []) if part not in ("body", "query")]
    message = str(error.get("msg", ""))
    match loc:
        case [str() as name, int() as index] if name == ATTACHMENTS_FIELD and 0 <= index < len(
            filenames
        ):
            subject = filenames[index]
        case _:
            subject = ".".join(str(part) for part in loc)
    return f"{subject}: {message}" if subject else message


def _interrupted() -> EstimationFailure:
    return EstimationFailure(
        kind="unexpected", message="Se ha interrumpido la conexión con el servicio."
    )


def _unexpected(status: int) -> EstimationFailure:
    return EstimationFailure(
        kind="unexpected", message=f"Respuesta inesperada del servicio (HTTP {status})."
    )
