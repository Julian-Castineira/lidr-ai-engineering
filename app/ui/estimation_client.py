"""Cliente HTTP del servicio de estimación para la interfaz de Streamlit.

Llama a `POST /api/v1/estimate/stream`, lee los Server-Sent Events (`delta`, `done`, `error`)
y traduce cualquier fallo a un `EstimationFailure` con un mensaje que se puede mostrar tal
cual. No importa la pasarela ni los servicios: la interfaz es un cliente más de la API.
"""

import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.schemas.estimation import (
    DetailLevel,
    ErrorDetail,
    EstimationRequest,
    EstimationResponse,
    OutputFormat,
    ProjectType,
)

STREAM_PATH = "/api/v1/estimate/stream"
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

FailureKind = Literal["unreachable", "timeout", "validation", "service", "unexpected"]


@dataclass(frozen=True)
class EstimationSuccess:
    response: EstimationResponse
    request_id: str


@dataclass(frozen=True)
class EstimationFailure:
    kind: FailureKind
    message: str


EstimationOutcome = EstimationSuccess | EstimationFailure


class _Failed(Exception):
    """Fin anticipado de la lectura con un fallo ya traducido."""

    def __init__(self, failure: EstimationFailure) -> None:
        super().__init__(failure.message)
        self.failure = failure


class EstimationClient:
    """Cliente del endpoint en streaming. `transport` y `clock` se inyectan en los tests."""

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

    def stream_estimate(self, request: EstimationRequest, *, request_id: str) -> "EstimationStream":
        return EstimationStream(self, request, request_id)

    def _timeout_failure(self) -> EstimationFailure:
        return EstimationFailure(
            kind="timeout",
            message=(
                f"El servicio ha tardado más de {self._timeout_s:g} s en completar la "
                "estimación. Vuelve a intentarlo."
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


class EstimationStream:
    """Fragmentos de texto de la estimación; al agotarse deja el resultado en `outcome`.

    Si el servicio falla a mitad, los fragmentos ya entregados no forman una estimación:
    el resultado es un `EstimationFailure`.
    """

    def __init__(self, client: EstimationClient, request: EstimationRequest, request_id: str):
        self._client = client
        self._request = request
        self._request_id = request_id
        self._outcome: EstimationOutcome | None = None

    @property
    def outcome(self) -> EstimationOutcome | None:
        return self._outcome

    def __iter__(self) -> Iterator[str]:
        client = self._client
        deadline = client._clock() + client._timeout_s
        try:
            with client._http.stream(
                "POST",
                STREAM_PATH,
                json=self._request.model_dump(mode="json"),
                headers={REQUEST_ID_HEADER: self._request_id},
            ) as response:
                if response.status_code != 200:
                    response.read()
                    raise _Failed(_error_response(response))
                if not response.headers.get("content-type", "").startswith("text/event-stream"):
                    raise _Failed(_unexpected(response.status_code))
                request_id = response.headers.get(REQUEST_ID_HEADER, self._request_id)
                for name, data in _events(response.iter_lines(), deadline, client):
                    if name == "delta" and isinstance(data, str):
                        yield data
                    elif name == "done":
                        self._outcome = EstimationSuccess(
                            EstimationResponse.model_validate(data), request_id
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
            self._outcome = EstimationFailure(
                kind="unexpected", message="Se ha interrumpido la conexión con el servicio."
            )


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


def _error_response(response: httpx.Response) -> EstimationFailure:
    """Respuesta de error antes de abrir el stream: 422 de validación u objeto de error."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return _unexpected(response.status_code)
    if response.status_code == 422 and isinstance(detail, list):
        lines = []
        for error in detail:
            loc = [str(part) for part in error.get("loc", []) if part not in ("body", "query")]
            field = ".".join(loc)
            message = str(error.get("msg", ""))
            lines.append(f"{field}: {message}" if field else message)
        return EstimationFailure(kind="validation", message="\n".join(lines))
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return EstimationFailure(kind="service", message=detail["message"])
    return _unexpected(response.status_code)


def _unexpected(status: int) -> EstimationFailure:
    return EstimationFailure(
        kind="unexpected", message=f"Respuesta inesperada del servicio (HTTP {status})."
    )
