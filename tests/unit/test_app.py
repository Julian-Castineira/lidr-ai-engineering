"""Aplicación completa: arranque, /health, OpenAPI y configuración del registro."""

import logging
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import __version__
from app.config import Settings, get_settings
from app.main import SDK_LOGGERS, app
from app.prompts.loader import PromptLoader, get_prompt_loader
from app.routers.estimations import get_llm_gateway
from app.schemas.session import ProjectMetadata
from app.services.attachments import AttachmentExtractor
from app.services.llm_gateway import LLMGateway
from app.services.project_memory import MemoryUpdate
from tests import documents
from tests.conftest import FAKE_GEMINI_KEY, FAKE_KEY, FakeLiteLLM, make_model_response

ESTIMATION_PARAMS = {
    "project_type": "web_saas",
    "detail_level": "medium",
    "output_format": "line_items",
}
TRANSCRIPTION = "Cliente: queremos una landing con formulario conectado al CRM y un blog sencillo."


def make_settings(**env: str) -> Settings:
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


@pytest.fixture
def use_settings() -> Iterator[Callable[[Callable[[], Settings]], None]]:
    def apply(factory: Callable[[], Settings]) -> None:
        app.dependency_overrides[get_settings] = factory

    yield apply
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def use_fake_gateway(settings: Settings, fake: FakeLiteLLM) -> None:
    gateway = LLMGateway.from_settings(
        settings, completion=fake.completion, acompletion=fake.acompletion
    )
    app.dependency_overrides[get_llm_gateway] = lambda: gateway


def test_health(use_settings: Callable[[Callable[[], Settings]], None]) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY, APP_ENV="test")
    fake = FakeLiteLLM()
    use_settings(lambda: settings)
    use_fake_gateway(settings, fake)

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "version": __version__, "environment": "test"}
    assert fake.calls == []


def test_openapi_and_docs(use_settings: Callable[[Callable[[], Settings]], None]) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with TestClient(app) as client:
        schema = client.get("/openapi.json").json()
        docs = client.get("/docs")

    assert docs.status_code == 200
    assert schema["info"]["title"] == "Estimador CAG"
    assert schema["info"]["version"] == __version__
    assert schema["info"]["description"]
    assert set(schema["paths"]) == {
        "/api/v1/estimate",
        "/api/v1/estimate/stream",
        "/api/v1/sessions",
        "/api/v1/sessions/{session_id}",
        "/api/v1/sessions/{session_id}/estimate",
        "/api/v1/sessions/{session_id}/estimate/stream",
        "/health",
    }
    operation = schema["paths"]["/api/v1/estimate"]["post"]
    assert operation["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "EstimationRequest"
    )
    assert {"200", "422", "502", "503", "504"} <= set(operation["responses"])
    response_schema = schema["components"]["schemas"]["EstimationResponse"]
    assert {"fallback_used", "cache_hit"} <= set(response_schema["properties"])


def referenced(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    """Componente al que apunta la referencia `$ref` de un nodo del esquema OpenAPI."""
    component: dict[str, Any] = schema["components"]["schemas"][node["$ref"].rsplit("/", 1)[-1]]
    return component


def json_model(response: dict[str, Any]) -> str:
    """Nombre del modelo JSON de una respuesta documentada."""
    reference: str = response["content"]["application/json"]["schema"]["$ref"]
    return reference.rsplit("/", 1)[-1]


def test_openapi_documents_the_session_endpoints(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with TestClient(app) as client:
        schema = client.get("/openapi.json").json()

    paths = schema["paths"]
    create = paths["/api/v1/sessions"]["post"]
    read = paths["/api/v1/sessions/{session_id}"]["get"]
    turn = paths["/api/v1/sessions/{session_id}/estimate"]["post"]
    # Creación: sin cuerpo, 201 con el estado.
    assert "requestBody" not in create
    assert json_model(create["responses"]["201"]) == "SessionStateResponse"
    # Estado: el identificador es un UUID de la ruta; 404 con el error de sesión.
    assert [(p["name"], p["in"], p["schema"]["format"]) for p in read["parameters"]] == [
        ("session_id", "path", "uuid")
    ]
    assert json_model(read["responses"]["200"]) == "SessionStateResponse"
    assert json_model(read["responses"]["404"]) == "SessionErrorResponse"
    # Turno: formulario multipart con sus cuatro campos obligatorios, los valores de cada
    # parámetro y los adjuntos, una lista de ficheros que no es obligatoria.
    assert list(turn["requestBody"]["content"]) == ["multipart/form-data"]
    form = referenced(schema, turn["requestBody"]["content"]["multipart/form-data"]["schema"])
    fields = {"transcript", "project_type", "detail_level", "output_format"}
    assert set(form["required"]) == fields
    assert set(form["properties"]) == fields | {"attachments"}
    assert form["properties"]["transcript"]["type"] == "string"
    assert all(form["properties"][name]["description"] for name in form["properties"])
    attachments = form["properties"]["attachments"]
    assert attachments["type"] == "array"
    assert attachments["items"] == {"type": "string", "format": "binary"}
    assert "anyOf" not in attachments
    for mentioned in ("PDF", ".docx", "ATTACHMENTS_MAX_FILES"):
        assert mentioned in attachments["description"]
    allowed = {
        name: referenced(schema, form["properties"][name])["enum"]
        for name in ("project_type", "detail_level", "output_format")
    }
    assert allowed == {
        "project_type": ["mobile_app", "web_saas", "internal_tool", "data_pipeline"],
        "detail_level": ["summary", "medium", "detailed"],
        "output_format": ["phases_table", "line_items", "narrative"],
    }
    # La versión del prompt no se elige por petición: el único parámetro es el de la ruta.
    assert [p["name"] for p in turn["parameters"]] == ["session_id"]
    assert {"200", "400", "404", "409", "413", "422", "502", "503", "504"} <= set(turn["responses"])
    assert "32 MiB" in turn["responses"]["413"]["description"]
    assert json_model(turn["responses"]["200"]) == "SessionEstimationResponse"
    assert json_model(turn["responses"]["404"]) == "SessionErrorResponse"
    assert json_model(turn["responses"]["409"]) == "SessionErrorResponse"
    assert turn["responses"]["400"]["description"]
    components = schema["components"]["schemas"]
    assert components["SessionErrorDetail"]["properties"]["error_type"]["enum"] == [
        "session_not_found",
        "session_busy",
    ]
    turn_response = set(components["SessionEstimationResponse"]["properties"])
    assert set(components["EstimationResponse"]["properties"]) < turn_response
    assert {"session_id", "turn", "project_metadata", "memory_updated"} <= turn_response
    assert "attachments" in turn_response
    assert set(components["AttachmentSummary"]["properties"]) == {
        "filename",
        "type",
        "pages",
        "pages_without_text",
        "chars",
    }
    assert "attachments" not in components["SessionStateResponse"]["properties"]
    assert set(components["SessionStateResponse"]["properties"]) == {
        "session_id",
        "turn_count",
        "history_turns",
        "max_turns",
        "project_metadata",
    }
    # Los errores de sesión no aparecen en los endpoints sin sesión.
    assert {"404", "409"}.isdisjoint(paths["/api/v1/estimate"]["post"]["responses"])
    assert "sesiones" in schema["info"]["description"]


def test_startup_fails_without_api_key(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings())

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"), TestClient(app):
        pass


def test_startup_with_gemini_as_primary_requires_its_key(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY, LLM_PROVIDER="gemini", LLM_MODEL="gemini-3.5-flash-lite"
        )
    )

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"), TestClient(app):
        pass


# Los tests de este fichero usan caplog a propósito, y no structlog.testing.capture_logs:
# comprueban la salida real tras configurar el registro en el lifespan (structlog sobre
# logging estándar), no solo los eventos emitidos.
def test_startup_without_backup_key_warns_and_serves(
    use_settings: Callable[[Callable[[], Settings]], None], caplog: pytest.LogCaptureFixture
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with caplog.at_level(logging.WARNING), TestClient(app):
        gateway = app.state.llm_gateway
        assert [route.provider for route in gateway.routes] == ["anthropic"]

    assert "GEMINI_API_KEY" in caplog.text
    assert FAKE_KEY not in caplog.text


def test_startup_builds_the_full_chain(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, GEMINI_API_KEY=FAKE_GEMINI_KEY))

    with TestClient(app):
        chain = [route.litellm_model for route in app.state.llm_gateway.routes]

    assert chain == ["anthropic/claude-haiku-5-5", "gemini/gemini-3.5-flash-lite"]


def test_startup_fails_with_invalid_configuration(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValidationError, match="LLM_PROVIDER"), TestClient(app):
        pass


def test_startup_fails_when_an_example_role_has_no_rate(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESTIMATION_HOURLY_RATES", '{"desarrollo": 60}')
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValueError, match="diseño"), TestClient(app):
        pass


def test_startup_fails_with_unknown_prompt_version(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESTIMATION_PROMPT_VERSION", "v99")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "ESTIMATION_PROMPT_VERSION" in message
    assert "v99" in message
    assert "v3" in message


def test_startup_fails_when_the_session_prompt_version_has_no_memory(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    # La v3 existe, pero sus plantillas no usan la memoria: las sesiones no la tendrían.
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, SESSION_PROMPT_VERSION="v3"))

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "SESSION_PROMPT_VERSION" in message
    assert "v3" in message
    assert "project_metadata" in message


def test_startup_fails_with_unknown_session_prompt_version(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, SESSION_PROMPT_VERSION="v99"))

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "SESSION_PROMPT_VERSION" in message
    assert "v99" in message
    # Nombra las versiones disponibles.
    assert "v3, v4" in message


USER_WITH_ATTACHMENTS = "{% if attachments %}Adjuntos.{% endif %}{{ transcription }}"
USER_WITHOUT_ATTACHMENTS = "{{ transcription }}"
SYSTEM_WITH_MEMORY = "{% if project_metadata %}Memoria.{% endif %}"


def write_templates(
    root: Path, use_case: str, version: str, system: str, user: str = USER_WITH_ATTACHMENTS
) -> None:
    folder = root / use_case / version
    folder.mkdir(parents=True)
    (folder / "system.j2").write_text(system, encoding="utf-8")
    (folder / "user.j2").write_text(user, encoding="utf-8")
    (folder / "examples.j2").write_text("", encoding="utf-8")


def test_startup_accepts_any_session_version_whose_templates_use_the_memory(
    use_settings: Callable[[Callable[[], Settings]], None], tmp_path: Path
) -> None:
    write_templates(tmp_path, "estimation", "v3", "Sistema sin memoria.")
    write_templates(tmp_path, "estimation", "v7", "{% if project_metadata %}Memoria.{% endif %}")
    write_templates(tmp_path, "project_memory", "v1", "Extrae los hechos.")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, SESSION_PROMPT_VERSION="v7"))
    app.dependency_overrides[get_prompt_loader] = lambda: PromptLoader(tmp_path)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


def session_templates_without_attachments(root: Path) -> None:
    write_templates(root, "estimation", "v3", "Sistema sin memoria.")
    write_templates(root, "estimation", "v7", SYSTEM_WITH_MEMORY, USER_WITHOUT_ATTACHMENTS)
    write_templates(root, "project_memory", "v1", "Extrae los hechos.")


def test_startup_fails_when_the_session_templates_do_not_use_the_attachments(
    use_settings: Callable[[Callable[[], Settings]], None], tmp_path: Path
) -> None:
    # Con esa versión, los turnos aceptarían ficheros, los validarían y no llegarían al modelo.
    session_templates_without_attachments(tmp_path)
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY, SESSION_PROMPT_VERSION="v7", ATTACHMENTS_MAX_FILES="3"
        )
    )
    app.dependency_overrides[get_prompt_loader] = lambda: PromptLoader(tmp_path)

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "SESSION_PROMPT_VERSION" in message
    assert "ATTACHMENTS_MAX_FILES" in message
    assert "v7" in message


def test_startup_accepts_session_templates_without_attachments_when_they_are_disabled(
    use_settings: Callable[[Callable[[], Settings]], None], tmp_path: Path
) -> None:
    session_templates_without_attachments(tmp_path)
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY, SESSION_PROMPT_VERSION="v7", ATTACHMENTS_MAX_FILES="0"
        )
    )
    app.dependency_overrides[get_prompt_loader] = lambda: PromptLoader(tmp_path)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


def test_startup_accepts_the_real_templates_with_the_default_attachment_limits(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY)
    assert settings.attachments_max_files > 0
    use_settings(lambda: settings)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200


def test_startup_fails_without_the_memory_extraction_templates(
    use_settings: Callable[[Callable[[], Settings]], None], tmp_path: Path
) -> None:
    write_templates(tmp_path, "estimation", "v3", "Sistema sin memoria.")
    write_templates(tmp_path, "estimation", "v4", "{% if project_metadata %}Memoria.{% endif %}")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))
    app.dependency_overrides[get_prompt_loader] = lambda: PromptLoader(tmp_path)

    with pytest.raises(RuntimeError) as exc_info, TestClient(app):
        pass

    message = str(exc_info.value)
    assert "project_memory" in message
    assert "v1" in message


def test_startup_creates_the_session_store_from_the_configuration(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY,
            SESSION_MAX_SESSIONS="7",
            SESSION_TTL_S="120",
            SESSION_MAX_TURNS="3",
            SESSION_MAX_HISTORY_CHARS="40",
        )
    )

    with TestClient(app):
        store = app.state.session_store
        session = store.create()
        for _ in range(2):
            session.commit_turn(
                user_message="m" * 15, estimation="e" * 15, project_metadata=ProjectMetadata()
            )
        state = session.state()

    assert (store.max_sessions, store.ttl_s) == (7, 120)
    assert state.max_turns == 3
    # Con un presupuesto de 40 caracteres, de dos turnos de 30 solo se conserva el último.
    assert (state.turn_count, state.history_turns) == (2, 1)


def test_startup_creates_the_attachment_extractor_from_the_configuration(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(
        lambda: make_settings(
            ANTHROPIC_API_KEY=FAKE_KEY,
            ATTACHMENTS_MAX_FILES="2",
            ATTACHMENTS_MAX_FILE_BYTES="1000",
            ATTACHMENTS_MAX_PAGES="7",
            ATTACHMENTS_MAX_UNCOMPRESSED_BYTES="2000",
            ATTACHMENTS_TIMEOUT_S="3",
            ESTIMATION_MAX_TRANSCRIPTION_CHARS="5000",
        )
    )

    with TestClient(app):
        extractor = app.state.attachment_extractor

    assert isinstance(extractor, AttachmentExtractor)
    assert (extractor.max_files, extractor.max_file_bytes, extractor.max_pages) == (2, 1000, 7)
    assert (extractor.max_uncompressed_bytes, extractor.timeout_s) == (2000, 3.0)
    # El presupuesto de texto es el del mensaje: lo comparten.
    assert extractor.max_chars == 5000


@pytest.mark.anyio
async def test_health_answers_while_the_extraction_of_a_turn_is_running(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY)
    fake = FakeLiteLLM(
        {
            "anthropic/claude-haiku-5-5": [
                make_model_response("## Estimación: Portal\n\n**Total de horas:** 80"),
                # Un turno con adjuntos extrae la memoria en dos consultas.
                make_model_response(MemoryUpdate.empty().model_dump_json()),
                make_model_response(MemoryUpdate.empty().model_dump_json()),
            ]
        }
    )
    use_settings(lambda: settings)
    use_fake_gateway(settings, fake)
    entered, release = threading.Event(), threading.Event()

    def held_clock() -> float:
        # Lo lee el extractor dentro de su hilo: ahí se queda hasta que el test lo suelta.
        entered.set()
        assert release.wait(timeout=10), "el test no soltó la extracción"
        return 0.0

    turns: list[httpx.Response] = []
    # La aplicación real con su arranque: el extractor es el que crea el `lifespan`, con otro
    # reloj.
    async with app.router.lifespan_context(app):
        created = app.state.attachment_extractor
        app.state.attachment_extractor = AttachmentExtractor.from_settings(
            settings, clock=held_clock
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            session_id = (await client.post("/api/v1/sessions")).json()["session_id"]

            async def turn() -> None:
                form = {"transcript": "Estima este proyecto", **ESTIMATION_PARAMS}
                turns.append(
                    await client.post(
                        f"/api/v1/sessions/{session_id}/estimate",
                        files=[
                            *((name, (None, value)) for name, value in form.items()),
                            ("attachments", ("propuesta.pdf", documents.text_pdf("Portal web"))),
                        ],
                    )
                )

            with anyio.fail_after(20):
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(turn)
                    while not entered.is_set():
                        await anyio.sleep(0.005)
                    health = await client.get("/health")
                    still_extracting = turns == []
                    release.set()

    assert isinstance(created, AttachmentExtractor)
    assert (health.status_code, health.json()["status"]) == (200, "healthy")
    assert still_extracting
    (answer,) = turns
    assert answer.status_code == 200
    assert answer.json()["attachments"][0]["filename"] == "propuesta.pdf"


def test_each_startup_begins_without_sessions(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with TestClient(app) as client:
        session_id = client.post("/api/v1/sessions").json()["session_id"]
        assert client.get(f"/api/v1/sessions/{session_id}").status_code == 200
    # Las sesiones viven en la memoria del proceso: un arranque nuevo no las conserva.
    with TestClient(app) as client:
        assert client.get(f"/api/v1/sessions/{session_id}").status_code == 404


def test_startup_error_does_not_reveal_secrets(
    use_settings: Callable[[Callable[[], Settings]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY))

    with pytest.raises(ValidationError) as exc_info, TestClient(app):
        pass

    assert FAKE_KEY not in str(exc_info.value)


def test_log_level_warning_hides_info(
    use_settings: Callable[[Callable[[], Settings]], None], caplog: pytest.LogCaptureFixture
) -> None:
    settings = make_settings(ANTHROPIC_API_KEY=FAKE_KEY, LOG_LEVEL="WARNING")
    use_settings(lambda: settings)
    use_fake_gateway(
        settings,
        FakeLiteLLM({"anthropic/claude-haiku-5-5": [make_model_response("## Estimación")]}),
    )

    with caplog.at_level(logging.DEBUG), TestClient(app) as client:
        response = client.post(
            "/api/v1/estimate", json={"transcription": TRANSCRIPTION, **ESTIMATION_PARAMS}
        )

    assert response.status_code == 200
    assert not any("estimation_completed" in record.getMessage() for record in caplog.records)


def test_debug_level_keeps_sdk_loggers_quiet(
    use_settings: Callable[[Callable[[], Settings]], None],
) -> None:
    # A nivel DEBUG los SDK y LiteLLM registrarían el cuerpo de la petición (la transcripción).
    use_settings(lambda: make_settings(ANTHROPIC_API_KEY=FAKE_KEY, LOG_LEVEL="DEBUG"))

    assert {"LiteLLM", "LiteLLM Router", "LiteLLM Proxy"} <= set(SDK_LOGGERS)
    with TestClient(app):
        assert logging.getLogger("app").getEffectiveLevel() == logging.DEBUG
        for name in SDK_LOGGERS:
            assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
