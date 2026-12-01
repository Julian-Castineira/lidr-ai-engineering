# Tasks

## 1. Dependencia y configuración

- [x] 1.1 Añadir `uv add "structlog>=26.1.0"` y comprobar que `uv.lock` se actualiza, que `uv run python -c "import structlog"` funciona y que `uv run pytest` sigue en verde (350 tests).
- [x] 1.2 Escribir los tests de `LOG_FORMAT` (por defecto `auto`, lectura sin prefijo, valor inválido rechazado nombrando la variable) y verificar rojo. Después, ampliar `app/config.py` y `.env.example` (D8) y verificar que pasan junto con `test_env_example_matches_settings`.

## 2. Configuración del registro

- [x] 2.1 Añadir a `tests/conftest.py` un fixture autouse que restaure structlog y retire el handler propio tras cada test (D9).
- [x] 2.2 Escribir tests de `configure_logging` con `stream=StringIO()` y verificar rojo:
  - JSON con `APP_ENV=production`: `event`, `level`, `timestamp` ISO UTC y campos;
  - consola con `development`;
  - `LOG_FORMAT=json` forzado;
  - un registro de `logging` estándar de un tercero sale en JSON con su logger;
  - `LOG_LEVEL=DEBUG` deja `app` en DEBUG y `SDK_LOGGERS` (incluidos los de LiteLLM) en WARNING o superior;
  - los loggers de uvicorn propagan a la raíz;
  - llamar dos veces no duplica la salida;
  - el processor de redacción sustituye `api_key`, `messages`, `content`, `transcription`, `prompt`, `system` y `estimation` por `[REDACTED]`.
- [x] 2.3 Implementar `app/logging_config.py` (`configure_logging`, `redact_sensitive`, `SDK_LOGGERS`) (D1, D2, D7) y verificar que pasan los tests de 2.2.

## 3. Correlación por petición

- [x] 3.1 Escribir tests de `RequestIdMiddleware` con la app completa y verificar rojo:
  - sin cabecera: la respuesta lleva `X-Request-ID` y los eventos de la petición, incluidos los de la caché en hilo, llevan ese `request_id`;
  - con `abc-123`: se propaga en la respuesta y en los eventos;
  - con 200 caracteres o con un salto de línea: se genera uno nuevo y el valor recibido no aparece en los registros;
  - dos peticiones seguidas no comparten `request_id`.
- [x] 3.2 Implementar el middleware (D5), integrarlo en `app/main.py` junto con `configure_logging` en el lifespan, sustituyendo el `configure_logging` actual y su `SDK_LOGGERS`, y verificar que pasan los tests de 3.1 y los de `test_app.py`.

## 4. Eventos estructurados

- [x] 4.1 Migrar `app/services/llm_gateway.py` a structlog con el ciclo de vida `llm_call_started` / `llm_call_completed` / `llm_call_failed` y los eventos `llm_response_truncated`, `llm_refusal`, `llm_usage_missing` y `llm_fallback_skipped` (D3, D4). Primero se adaptan los tests de la pasarela a `capture_logs` y se añaden:
  - llamada correcta con los campos del ciclo de vida;
  - secuencia completa de un fallback (fallo del principal con `rotate` y llamada correcta del respaldo con intento 2);
  - streaming con `streaming` verdadero;
  - fallo a mitad de stream con `propagate`;
  - un acierto de caché sin eventos `llm_call_*`.

  Verificar rojo y luego verde.
- [x] 4.2 Migrar `app/services/cache.py`, `estimation_service.py`, `llm_service.py` y `pricing.py` a eventos estructurados (D3), adaptando a `capture_logs` sus tests (caché, endpoint, registro del chat, consulta nativa, streaming nativo y precios). Verificar que se conservan los nombres de evento, los campos y la ausencia de contenido.
- [x] 4.3 Escribir la prueba de punta a punta sin contenido y verificarla: una estimación con LiteLLM simulado, `LOG_FORMAT=json` y `LOG_LEVEL=DEBUG`, en la que ninguna línea contiene la transcripción, la estimación ni la API key.

## 5. Chat

- [ ] 5.1 Escribir el test con `AppTest`: los eventos de una llamada del chat y `estimation_chat_completed` comparten un `request_id`, y otro turno lleva uno distinto. Verificar rojo y luego implementar `configure_logging` con `st.cache_resource` y `bound_contextvars` por turno en `streamlit_app.py` (D6). Verificar que pasan este test y los existentes del chat.

## 6. Documentación

- [ ] 6.1 Actualizar `README.md`:
  - sección «Registros y trazabilidad»: formato según `APP_ENV` y `LOG_FORMAT`, eventos y campos, `X-Request-ID` y ejemplo con `jq` filtrando por `request_id`;
  - stack (structlog);
  - cabecera `X-Request-ID` en la tabla del endpoint.
- [ ] 6.2 Actualizar `CLAUDE.md` (estructura con `logging_config.py`) y el `context` de `openspec/config.yaml` (structlog, eventos y `request_id`). Verificar que pasa `openspec validate add-structured-logging --strict`.

## 7. Verificación final

- [ ] 7.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, todos en verde y sin regresiones, y `uv run pytest -m live` sin fallos.
- [ ] 7.2 Probar a mano con la API real: `APP_ENV=production uv run uvicorn app.main:app` y dos `POST /api/v1/estimate` idénticos con `X-Request-ID`. Filtrar la salida con `jq` por cada `request_id` y comprobar:
  - la secuencia `llm_call_started` → `llm_call_completed` → `llm_cache_store` → `estimation_completed` en la primera;
  - `llm_cache_hit` → `estimation_completed` en la segunda;
  - que no aparece contenido.

  Anotar un ejemplo de salida para la memoria.
- [ ] 7.3 Definition of Done: tests en verde sin regresiones, documentación actualizada y specs coherentes con el código (`openspec-verify-change`).

## Workflow follow-up

- Archivar el cambio con `openspec-archive-change` tras la verificación y después cerrar la Sesión 03: memoria, índice del README, versión 0.3.0, PR y tag.
