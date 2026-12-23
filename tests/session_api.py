"""Cliente de pruebas de los endpoints de sesión: la aplicación con el LLM simulado y un cliente
HTTP en memoria, más los textos y las respuestas que comparten sus tests.

El cliente es `httpx.AsyncClient` sobre `ASGITransport`: la aplicación se ejecuta en el bucle de
eventos del test, sin red, y eso permite tener dos peticiones en curso a la vez. La fixture
`serve`, que lo construye, está en `tests/conftest.py`.
"""

from collections.abc import Callable, Sequence
from typing import Any

import httpx
from fastapi import FastAPI

from app.config import Settings, get_settings
from app.routers.estimations import get_llm_gateway
from app.routers.sessions import get_attachment_extractor, get_session_store
from app.routers.sessions import router as sessions_router
from app.services.attachments import AttachmentExtractor
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MemoryUpdate
from app.services.sessions import InMemorySessionStore, build_session_store
from tests.conftest import FakeLiteLLM, make_model_response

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


class Api:
    """La aplicación con el router de sesiones, un LLM simulado y un cliente HTTP en memoria."""

    def __init__(
        self,
        settings: Settings,
        fake: FakeLiteLLM,
        store: InMemorySessionStore | None,
        extractor: AttachmentExtractor | None = None,
    ) -> None:
        self.fake = fake
        self.store = store or build_session_store(settings)
        self.extractor = extractor or AttachmentExtractor.from_settings(settings)
        gateway = LLMGateway.from_settings(
            settings,
            completion=fake.completion,
            acompletion=fake.acompletion,
            sleep=fake.sleep,
            asleep=fake.asleep,
        )
        app = FastAPI()
        app.include_router(sessions_router, prefix="/api/v1")
        app.dependency_overrides[get_llm_gateway] = lambda: gateway
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session_store] = lambda: self.store
        app.dependency_overrides[get_attachment_extractor] = lambda: self.extractor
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
        form = {"transcript": transcript, **PARAMS, **fields}
        if omit is not None:
            del form[omit]
        # Con el nombre de fichero nulo, httpx envía cada valor como un campo de texto de un
        # formulario multipart/form-data.
        body: list[tuple[str, Part]] = [(name, (None, value)) for name, value in form.items()]
        body += [(ATTACHMENTS_FIELD, upload) for upload in attachments]
        body += list(parts)
        return await self.client.post(
            f"/api/v1/sessions/{session_id}/estimate", files=body, params=query
        )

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
            f"/api/v1/sessions/{session_id}/estimate",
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


Serve = Callable[..., Api]
