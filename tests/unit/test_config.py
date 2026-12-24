import re
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import MAX_ATTACHMENT_FILES, MAX_TURN_BODY_BYTES, Settings

ROOT = Path(__file__).resolve().parents[2]
FAKE_KEY = "fake-test-key-not-a-real-secret"


def make_settings(**env: str) -> Settings:
    # _env_file=None: los tests no deben depender de un .env local.
    return Settings(_env_file=None, **env)  # type: ignore[call-arg]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [
        "ANTHROPIC_API_KEY",
        "LLM_MODEL",
        "LLM_TEMPERATURE",
        "LLM_EFFORT",
        "LLM_MAX_TOKENS",
        "LLM_TIMEOUT_S",
        "LLM_MAX_RETRIES",
        "LLM_LEGACY_MODEL",
        "LLM_LEGACY_API_VERSION",
        "LLM_PRICING_JSON",
        "LLM_PROVIDER",
        "APP_ENV",
        "LOG_LEVEL",
        "ESTIMATION_HOURLY_RATES",
        "ESTIMATION_MAX_TRANSCRIPTION_CHARS",
        "ESTIMATION_PROMPT_VERSION",
        "GEMINI_API_KEY",
        "LLM_FALLBACK_MODELS",
        "CACHE_ENABLED",
        "CACHE_TTL_S",
        "CACHE_URL",
        "CACHE_MAX_ENTRIES",
        "LOG_FORMAT",
        "ESTIMATION_API_URL",
        "ESTIMATION_API_TIMEOUT_S",
        "SESSION_MAX_TURNS",
        "SESSION_MAX_HISTORY_CHARS",
        "SESSION_TTL_S",
        "SESSION_MAX_SESSIONS",
        "SESSION_PROMPT_VERSION",
        "SESSION_MEMORY_MAX_TOKENS",
        "SESSION_MEMORY_EFFORT",
        "ATTACHMENTS_MAX_FILES",
        "ATTACHMENTS_MAX_FILE_BYTES",
        "ATTACHMENTS_MAX_PAGES",
        "ATTACHMENTS_MAX_UNCOMPRESSED_BYTES",
        "ATTACHMENTS_TIMEOUT_S",
    ]:
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    settings = make_settings()

    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == FAKE_KEY
    assert settings.model == "claude-haiku-5-5"
    assert settings.max_tokens == 4096
    assert settings.temperature is None
    assert settings.effort is None
    assert settings.timeout_s == 60
    assert settings.max_retries == 2
    assert settings.legacy_model == "claude-haiku-4-5-20251001"
    assert settings.legacy_api_version == "2023-06-01"


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_MODEL", "claude-haiku-4-5")
    monkeypatch.setenv("LLM_TEMPERATURE", "0.3")
    monkeypatch.setenv("LLM_EFFORT", "low")
    monkeypatch.setenv("LLM_MAX_TOKENS", "1000")
    settings = make_settings()

    assert settings.model == "claude-haiku-4-5"
    assert settings.temperature == 0.3
    assert settings.effort == "low"
    assert settings.max_tokens == 1000


def test_api_key_is_optional_at_load_time() -> None:
    assert make_settings().anthropic_api_key is None


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("LLM_TEMPERATURE", "1.5"),
        ("LLM_TEMPERATURE", "-0.1"),
        ("LLM_EFFORT", "extreme"),
        ("LLM_MAX_TOKENS", "0"),
    ],
)
def test_invalid_values_name_the_variable(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError) as exc_info:
        make_settings()

    field = variable.removeprefix("LLM_").lower()
    assert field in str(exc_info.value)


def test_api_key_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    settings = make_settings()

    assert FAKE_KEY not in repr(settings)
    assert FAKE_KEY not in str(settings)
    assert FAKE_KEY not in settings.model_dump_json()


def test_env_example_matches_settings() -> None:
    content = (ROOT / ".env.example").read_text(encoding="utf-8")
    documented = set(re.findall(r"^#?\s*([A-Z_]+)=", content, flags=re.M))

    # Los campos con alias se leen sin el prefijo LLM_.
    expected = {
        field.validation_alias if isinstance(field.validation_alias, str) else f"LLM_{name.upper()}"
        for name, field in Settings.model_fields.items()
    }
    assert documented == expected


def test_env_example_has_no_real_key() -> None:
    content = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"ANTHROPIC_API_KEY=\S", content)


def test_env_example_loads_as_dotenv(tmp_path: Path) -> None:
    # Las variables vacías de .env.example deben tratarse como «no definidas».
    env_file = tmp_path / ".env"
    env_file.write_text((ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")

    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]

    assert settings.anthropic_api_key is None
    assert settings.temperature is None
    assert settings.effort is None
    assert settings.model == "claude-haiku-5-5"


def test_app_defaults() -> None:
    settings = make_settings()

    assert settings.provider == "anthropic"
    assert settings.app_env == "development"
    assert settings.log_level == "INFO"
    assert settings.estimation_hourly_rates == {
        "desarrollo": Decimal("62.50"),
        "diseño": Decimal("50.00"),
        "gestión": Decimal("55.00"),
        "QA": Decimal("45.00"),
    }
    assert settings.estimation_max_transcription_chars == 60_000


def test_app_variables_are_read_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setenv("ESTIMATION_HOURLY_RATES", '{"desarrollo": 70, "QA": 40.5}')
    monkeypatch.setenv("ESTIMATION_MAX_TRANSCRIPTION_CHARS", "1000")
    settings = make_settings()

    assert settings.app_env == "production"
    assert settings.log_level == "WARNING"
    assert settings.estimation_hourly_rates == {"desarrollo": Decimal("70"), "QA": Decimal("40.5")}
    assert settings.estimation_max_transcription_chars == 1000


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("LLM_PROVIDER", "openai"),
        ("APP_ENV", "staging"),
        ("LOG_LEVEL", "VERBOSE"),
        ("ESTIMATION_HOURLY_RATES", '{"desarrollo": 0}'),
        ("ESTIMATION_HOURLY_RATES", '{"desarrollo": -10}'),
        ("ESTIMATION_HOURLY_RATES", "{}"),
        ("ESTIMATION_MAX_TRANSCRIPTION_CHARS", "49"),
        ("LLM_FALLBACK_MODELS", "gpt-4o"),
        ("LLM_FALLBACK_MODELS", "openai/gpt-4o"),
        ("LLM_FALLBACK_MODELS", "gemini/"),
        ("CACHE_TTL_S", "0"),
        ("CACHE_MAX_ENTRIES", "0"),
        ("CACHE_ENABLED", "quizas"),
        ("LOG_FORMAT", "xml"),
        ("ESTIMATION_PROMPT_VERSION", "3"),
        ("ESTIMATION_PROMPT_VERSION", "v0"),
        ("ESTIMATION_PROMPT_VERSION", "../v3"),
        ("ESTIMATION_API_URL", "ftp://ejemplo"),
        ("ESTIMATION_API_URL", "127.0.0.1:8000"),
        ("ESTIMATION_API_TIMEOUT_S", "0"),
        ("SESSION_MAX_TURNS", "0"),
        ("SESSION_MAX_TURNS", "-1"),
        ("SESSION_MAX_HISTORY_CHARS", "0"),
        ("SESSION_MAX_HISTORY_CHARS", "-100"),
        ("SESSION_TTL_S", "0"),
        ("SESSION_TTL_S", "-3600"),
        ("SESSION_MAX_SESSIONS", "0"),
        ("SESSION_MAX_SESSIONS", "-1"),
        ("SESSION_MEMORY_MAX_TOKENS", "0"),
        ("SESSION_PROMPT_VERSION", "4"),
        ("SESSION_PROMPT_VERSION", "../v4"),
        ("SESSION_MEMORY_EFFORT", "turbo"),
        ("ATTACHMENTS_MAX_FILES", "6"),
        ("ATTACHMENTS_MAX_FILES", "-1"),
        ("ATTACHMENTS_MAX_FILE_BYTES", "0"),
        ("ATTACHMENTS_MAX_FILE_BYTES", "-1"),
        ("ATTACHMENTS_MAX_PAGES", "0"),
        ("ATTACHMENTS_MAX_PAGES", "-5"),
        ("ATTACHMENTS_MAX_UNCOMPRESSED_BYTES", "0"),
        ("ATTACHMENTS_MAX_UNCOMPRESSED_BYTES", "-1"),
        ("ATTACHMENTS_TIMEOUT_S", "0"),
        ("ATTACHMENTS_TIMEOUT_S", "-2.5"),
    ],
)
def test_invalid_app_values_name_the_variable(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError) as exc_info:
        make_settings()

    # El error nombra la variable de entorno tal como se escribe en .env.
    assert variable in str(exc_info.value)


def test_provider_accepts_gemini(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "gemini")

    assert make_settings().provider == "gemini"


def test_gemini_key_is_optional_and_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make_settings().gemini_api_key is None

    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    settings = make_settings()

    assert settings.gemini_api_key is not None
    assert settings.gemini_api_key.get_secret_value() == FAKE_KEY
    assert FAKE_KEY not in repr(settings)


def test_fallback_models_default() -> None:
    assert make_settings().fallback_models == ["gemini/gemini-3.5-flash-lite"]


def test_fallback_models_are_comma_separated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "LLM_FALLBACK_MODELS", " gemini/gemini-3.5-flash-lite , anthropic/claude-haiku-4-5-20251001"
    )

    assert make_settings().fallback_models == [
        "gemini/gemini-3.5-flash-lite",
        "anthropic/claude-haiku-4-5-20251001",
    ]


def test_none_disables_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "none")

    assert make_settings().fallback_models == []


def test_empty_fallback_models_use_the_default(tmp_path: Path) -> None:
    # Como el resto de variables: vacía en .env equivale a no definida.
    env_file = tmp_path / ".env"
    env_file.write_text("LLM_FALLBACK_MODELS=\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.fallback_models == ["gemini/gemini-3.5-flash-lite"]


def test_cache_defaults() -> None:
    settings = make_settings()

    assert settings.cache_enabled is True
    assert settings.cache_ttl_s == 86_400
    assert settings.cache_url is None
    assert settings.cache_max_entries == 256


def test_cache_variables_are_read_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CACHE_ENABLED", "false")
    monkeypatch.setenv("CACHE_TTL_S", "60")
    monkeypatch.setenv("CACHE_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("CACHE_MAX_ENTRIES", "10")
    settings = make_settings()

    assert settings.cache_enabled is False
    assert settings.cache_ttl_s == 60
    assert settings.cache_url is not None
    assert settings.cache_url.get_secret_value() == "redis://localhost:6379/0"
    assert settings.cache_max_entries == 10


def test_cache_url_with_password_is_masked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CACHE_URL", "redis://:contrasena-de-prueba@localhost:6379/0")
    settings = make_settings()

    assert "contrasena-de-prueba" not in repr(settings)
    assert "contrasena-de-prueba" not in settings.model_dump_json()


def test_log_format_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make_settings().log_format == "auto"

    monkeypatch.setenv("LOG_FORMAT", "json")
    assert make_settings().log_format == "json"


def test_prompt_version_default_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    assert make_settings().estimation_prompt_version == "v3"

    monkeypatch.setenv("ESTIMATION_PROMPT_VERSION", "v12")
    assert make_settings().estimation_prompt_version == "v12"


def test_estimation_api_client_defaults_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = make_settings()
    assert settings.estimation_api_url == "http://127.0.0.1:8000"
    assert settings.estimation_api_timeout_s == 180

    monkeypatch.setenv("ESTIMATION_API_URL", "https://estimador.ejemplo.test")
    monkeypatch.setenv("ESTIMATION_API_TIMEOUT_S", "30.5")
    settings = make_settings()
    assert settings.estimation_api_url == "https://estimador.ejemplo.test"
    assert settings.estimation_api_timeout_s == 30.5


def test_session_defaults() -> None:
    settings = make_settings()

    assert settings.session_max_turns == 6
    assert settings.session_max_history_chars == 100_000
    assert settings.session_ttl_s == 3_600
    assert settings.session_max_sessions == 100
    assert settings.session_prompt_version == "v4"
    assert settings.session_memory_max_tokens == 2_048
    assert settings.session_memory_effort == "low"


def test_session_variables_are_read_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SESSION_MAX_TURNS", "3")
    monkeypatch.setenv("SESSION_MAX_HISTORY_CHARS", "5000")
    monkeypatch.setenv("SESSION_TTL_S", "120")
    monkeypatch.setenv("SESSION_MAX_SESSIONS", "2")
    monkeypatch.setenv("SESSION_PROMPT_VERSION", "v12")
    monkeypatch.setenv("SESSION_MEMORY_MAX_TOKENS", "512")
    monkeypatch.setenv("SESSION_MEMORY_EFFORT", "medium")
    settings = make_settings()

    assert settings.session_max_turns == 3
    assert settings.session_max_history_chars == 5_000
    assert settings.session_ttl_s == 120
    assert settings.session_max_sessions == 2
    assert settings.session_prompt_version == "v12"
    assert settings.session_memory_max_tokens == 512
    assert settings.session_memory_effort == "medium"


def test_empty_session_variables_use_the_defaults(tmp_path: Path) -> None:
    # Como el resto de variables: vacía en .env equivale a no definida.
    env_file = tmp_path / ".env"
    env_file.write_text("SESSION_PROMPT_VERSION=\nSESSION_MEMORY_EFFORT=\n", encoding="utf-8")

    settings = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert settings.session_prompt_version == "v4"
    assert settings.session_memory_effort == "low"


def test_attachment_defaults() -> None:
    settings = make_settings()

    assert settings.attachments_max_files == 3
    assert settings.attachments_max_file_bytes == 5_242_880
    assert settings.attachments_max_pages == 100
    assert settings.attachments_max_uncompressed_bytes == 10_485_760
    assert settings.attachments_timeout_s == 10


def test_attachment_variables_are_read_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", "2")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", "1024")
    monkeypatch.setenv("ATTACHMENTS_MAX_PAGES", "7")
    monkeypatch.setenv("ATTACHMENTS_MAX_UNCOMPRESSED_BYTES", "2048")
    monkeypatch.setenv("ATTACHMENTS_TIMEOUT_S", "0.5")
    settings = make_settings()

    assert settings.attachments_max_files == 2
    assert settings.attachments_max_file_bytes == 1_024
    assert settings.attachments_max_pages == 7
    assert settings.attachments_max_uncompressed_bytes == 2_048
    assert settings.attachments_timeout_s == 0.5


@pytest.mark.parametrize("value", ["0", "5"])
def test_attachment_file_count_accepts_its_bounds(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    # 0 desactiva los adjuntos; 5 es el máximo admisible.
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", value)

    assert make_settings().attachments_max_files == int(value)
    assert MAX_ATTACHMENT_FILES == 5


def test_turn_body_ceiling_is_32_mib() -> None:
    assert MAX_TURN_BODY_BYTES == 32 * 1024 * 1024


def test_attachment_limits_must_fit_in_the_turn_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", "5")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", "10485760")
    with pytest.raises(ValidationError) as exc_info:
        make_settings()

    message = str(exc_info.value)
    assert "ATTACHMENTS_MAX_FILES" in message
    assert "ATTACHMENTS_MAX_FILE_BYTES" in message


def test_attachment_limits_error_does_not_carry_the_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # El error de un validador de modelo incluiría todas las variables leídas, con las claves.
    password = "fake-pass-not-a-real-secret"
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("CACHE_URL", f"redis://:{password}@localhost:6379/0")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", "5")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", "10485760")
    with pytest.raises(ValidationError) as exc_info:
        make_settings()

    exposed = str(exc_info.value) + repr(exc_info.value.errors()) + exc_info.value.json()
    assert FAKE_KEY not in exposed
    assert password not in exposed


def test_attachment_limits_of_exactly_31_mib_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", "1")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", str(31 * 1024 * 1024))

    assert make_settings().attachments_max_file_bytes == 31 * 1024 * 1024

    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", str(31 * 1024 * 1024 + 1))
    with pytest.raises(ValidationError):
        make_settings()


def test_disabled_attachments_ignore_the_body_product(monkeypatch: pytest.MonkeyPatch) -> None:
    # Con 0 ficheros el producto es 0: cualquier tamaño por fichero cabe.
    monkeypatch.setenv("ATTACHMENTS_MAX_FILES", "0")
    monkeypatch.setenv("ATTACHMENTS_MAX_FILE_BYTES", str(64 * 1024 * 1024))

    assert make_settings().attachments_max_files == 0
