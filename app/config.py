"""Configuración de la aplicación, leída de variables de entorno y de `.env`."""

from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Effort = Literal["low", "medium", "high", "xhigh", "max"]
Provider = Literal["anthropic", "gemini"]
PROVIDERS: tuple[Provider, ...] = ("anthropic", "gemini")
# Valor de LLM_FALLBACK_MODELS que desactiva los respaldos (vacía cuenta como no definida).
NO_FALLBACK = "none"
AppEnv = Literal["development", "test", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
LogFormat = Literal["auto", "console", "json"]
HourlyRate = Annotated[Decimal, Field(gt=0)]
# Versión de las plantillas de estimación (app/prompts/estimation/vN/) que se sirve por defecto.
DEFAULT_ESTIMATION_PROMPT_VERSION = "v3"
# Versión de esas plantillas que usan los turnos de una sesión: la primera con memoria del proyecto.
DEFAULT_SESSION_PROMPT_VERSION = "v4"
# Tamaño máximo del cuerpo de un turno de sesión. Es una constante porque la ruta lo fija al
# definirse, antes de que exista la configuración; por encima, el servidor responde 413.
MAX_TURN_BODY_BYTES = 32 * 1024 * 1024
# Lo que los adjuntos de un turno pueden ocupar como mucho: el resto del cuerpo queda para los
# campos de texto y los delimitadores del formulario.
MAX_TURN_ATTACHMENT_BYTES = MAX_TURN_BODY_BYTES - 1024 * 1024
# Máximo admisible de ATTACHMENTS_MAX_FILES: acota el envoltorio del bloque de adjuntos, que no
# cuenta en el presupuesto de texto del turno.
MAX_ATTACHMENT_FILES = 5

DEFAULT_HOURLY_RATES: dict[str, Decimal] = {
    "desarrollo": Decimal("62.50"),
    "diseño": Decimal("50.00"),
    "gestión": Decimal("55.00"),
    "QA": Decimal("45.00"),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        # `LLM_TEMPERATURE=` en .env significa «no definida», no cadena vacía.
        env_ignore_empty=True,
        extra="ignore",
    )

    # Nombre estándar de la variable, sin prefijo: es el que también lee el SDK.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    gemini_api_key: SecretStr | None = Field(default=None, validation_alias="GEMINI_API_KEY")
    model: str = "claude-haiku-5-5"
    # Sin valor por defecto: claude-haiku-5-5 rechaza cualquier temperatura distinta de 1.
    temperature: float | None = Field(default=None, ge=0.0, le=1.0)
    effort: Effort | None = None
    max_tokens: int = Field(default=4096, ge=1)
    timeout_s: float = Field(default=60.0, gt=0)
    max_retries: int = Field(default=2, ge=0)
    # Solo para los experimentos de parámetros que el modelo por defecto no admite.
    legacy_model: str = "claude-haiku-4-5-20251001"
    # La versión de API del SDK 2.x (2026-10-21) elimina temperature/top_p/top_k en todos
    # los modelos; las llamadas al modelo legacy de los experimentos usan esta otra.
    legacy_api_version: str = "2023-06-01"
    # Override opcional de la tabla de precios (JSON con la misma forma que pricing.PRICING).
    pricing_json: str | None = None
    # Alias explícito para que el error de validación nombre LLM_PROVIDER y no el campo.
    provider: Provider = Field(default="anthropic", validation_alias="LLM_PROVIDER")
    # Respaldos de la pasarela, en orden: "proveedor/modelo" separados por comas, o "none".
    fallback_models: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["gemini/gemini-3.5-flash-lite"],
        validation_alias="LLM_FALLBACK_MODELS",
    )

    # Variables de la aplicación: se leen sin el prefijo LLM_.
    app_env: AppEnv = Field(default="development", validation_alias="APP_ENV")
    log_level: LogLevel = Field(default="INFO", validation_alias="LOG_LEVEL")
    # auto: consola legible en development y JSON (una línea por evento) en test y production.
    log_format: LogFormat = Field(default="auto", validation_alias="LOG_FORMAT")
    # Tarifas en EUR/h por rol para el contexto del estimador (JSON en el entorno).
    estimation_hourly_rates: dict[str, HourlyRate] = Field(
        default_factory=lambda: dict(DEFAULT_HOURLY_RATES),
        min_length=1,
        validation_alias="ESTIMATION_HOURLY_RATES",
    )
    estimation_max_transcription_chars: int = Field(
        default=60_000, ge=50, validation_alias="ESTIMATION_MAX_TRANSCRIPTION_CHARS"
    )
    # Versión de plantillas por defecto del endpoint. El patrón solo admite nombres de versión;
    # que la carpeta exista lo comprueba el arranque de la aplicación.
    estimation_prompt_version: str = Field(
        default=DEFAULT_ESTIMATION_PROMPT_VERSION,
        pattern=r"^v[1-9][0-9]*$",
        validation_alias="ESTIMATION_PROMPT_VERSION",
    )
    # Cliente HTTP de la interfaz (streamlit_app.py): URL del servicio y plazo total de cada
    # estimación, que el cliente mide mientras lee el stream (el ping SSE renueva las lecturas).
    estimation_api_url: str = Field(
        default="http://127.0.0.1:8000",
        pattern=r"^https?://\S+$",
        validation_alias="ESTIMATION_API_URL",
    )
    estimation_api_timeout_s: float = Field(
        default=180.0, gt=0, validation_alias="ESTIMATION_API_TIMEOUT_S"
    )
    # Caché exact-match de respuestas del LLM (en memoria, o Redis si se define CACHE_URL).
    cache_enabled: bool = Field(default=True, validation_alias="CACHE_ENABLED")
    cache_ttl_s: int = Field(default=86_400, ge=1, validation_alias="CACHE_TTL_S")
    # Secreta: la URL de Redis puede llevar contraseña.
    cache_url: SecretStr | None = Field(default=None, validation_alias="CACHE_URL")
    cache_max_entries: int = Field(default=256, ge=1, validation_alias="CACHE_MAX_ENTRIES")
    # Sesiones de estimación: conversaciones sobre un mismo proyecto, en la memoria del proceso.
    # Ventana del historial: turnos completos (mensaje y estimación) que se reenvían al modelo.
    session_max_turns: int = Field(default=6, ge=1, validation_alias="SESSION_MAX_TURNS")
    # El presupuesto lo fija el precio, no la ventana de contexto: mantiene el prompt por debajo de
    # los 100.000 tokens a partir de los cuales claude-haiku-5-5 cobra el tramo alto a toda la
    # petición (ver pricing.py). Un test vigila la suma con el resto del prompt.
    session_max_history_chars: int = Field(
        default=100_000, ge=1, validation_alias="SESSION_MAX_HISTORY_CHARS"
    )
    # Caducidad por inactividad y máximo de sesiones: acotan la memoria del proceso.
    session_ttl_s: int = Field(default=3_600, ge=1, validation_alias="SESSION_TTL_S")
    session_max_sessions: int = Field(default=100, ge=1, validation_alias="SESSION_MAX_SESSIONS")
    # Versión de plantillas de los turnos. El patrón solo admite nombres de versión; que exista y
    # que incluya la memoria del proyecto lo comprueba el arranque de la aplicación.
    session_prompt_version: str = Field(
        default=DEFAULT_SESSION_PROMPT_VERSION,
        pattern=r"^v[1-9][0-9]*$",
        validation_alias="SESSION_PROMPT_VERSION",
    )
    # Consulta de extracción de la memoria del proyecto: una por turno, tras la estimación.
    session_memory_max_tokens: int = Field(
        default=2_048, ge=1, validation_alias="SESSION_MEMORY_MAX_TOKENS"
    )
    session_memory_effort: Effort = Field(default="low", validation_alias="SESSION_MEMORY_EFFORT")
    # Adjuntos de un turno de sesión (PDF y Word). Con 0 ficheros, el servicio no los admite.
    attachments_max_files: int = Field(
        default=3, ge=0, le=MAX_ATTACHMENT_FILES, validation_alias="ATTACHMENTS_MAX_FILES"
    )
    attachments_max_file_bytes: int = Field(
        default=5 * 1024 * 1024, ge=1, validation_alias="ATTACHMENTS_MAX_FILE_BYTES"
    )
    attachments_max_pages: int = Field(default=100, ge=1, validation_alias="ATTACHMENTS_MAX_PAGES")
    # Lo que puede ocupar, descomprimido, un .docx o un flujo de un PDF: acota la memoria de la
    # extracción (unos 80 MiB un .docx y unos 160 MiB el peor PDF medido con 10 MiB).
    attachments_max_uncompressed_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1, validation_alias="ATTACHMENTS_MAX_UNCOMPRESSED_BYTES"
    )
    # Plazo de la extracción de todos los adjuntos de un turno, sin la espera de su turno.
    attachments_timeout_s: float = Field(
        default=10.0, gt=0, validation_alias="ATTACHMENTS_TIMEOUT_S"
    )

    @field_validator("fallback_models", mode="before")
    @classmethod
    def _split_fallback_models(cls, value: object) -> object:
        if isinstance(value, str):
            if value.strip().lower() == NO_FALLBACK:
                return []
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("fallback_models")
    @classmethod
    def _check_fallback_models(cls, value: list[str]) -> list[str]:
        for item in value:
            provider, _, model = item.partition("/")
            if provider not in PROVIDERS or not model:
                raise ValueError(
                    f"{item!r} no es un respaldo válido: usa proveedor/modelo con proveedor "
                    f"{' o '.join(PROVIDERS)}, o {NO_FALLBACK!r} para desactivarlos."
                )
        return value

    @field_validator("attachments_max_file_bytes")
    @classmethod
    def _check_attachments_fit_in_the_body(cls, value: int, info: ValidationInfo) -> int:
        """Un turno con todos sus adjuntos debe caber en el cuerpo máximo.

        Es un validador de campo, no de modelo: el error de uno de modelo lleva como entrada
        todas las variables leídas, incluidas las claves de los proveedores.
        """
        # Ausente si ATTACHMENTS_MAX_FILES ya ha fallado: ese error basta.
        max_files = info.data.get("attachments_max_files")
        if max_files is not None and max_files * value > MAX_TURN_ATTACHMENT_BYTES:
            raise ValueError(
                f"ATTACHMENTS_MAX_FILES ({max_files}) por ATTACHMENTS_MAX_FILE_BYTES no puede "
                f"pasar de {MAX_TURN_ATTACHMENT_BYTES} bytes (31 MiB): un turno con todos sus "
                f"adjuntos debe caber en el cuerpo máximo de {MAX_TURN_BODY_BYTES} bytes. Baja "
                "una de las dos variables."
            )
        return value

    def api_key_for(self, provider: Provider) -> SecretStr | None:
        return self.anthropic_api_key if provider == "anthropic" else self.gemini_api_key


def api_key_variable(provider: Provider) -> str:
    """Nombre de la variable de entorno con la clave del proveedor."""
    return f"{provider.upper()}_API_KEY"


@lru_cache
def get_settings() -> Settings:
    return Settings()
