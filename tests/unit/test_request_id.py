"""Identificador de petición: cabecera X-Request-ID y request_id en los eventos."""

import re
from collections.abc import Callable, Iterator

import anyio.to_thread
import pytest
import structlog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.logging_config import RequestIdMiddleware
from app.main import app
from tests.conftest import FAKE_KEY

logger = structlog.get_logger("app.test")


def probe_app() -> FastAPI:
    """App mínima con el middleware: registra un evento en el bucle y otro en un hilo."""
    probe = FastAPI()
    probe.add_middleware(RequestIdMiddleware)

    def log_in_thread() -> None:
        logger.info("evento_en_hilo")

    @probe.get("/probe")
    async def handler() -> dict[str, str]:
        logger.info("evento_en_bucle")
        await anyio.to_thread.run_sync(log_in_thread)
        return {"ok": "sí"}

    return probe


def capture(
    client: TestClient, headers: dict[str, str] | None = None
) -> tuple[str, list[dict[str, object]]]:
    with capture_logs(processors=[structlog.contextvars.merge_contextvars]) as events:
        response = client.get("/probe", headers=headers or {})
    assert response.status_code == 200
    return response.headers["X-Request-ID"], events


def test_generated_request_id_reaches_every_event() -> None:
    request_id, events = capture(TestClient(probe_app()))

    assert request_id
    assert [event["event"] for event in events] == ["evento_en_bucle", "evento_en_hilo"]
    assert all(event["request_id"] == request_id for event in events)


def test_incoming_request_id_is_propagated() -> None:
    request_id, events = capture(TestClient(probe_app()), {"X-Request-ID": "abc-123"})

    assert request_id == "abc-123"
    assert all(event["request_id"] == "abc-123" for event in events)


@pytest.mark.parametrize(
    "invalid",
    ["x" * 200, "abc 123", "abc;rm -rf", "abc\t123"],
    ids=["largo", "espacio", "simbolo", "tabulador"],
)
def test_invalid_request_id_is_replaced(invalid: str) -> None:
    request_id, events = capture(TestClient(probe_app()), {"X-Request-ID": invalid})

    assert request_id != invalid
    assert all(event["request_id"] == request_id for event in events)
    assert all(invalid not in str(event) for event in events)


def test_requests_do_not_share_the_request_id() -> None:
    client = TestClient(probe_app())

    first, _ = capture(client)
    second, events = capture(client)

    assert first != second
    assert all(event["request_id"] == second for event in events)


@pytest.fixture
def use_settings() -> Iterator[Callable[[Settings], None]]:
    def apply(settings: Settings) -> None:
        app.dependency_overrides[get_settings] = lambda: settings

    yield apply
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_full_app_returns_the_request_id(use_settings: Callable[[Settings], None]) -> None:
    use_settings(Settings(_env_file=None, ANTHROPIC_API_KEY=FAKE_KEY))  # type: ignore[call-arg]

    with TestClient(app) as client:
        generated = client.get("/health")
        propagated = client.get("/health", headers={"X-Request-ID": "peticion.42"})

    assert generated.headers["X-Request-ID"]
    assert propagated.headers["X-Request-ID"] == "peticion.42"


@pytest.mark.anyio
async def test_request_id_with_newline_is_replaced_at_asgi_level() -> None:
    # El cliente HTTP de los tests no envía cabeceras con saltos de línea: se llama al
    # middleware ASGI directamente con la cabecera ya en el scope.
    sent: list[dict[str, object]] = []
    seen: list[object] = []

    async def inner_app(scope: object, receive: object, send: object) -> None:
        seen.append(structlog.contextvars.get_contextvars().get("request_id"))
        await send({"type": "http.response.start", "status": 200, "headers": []})  # type: ignore[operator]
        await send({"type": "http.response.body", "body": b""})  # type: ignore[operator]

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {"type": "http", "headers": [(b"x-request-id", b"abc\ninyectado")]}
    await RequestIdMiddleware(inner_app)(scope, receive, send)  # type: ignore[arg-type]

    headers = dict(sent[0]["headers"])  # type: ignore[call-overload]
    request_id = headers[b"x-request-id"].decode()
    assert request_id != "abc\ninyectado"
    assert "\n" not in request_id
    assert seen == [request_id]


SESSION_ID = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"


async def call_middleware(path: str, seen: list[dict[str, object]]) -> None:
    """Pasa una petición por el middleware y anota el contexto de registro que ve la aplicación."""

    async def inner_app(scope: object, receive: object, send: object) -> None:
        seen.append(dict(structlog.contextvars.get_contextvars()))
        await send({"type": "http.response.start", "status": 200, "headers": []})  # type: ignore[operator]
        await send({"type": "http.response.body", "body": b""})  # type: ignore[operator]

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, object]) -> None:
        return None

    scope = {"type": "http", "path": path, "headers": []}
    await RequestIdMiddleware(inner_app)(scope, receive, send)  # type: ignore[arg-type]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (f"/api/v1/sessions/{SESSION_ID}", "3f2a9c1e"),
        (f"/api/v1/sessions/{SESSION_ID}/estimate", "3f2a9c1e"),
        # Otras grafías del mismo UUID que el endpoint acepta: siempre la forma canónica.
        (f"/api/v1/sessions/{SESSION_ID.upper()}/estimate", "3f2a9c1e"),
        (f"/api/v1/sessions/{SESSION_ID.replace('-', '')}", "3f2a9c1e"),
        ("/api/v1/sessions/no-es-un-uuid", None),
        ("/api/v1/sessions", None),
        ("/api/v1/estimate", None),
    ],
    ids=["estado", "turno", "mayusculas", "sin_guiones", "mal_formado", "coleccion", "sin_sesion"],
)
async def test_session_of_the_path_is_bound_before_the_application_runs(
    path: str, expected: str | None
) -> None:
    # El framework lee el formulario de un turno antes de resolver las dependencias: si la sesión
    # la vinculara el endpoint, el 400 de un formulario ilegible se registraría sin ella.
    seen: list[dict[str, object]] = []

    await call_middleware(path, seen)

    assert seen[0].get("session") == expected
    assert "request_id" in seen[0]


@pytest.mark.anyio
async def test_log_context_does_not_leak_into_the_next_request() -> None:
    # Las dos peticiones pasan por la misma tarea, como en un servidor que reutiliza el contexto:
    # sin la limpieza del middleware, la segunda heredaría el campo `session` de la primera.
    seen: list[dict[str, object]] = []

    await call_middleware(f"/api/v1/sessions/{SESSION_ID}/estimate", seen)
    await call_middleware("/api/v1/estimate", seen)

    assert seen[0]["session"] == "3f2a9c1e"
    assert "session" not in seen[1]
    assert seen[1]["request_id"] != seen[0]["request_id"]
    assert structlog.contextvars.get_contextvars() == {}


SESSION_HEX = SESSION_ID.replace("-", "")
OTHER_SESSION_ID = "0a1b2c3d-1111-4222-8333-444455556666"


async def call_with_request_id(
    path: str, incoming: str, *, query: bytes = b""
) -> tuple[str, dict[str, object]]:
    """Pasa por el middleware una petición con `X-Request-ID`.

    Devuelve el identificador de la cabecera de la respuesta y el contexto de registro que vio
    la aplicación.
    """
    seen: list[dict[str, object]] = []
    sent: list[dict[str, object]] = []

    async def inner_app(scope: object, receive: object, send: object) -> None:
        seen.append(dict(structlog.contextvars.get_contextvars()))
        await send({"type": "http.response.start", "status": 200, "headers": []})  # type: ignore[operator]
        await send({"type": "http.response.body", "body": b""})  # type: ignore[operator]

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b""}

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "path": path,
        "query_string": query,
        "headers": [(b"x-request-id", incoming.encode("latin-1"))],
    }
    await RequestIdMiddleware(inner_app)(scope, receive, send)  # type: ignore[arg-type]
    headers = dict(sent[0]["headers"])  # type: ignore[call-overload]
    return headers[b"x-request-id"].decode(), seen[0]


def reveals_the_session(text: str) -> bool:
    """Si un texto contiene el identificador de la sesión, con cualquier separador o caja."""
    return SESSION_HEX in re.sub(r"[._-]", "", text).lower()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "incoming",
    [
        SESSION_ID,
        SESSION_ID.upper(),
        SESSION_HEX,
        SESSION_ID.replace("-", "_"),
        SESSION_ID.replace("-", "."),
        f"turno-{SESSION_ID}",
        f"{SESSION_HEX}.2",
    ],
    ids=[
        "tal_cual",
        "mayusculas",
        "sin_guiones",
        "guiones_bajos",
        "puntos",
        "con_prefijo",
        "con_sufijo",
    ],
)
@pytest.mark.parametrize(
    ("path", "query"),
    [
        (f"/api/v1/sessions/{SESSION_ID}/estimate", b""),
        (f"/api/v1/sessions/{SESSION_HEX}", b""),
        (f"/api/v1/sessions/{SESSION_ID.upper()}", b""),
        ("/api/v1/sessions", f"session_id={SESSION_ID}".encode()),
        ("/api/v1/sessions", f"next=%2Fsessions%2F{SESSION_ID}".encode()),
        (f"/api/v1/sessions//{SESSION_ID}", b""),
        (f"/api/v1/Sessions/{SESSION_ID}/estimate", b""),
    ],
    ids=[
        "turno",
        "ruta_sin_guiones",
        "ruta_en_mayusculas",
        "query",
        "query_tras_un_escape",
        "barra_doble",
        "ruta_mal_escrita",
    ],
)
async def test_request_id_that_repeats_an_identifier_of_the_url_is_replaced(
    path: str, query: bytes, incoming: str
) -> None:
    # El servidor recorta ese identificador en la URL que registra: si volviera entero como
    # `request_id`, quedaría escrito en todos los eventos de la petición y en la respuesta.
    request_id, context = await call_with_request_id(path, incoming, query=query)

    assert request_id != incoming
    assert context["request_id"] == request_id
    assert not reveals_the_session(request_id)
    assert not reveals_the_session(str(context))


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "query", "incoming"),
    [
        ("/api/v1/estimate", b"", SESSION_ID),
        ("/api/v1/sessions", b"", SESSION_HEX),
        (f"/api/v1/sessions/{OTHER_SESSION_ID}/estimate", b"", SESSION_ID),
        ("/api/v1/sessions", f"session_id={OTHER_SESSION_ID}".encode(), SESSION_ID),
        (f"/api/v1/sessions/{SESSION_ID}/estimate", b"", "abc-123"),
        # Los 8 caracteres que ya muestran los registros no revelan nada más.
        (f"/api/v1/sessions/{SESSION_ID}/estimate", b"", "3f2a9c1e"),
    ],
    ids=[
        "sin_sesion",
        "al_crear_la_sesion",
        "otra_sesion_en_la_ruta",
        "otra_sesion_en_la_query",
        "valor_corriente",
        "sesion_abreviada",
    ],
)
async def test_request_id_that_is_not_in_the_url_is_propagated(
    path: str, query: bytes, incoming: str
) -> None:
    # Un UUID es el formato habitual de un identificador de correlación (el formulario envía
    # uno): solo se descarta el que repite un identificador de la URL de esa misma petición.
    request_id, context = await call_with_request_id(path, incoming, query=query)

    assert request_id == incoming
    assert context["request_id"] == incoming
