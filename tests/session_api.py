"""Cliente de pruebas de los endpoints de sesión: la aplicación con el LLM simulado y un cliente
HTTP en memoria, más los textos y las respuestas que comparten sus tests.

El cliente es `httpx.AsyncClient` sobre `ASGITransport`: la aplicación se ejecuta en el bucle de
eventos del test, sin red, y eso permite tener dos peticiones en curso a la vez. La fixture
`serve`, que lo construye, está en `tests/conftest.py`.
"""

from collections.abc import Callable, Sequence
from typing import Any

import anyio
import httpx
from fastapi import FastAPI

from app.config import Settings, get_settings
from app.logging_config import RequestIdMiddleware
from app.routers.estimations import get_llm_gateway
from app.routers.sessions import get_attachment_extractor, get_session_store
from app.routers.sessions import router as sessions_router
from app.services.attachments import AttachmentExtractor
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MemoryUpdate
from app.services.sessions import InMemorySessionStore, build_session_store
from tests.conftest import FakeLiteLLM, make_model_response, make_stream_chunks
from tests.sse import parse_events

ATTACHMENTS_FIELD = "attachments"
# Un fichero de un formulario, como lo espera httpx: nombre, contenido y, si se quiere, su
# `Content-Type`. Con el nombre nulo es un campo de texto.
Upload = tuple[str, bytes] | tuple[str, bytes, str]
Part = Upload | tuple[None, str]
# Una parte de un cuerpo multipart escrito a mano: campo, nombre de fichero (nulo si es un campo
# de texto; puede estar vacío) y contenido.
RawPart = tuple[str, str | None, bytes]
MULTIPART_BOUNDARY = "limite-de-prueba-7c1f"


def multipart_body(parts: Sequence[RawPart]) -> tuple[bytes, str]:
    """Cuerpo `multipart/form-data` con esas partes, y su `Content-Type`."""
    chunks: list[bytes] = []
    for name, filename, content in parts:
        disposition = f'form-data; name="{name}"'
        if filename is not None:
            disposition += f'; filename="{filename}"'
        chunks.append(f"--{MULTIPART_BOUNDARY}\r\nContent-Disposition: {disposition}\r\n".encode())
        if filename is not None:
            chunks.append(b"Content-Type: application/octet-stream\r\n")
        chunks.append(b"\r\n" + content + b"\r\n")
    chunks.append(f"--{MULTIPART_BOUNDARY}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={MULTIPART_BOUNDARY}"


PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
TRANSCRIPT = (
    "Reunión con Ana Pérez, del club: quieren una plataforma web para reservar pistas de "
    "pádel, con pago online y un panel de ocupación para el club."
)
OTHER_TRANSCRIPT = (
    "Reunión con Luis Gómez, de la academia: necesitan un portal de matrículas con pasarela "
    "de pago y un panel para el profesorado."
)
ESTIMATION = (
    "## Estimación: Plataforma de reservas\n\n"
    "| Tarea | Rol | Horas | Coste (EUR) |\n|---|---|---|---|\n"
    "| Reservas y pagos | desarrollo | 80 | 5.000,00 |\n\n"
    "**Total de horas:** 80\n**Coste total:** 5.000,00 EUR\n"
    "**Equipo recomendado:** 4 personas (2 desarrolladores, 1 diseñador y 1 QA)\n"
    "**Duración:** 4 semanas"
)
SECOND_ESTIMATION = ESTIMATION + "\n\n**Cambios:** el equipo pasa a ser de tres personas."
# La estimación, en los tres fragmentos de un turno en streaming.
FRAGMENTS = [ESTIMATION[:40], ESTIMATION[40:120], ESTIMATION[120:]]
PARAMS = {"project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}
EMPTY_MEMORY: dict[str, Any] = {
    "project_name": None,
    "assumed_team_size": None,
    "mentioned_technologies": [],
    "agreed_scope": None,
    "explicit_constraints": [],
    "rejected_options": [],
}
ATLAS_FACTS: dict[str, Any] = {"project_name": "Atlas", "technologies_added": ["React", "Django"]}
ATLAS_MEMORY: dict[str, Any] = {
    **EMPTY_MEMORY,
    "project_name": "Atlas",
    "mentioned_technologies": ["React", "Django"],
}
UNKNOWN_SESSION = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"
ONE_MEBIBYTE = 1024 * 1024


def estimation(text: str | None = ESTIMATION, **kwargs: Any) -> Any:
    return make_model_response(text, input_tokens=4_000, output_tokens=1_000, **kwargs)


def streamed(*fragments: str, **kwargs: Any) -> Any:
    """Chunks de una estimación en streaming: esos fragmentos o, sin ellos, `FRAGMENTS`."""
    kwargs.setdefault("input_tokens", 4_000)
    kwargs.setdefault("output_tokens", 1_000)
    return make_stream_chunks(list(fragments or FRAGMENTS), **kwargs)


def extraction(**facts: Any) -> Any:
    update = MemoryUpdate.empty().model_copy(update=facts)
    return make_model_response(update.model_dump_json(), input_tokens=1_500, output_tokens=120)


def named(events: list[Any], name: str) -> list[Any]:
    return [event for event in events if event["event"] == name]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def store_with(settings: Settings, clock: FakeClock) -> InMemorySessionStore:
    return InMemorySessionStore(
        max_sessions=settings.session_max_sessions,
        ttl_s=settings.session_ttl_s,
        max_turns=settings.session_max_turns,
        max_history_chars=settings.session_max_history_chars,
        clock=clock,
    )


def turn_url(session_id: str) -> str:
    return f"/api/v1/sessions/{session_id}/estimate"


def stream_url(session_id: str) -> str:
    return f"/api/v1/sessions/{session_id}/estimate/stream"


class Api:
    """La aplicación con el router de sesiones, un LLM simulado y un cliente HTTP en memoria."""

    def __init__(
        self,
        settings: Settings,
        fake: FakeLiteLLM,
        store: InMemorySessionStore | None,
        extractor: AttachmentExtractor | None = None,
        *,
        middleware: bool = False,
    ) -> None:
        """`middleware` añade `RequestIdMiddleware`, que vincula a los registros el
        `request_id` y la sesión de la ruta, y limpia ese contexto al terminar la petición."""
        self.fake = fake
        self.store = store or build_session_store(settings)
        self.extractor = extractor or AttachmentExtractor.from_settings(settings)
        self.gateway = gateway = LLMGateway.from_settings(
            settings,
            completion=fake.completion,
            acompletion=fake.acompletion,
            sleep=fake.sleep,
            asleep=fake.asleep,
        )
        app = FastAPI()
        if middleware:
            app.add_middleware(RequestIdMiddleware)
        app.include_router(sessions_router, prefix="/api/v1")
        app.dependency_overrides[get_llm_gateway] = lambda: gateway
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session_store] = lambda: self.store
        app.dependency_overrides[get_attachment_extractor] = lambda: self.extractor
        self.app = app
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    async def create(self) -> str:
        response = await self.client.post("/api/v1/sessions")
        assert response.status_code == 201
        return str(response.json()["session_id"])

    async def turn(
        self,
        session_id: str,
        transcript: str = TRANSCRIPT,
        *,
        omit: str | None = None,
        query: dict[str, str] | None = None,
        attachments: Sequence[Upload] = (),
        parts: Sequence[tuple[str, Part]] = (),
        **fields: str,
    ) -> httpx.Response:
        """Envía un turno. `attachments` son ficheros del campo `attachments`; `parts`, partes
        de más en cualquier campo, ficheros o texto, detrás de las anteriores."""
        return await self._post_turn(
            turn_url(session_id), transcript, omit, query, attachments, parts, None, fields
        )

    async def stream_turn(
        self,
        session_id: str,
        transcript: str = TRANSCRIPT,
        *,
        omit: str | None = None,
        query: dict[str, str] | None = None,
        attachments: Sequence[Upload] = (),
        parts: Sequence[tuple[str, Part]] = (),
        headers: dict[str, str] | None = None,
        **fields: str,
    ) -> httpx.Response:
        """Como `turn`, pero al endpoint en streaming. La respuesta llega cuando el stream ha
        terminado, con todos sus eventos en `text` (`tests.sse.parse_events`)."""
        return await self._post_turn(
            stream_url(session_id), transcript, omit, query, attachments, parts, headers, fields
        )

    async def _post_turn(
        self,
        url: str,
        transcript: str,
        omit: str | None,
        query: dict[str, str] | None,
        attachments: Sequence[Upload],
        parts: Sequence[tuple[str, Part]],
        headers: dict[str, str] | None,
        fields: dict[str, str],
    ) -> httpx.Response:
        form = {"transcript": transcript, **PARAMS, **fields}
        if omit is not None:
            del form[omit]
        # Con el nombre de fichero nulo, httpx envía cada valor como un campo de texto de un
        # formulario multipart/form-data.
        body: list[tuple[str, Part]] = [(name, (None, value)) for name, value in form.items()]
        body += [(ATTACHMENTS_FIELD, upload) for upload in attachments]
        body += list(parts)
        return await self.client.post(url, files=body, params=query, headers=headers)

    async def raw_turn(
        self, session_id: str, parts: Sequence[RawPart], *, with_form: bool = True
    ) -> httpx.Response:
        """Envía un turno con el cuerpo multipart escrito a mano, para las partes que httpx no
        sabe enviar: un fichero con el nombre vacío. `with_form` antepone los cuatro campos."""
        form: list[RawPart] = (
            [
                (name, None, value.encode())
                for name, value in {"transcript": TRANSCRIPT, **PARAMS}.items()
            ]
            if with_form
            else []
        )
        body, content_type = multipart_body([*form, *parts])
        return await self.client.post(
            turn_url(session_id),
            content=body,
            headers={"content-type": content_type},
        )

    async def state(self, session_id: str) -> httpx.Response:
        return await self.client.get(f"/api/v1/sessions/{session_id}")

    def sent(self, call: int) -> list[dict[str, str]]:
        messages: list[dict[str, str]] = self.fake.calls[call]["messages"]
        return messages

    def estimation_queries(self) -> list[list[dict[str, str]]]:
        """Mensajes de las consultas de estimación (las de extracción llevan un esquema)."""
        return [call["messages"] for call in self.fake.calls if "response_format" not in call]


class LiveTurn:
    """Un turno en streaming servido por ASGI sin cliente HTTP, para verlo mientras está abierto.

    `httpx.ASGITransport` entrega la respuesta cuando ha terminado. Aquí se llama a la
    aplicación directamente: `first_delta` y `done` avisan de esos eventos según salen, `cut()`
    cierra la conexión del cliente y, con `hold_done`, la respuesta se detiene justo después de
    enviar `done`, hasta `resume()`.

    `spec_version` decide cómo se entera la aplicación del corte: por debajo de 2.4 (uvicorn
    declara 2.3) recibe `http.disconnect` y Starlette cancela la respuesta; desde 2.4, falla el
    siguiente envío y el error sale de la aplicación (`raised`).
    """

    def __init__(
        self,
        api: Api,
        session_id: str,
        transcript: str = TRANSCRIPT,
        *,
        request_id: str = "turno-en-vivo",
        spec_version: str = "2.3",
        hold_done: bool = False,
    ) -> None:
        self._app = api.app
        form: list[RawPart] = [
            (name, None, value.encode())
            for name, value in {"transcript": transcript, **PARAMS}.items()
        ]
        self._body, content_type = multipart_body(form)
        path = stream_url(session_id)
        self._scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": spec_version},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"content-type", content_type.encode()),
                (b"content-length", str(len(self._body)).encode()),
                (b"x-request-id", request_id.encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        self._fails_on_send = tuple(int(part) for part in spec_version.split(".")) >= (2, 4)
        self._hold_done = hold_done
        self._request_sent = False
        self._sent = bytearray()
        self._cut = anyio.Event()
        self._resume = anyio.Event()
        self.first_delta = anyio.Event()
        self.done = anyio.Event()
        self.status: int | None = None
        self.raised: Exception | None = None

    def cut(self) -> None:
        self._cut.set()

    def resume(self) -> None:
        self._resume.set()

    @property
    def events(self) -> list[tuple[str, Any]]:
        return parse_events(self._sent.decode())

    async def run(self) -> None:
        try:
            await self._app(self._scope, self._receive, self._send)  # type: ignore[arg-type]
        except Exception as exc:
            self.raised = exc

    async def _receive(self) -> dict[str, Any]:
        if not self._request_sent:
            self._request_sent = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._cut.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if self._fails_on_send and self._cut.is_set():
            raise OSError("el cliente ha cerrado la conexión")
        if message["type"] == "http.response.start":
            self.status = message["status"]
            return
        chunk: bytes = message.get("body", b"")
        self._sent += chunk
        if b"event: delta" in chunk:
            self.first_delta.set()
        if b"event: done" in chunk:
            self.done.set()
            if self._hold_done:
                await self._resume.wait()


Serve = Callable[..., Api]
