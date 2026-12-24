"""Configuración del registro estructurado: formato, niveles, terceros y redacción."""

import io
import json
import logging
from datetime import datetime

import pytest
import structlog

from app.config import Settings
from app.logging_config import SDK_LOGGERS, configure_logging


def make_settings(**env: str) -> Settings:
    return Settings(_env_file=None, ANTHROPIC_API_KEY="fake", **env)  # type: ignore[call-arg]


def configured(**env: str) -> io.StringIO:
    stream = io.StringIO()
    configure_logging(make_settings(**env), stream=stream)
    return stream


def json_lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_json_in_production() -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("estimation_completed", model="claude-haiku-5-5")

    (event,) = json_lines(stream)
    assert event["event"] == "estimation_completed"
    assert event["level"] == "info"
    assert event["model"] == "claude-haiku-5-5"
    assert event["logger"] == "app.test"
    timestamp = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
    assert timestamp.utcoffset() is not None
    assert timestamp.utcoffset().total_seconds() == 0  # type: ignore[union-attr]


def test_console_in_development() -> None:
    stream = configured(APP_ENV="development")

    structlog.get_logger("app.test").info("estimation_completed", model="claude-haiku-5-5")

    output = stream.getvalue()
    assert "estimation_completed" in output
    assert "claude-haiku-5-5" in output
    with pytest.raises(json.JSONDecodeError):
        json.loads(output.splitlines()[0])


def test_format_can_be_forced() -> None:
    stream = configured(APP_ENV="development", LOG_FORMAT="json")

    structlog.get_logger("app.test").info("evento")

    assert json_lines(stream)[0]["event"] == "evento"


def test_third_party_records_use_the_same_format() -> None:
    stream = configured(APP_ENV="production")

    logging.getLogger("tercero.cliente").warning("aviso de %s", "una biblioteca")

    (event,) = json_lines(stream)
    assert event["event"] == "aviso de una biblioteca"
    assert event["level"] == "warning"
    assert event["logger"] == "tercero.cliente"
    assert "timestamp" in event


def test_debug_keeps_sdk_and_litellm_loggers_quiet() -> None:
    configured(LOG_LEVEL="DEBUG")

    assert logging.getLogger("app").getEffectiveLevel() == logging.DEBUG
    assert {"anthropic", "httpx", "LiteLLM", "LiteLLM Router"} <= set(SDK_LOGGERS)
    for name in SDK_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


def test_log_level_filters_application_events() -> None:
    stream = configured(APP_ENV="production", LOG_LEVEL="WARNING")

    logger = structlog.get_logger("app.test")
    logger.info("informativo")
    logger.warning("aviso")

    assert [event["event"] for event in json_lines(stream)] == ["aviso"]


def test_uvicorn_loggers_propagate_to_root() -> None:
    uvicorn_logger = logging.getLogger("uvicorn.error")
    uvicorn_logger.addHandler(logging.NullHandler())
    uvicorn_logger.propagate = False

    stream = configured(APP_ENV="production")
    uvicorn_logger.info("arrancado")

    assert uvicorn_logger.propagate is True
    assert not uvicorn_logger.handlers
    assert json_lines(stream)[0]["event"] == "arrancado"


def test_configuring_twice_does_not_duplicate_output() -> None:
    configure_logging(make_settings(APP_ENV="production"), stream=io.StringIO())
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("una_vez")

    assert len(json_lines(stream)) == 1


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "messages",
        "content",
        "transcription",
        "prompt",
        "system",
        "estimation",
        "transcript",
        "history",
        "project_metadata",
        "session_id",
        "attachments",
        "filename",
    ],
)
def test_sensitive_fields_are_redacted(key: str) -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("evento", **{key: "Ana Pérez secreto"})

    (event,) = json_lines(stream)
    assert event[key] == "[REDACTED]"
    assert "Ana Pérez" not in stream.getvalue()


SESSION_ID = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"
OTHER_SESSION_ID = "0a1b2c3d-1111-4222-8333-444455556666"


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_uvicorn_access_line_shows_an_abbreviated_session(log_format: str) -> None:
    stream = configured(APP_ENV="production", LOG_FORMAT=log_format)

    # El formato y los argumentos con los que uvicorn registra cada acceso.
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        "127.0.0.1:50432",
        "POST",
        f"/api/v1/sessions/{SESSION_ID}/estimate",
        "1.1",
        200,
    )

    output = stream.getvalue()
    assert "POST /api/v1/sessions/3f2a9c1e/estimate HTTP/1.1" in output
    assert SESSION_ID not in output
    assert "5b7d" not in output


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"/api/v1/sessions/{SESSION_ID}", "/api/v1/sessions/3f2a9c1e"),
        (
            f"/api/v1/sessions/{SESSION_ID}/estimate?debug=1",
            "/api/v1/sessions/3f2a9c1e/estimate?debug=1",
        ),
        (f"/api/v1/sessions/{SESSION_ID}?debug=1", "/api/v1/sessions/3f2a9c1e?debug=1"),
        (
            f"GET /sessions/{SESSION_ID} y POST /sessions/{OTHER_SESSION_ID}/estimate",
            "GET /sessions/3f2a9c1e y POST /sessions/0a1b2c3d/estimate",
        ),
        # Un UUID sin guiones también es un identificador válido en la ruta.
        (
            f"/api/v1/sessions/{SESSION_ID.replace('-', '')}/estimate",
            "/api/v1/sessions/3f2a9c1e/estimate",
        ),
        ("/api/v1/sessions/3f2a9c1e/estimate", "/api/v1/sessions/3f2a9c1e/estimate"),
        ("/api/v1/sessions", "/api/v1/sessions"),
        ("/api/v1/estimate", "/api/v1/estimate"),
    ],
    ids=[
        "estado",
        "turno_con_query",
        "estado_con_query",
        "dos_rutas",
        "uuid_sin_guiones",
        "ya_abreviado",
        "coleccion",
        "otra_ruta",
    ],
)
def test_session_paths_are_abbreviated_in_any_text_field(text: str, expected: str) -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("evento", path=text, status=200)

    (event,) = json_lines(stream)
    assert event["path"] == expected
    assert event["status"] == 200


def test_session_path_in_the_event_text_is_abbreviated() -> None:
    stream = configured(APP_ENV="production")

    logging.getLogger("tercero.cliente").warning("fallo al llamar a /sessions/%s", SESSION_ID)

    (event,) = json_lines(stream)
    assert event["event"] == "fallo al llamar a /sessions/3f2a9c1e"


def test_session_path_in_a_traceback_is_abbreviated() -> None:
    stream = configured(APP_ENV="production")

    try:
        raise RuntimeError(f"fallo en /api/v1/sessions/{SESSION_ID}/estimate")
    except RuntimeError:
        structlog.get_logger("app.test").exception("error_inesperado")

    output = stream.getvalue()
    assert "/api/v1/sessions/3f2a9c1e/estimate" in output
    assert SESSION_ID not in output


def test_session_path_in_nested_values_is_abbreviated() -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info(
        "evento",
        request={"path": f"/api/v1/sessions/{SESSION_ID}/estimate", "method": "POST"},
        paths=[f"/sessions/{SESSION_ID}", ("GET", f"/sessions/{OTHER_SESSION_ID}/estimate")],
    )

    (event,) = json_lines(stream)
    assert event["request"] == {"path": "/api/v1/sessions/3f2a9c1e/estimate", "method": "POST"}
    assert event["paths"] == ["/sessions/3f2a9c1e", ["GET", "/sessions/0a1b2c3d/estimate"]]
    assert SESSION_ID not in stream.getvalue()
    assert OTHER_SESSION_ID not in stream.getvalue()


@pytest.mark.parametrize("log_format", ["json", "console"])
def test_session_path_in_an_object_value_is_abbreviated(log_format: str) -> None:
    stream = configured(APP_ENV="production", LOG_FORMAT=log_format)
    error = RuntimeError(f"fallo al llamar a http://127.0.0.1:8000/api/v1/sessions/{SESSION_ID}")

    # Un objeto como valor se registra con su repr: tampoco puede llevar el identificador.
    structlog.get_logger("app.test").warning("llamada_fallida", error=error)

    output = stream.getvalue()
    assert "/api/v1/sessions/3f2a9c1e" in output
    assert SESSION_ID not in output
    assert "5b7d" not in output


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f'ruta "/sessions/{SESSION_ID}" citada', 'ruta "/sessions/3f2a9c1e" citada'),
        (f"ruta '/sessions/{SESSION_ID}' citada", "ruta '/sessions/3f2a9c1e' citada"),
        (f"/sessions/{SESSION_ID}\\resto", "/sessions/3f2a9c1e\\resto"),
        (f"/sessions/{SESSION_ID}\nsegunda línea", "/sessions/3f2a9c1e\nsegunda línea"),
        (f"/sessions/{SESSION_ID}\ttabulado", "/sessions/3f2a9c1e\ttabulado"),
    ],
    ids=["comillas_dobles", "comillas_simples", "barra_invertida", "salto_de_linea", "tabulador"],
)
def test_abbreviating_a_session_path_keeps_the_json_line_valid(text: str, expected: str) -> None:
    stream = configured(APP_ENV="production")

    structlog.get_logger("app.test").info("evento", detalle=text)

    # El recorte se hace sobre la línea ya escrita: no puede comerse el escape de un carácter.
    (event,) = json_lines(stream)
    assert event["detalle"] == expected


def test_form_parser_warnings_are_not_logged() -> None:
    stream = configured(APP_ENV="production", LOG_LEVEL="DEBUG")
    parser_logger = logging.getLogger("python_multipart.multipart")

    # Los avisos del analizador citan bytes del cuerpo recibido; el 400 ya informa del fallo.
    parser_logger.warning("Expected boundary character %r, got %r at index %d", 45, 65, 2)
    parser_logger.info("Opening a file on disk")
    parser_logger.error("No boundary given")

    assert [line["event"] for line in json_lines(stream)] == ["No boundary given"]


@pytest.mark.parametrize("name", ["pypdf", "pypdf._reader", "pypdf.generic._data_structures"])
def test_pdf_library_records_are_not_logged(name: str) -> None:
    stream = configured(APP_ENV="production", LOG_LEVEL="DEBUG")
    library_logger = logging.getLogger(name)

    # Los avisos y los errores de pypdf citan valores del documento que analiza; lo que hace
    # falta para operar ya lo dice el evento session_attachments_rejected.
    library_logger.warning("Ignoring wrong pointing object %d %d (offset %d)", 4, 0, 1789)
    library_logger.error("Ana Pérez: invalid object")
    library_logger.critical("Ana Pérez: cannot continue")

    assert stream.getvalue() == ""


SESSION_HEX = SESSION_ID.replace("-", "")
# El identificador que el servicio genera para una petición también tiene forma de UUID.
REQUEST_ID = "9b2d7f4c6a1e4c3d8f5a0b1c2d3e4f5a"


def access_line(method: str, target: str, status: int) -> None:
    """Registra un acceso con el formato y los argumentos de uvicorn."""
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:50432", method, target, "1.1", status
    )


@pytest.mark.parametrize("log_format", ["json", "console"])
@pytest.mark.parametrize(
    ("target", "expected"),
    [
        (f"/api/v1/sessions?session_id={SESSION_ID}", "/api/v1/sessions?session_id=3f2a9c1e"),
        (f"/api/v1/sessions//{SESSION_ID}", "/api/v1/sessions//3f2a9c1e"),
        (f"/api/v1/Sessions/{SESSION_ID}/estimate", "/api/v1/Sessions/3f2a9c1e/estimate"),
        (f"/api/v1/session/{SESSION_HEX}", "/api/v1/session/3f2a9c1e"),
        (f"/api/v1/estimate?s={SESSION_ID.upper()}", "/api/v1/estimate?s=3F2A9C1E"),
        # Tras un escape de URL, que acaba en dos dígitos hexadecimales.
        (
            f"/health?next=%2Fapi%2Fv1%2F{SESSION_ID}%2Festimate",
            "/health?next=%2Fapi%2Fv1%2F3f2a9c1e%2Festimate",
        ),
        (
            f"/api/v1/sessions?a={SESSION_ID}&b={OTHER_SESSION_ID}",
            "/api/v1/sessions?a=3f2a9c1e&b=0a1b2c3d",
        ),
    ],
    ids=[
        "query",
        "barra_doble",
        "ruta_con_mayuscula",
        "sin_guiones",
        "uuid_en_mayusculas",
        "tras_un_escape",
        "dos_identificadores",
    ],
)
def test_server_records_abbreviate_the_identifiers_of_the_url(
    log_format: str, target: str, expected: str
) -> None:
    stream = configured(APP_ENV="production", LOG_FORMAT=log_format)
    structlog.contextvars.bind_contextvars(request_id=REQUEST_ID)

    access_line("GET", target, 404)

    output = stream.getvalue()
    assert f"GET {expected} HTTP/1.1" in output
    for identifier in (SESSION_ID, SESSION_ID.upper(), SESSION_HEX, OTHER_SESSION_ID):
        assert identifier not in output
    # El de la petición es un campo aparte: recortarlo rompería la correlación.
    assert REQUEST_ID in output


@pytest.mark.parametrize("log_format", ["json", "console"])
@pytest.mark.parametrize(
    ("logger_name", "message", "argument", "expected"),
    [
        # El intento de conexión WebSocket lo registra uvicorn por `uvicorn.error`.
        (
            "uvicorn.error",
            '127.0.0.1:50432 - "WebSocket %s" 403',
            f"/api/v1/sessions?session_id={SESSION_ID}",
            "WebSocket /api/v1/sessions?session_id=3f2a9c1e",
        ),
        # Las trazas ASGI (`--log-level trace`) citan la query de cada petición.
        (
            "uvicorn.asgi",
            "ASGI [1] Started scope=%s",
            {"path": "/api/v1/sessions", "query_string": f"session_id={SESSION_ID}".encode()},
            "session_id=3f2a9c1e'",
        ),
    ],
    ids=["websocket", "traza_asgi"],
)
def test_every_server_logger_abbreviates_the_identifiers(
    log_format: str, logger_name: str, message: str, argument: object, expected: str
) -> None:
    stream = configured(APP_ENV="production", LOG_FORMAT=log_format)

    logging.getLogger(logger_name).info(message, argument)

    output = stream.getvalue()
    assert expected in output
    assert SESSION_ID not in output


def test_identifiers_outside_server_records_are_not_abbreviated() -> None:
    stream = configured(APP_ENV="production")

    # Solo se recortan los registros del servidor HTTP: el identificador de una respuesta del
    # proveedor, por ejemplo, tiene que seguir sirviendo para reclamar una llamada.
    logging.getLogger("tercero.cliente").warning("respuesta %s descartada", OTHER_SESSION_ID)
    structlog.get_logger("app.test").info("evento", response_id=OTHER_SESSION_ID)

    third_party, application = json_lines(stream)
    assert third_party["event"] == f"respuesta {OTHER_SESSION_ID} descartada"
    assert application["response_id"] == OTHER_SESSION_ID


def test_server_records_keep_hexadecimal_strings_that_are_not_identifiers() -> None:
    stream = configured(APP_ENV="production")
    digest = "a3" * 32

    # Un resumen SHA-256 (64 dígitos) no tiene forma de UUID: no se recorta por la mitad.
    access_line("GET", f"/api/v1/blobs/{digest}", 404)

    (event,) = json_lines(stream)
    assert f"GET /api/v1/blobs/{digest} HTTP/1.1" in str(event["event"])
