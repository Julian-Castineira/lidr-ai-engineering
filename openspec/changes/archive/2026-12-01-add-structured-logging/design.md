# Design

## Context

Ver `proposal.md` (Why). Estado de partida:

- `app/main.py:configure_logging(level)` añade un `StreamHandler` con formato de texto a la raíz, pone el logger `app` en `LOG_LEVEL` y mantiene en WARNING como mínimo los de los SDK, httpx y LiteLLM.
- Seis módulos usan `logging.getLogger(__name__)` con mensajes `evento clave=%s`: `llm_gateway`, `cache`, `estimation_service`, `llm_service`, `pricing` y `main`.
- Unos 10 ficheros de tests comprueban esos registros con `caplog` y subcadenas como `"model=claude-haiku-5-5"`.
- La pasarela consulta la caché en hilos con `anyio.to_thread.run_sync`, y FastAPI ejecuta las dependencias síncronas en hilos. Cualquier correlación por petición tiene que sobrevivir a ese salto.
- structlog 26.1 integra con `logging` mediante `structlog.stdlib.ProcessorFormatter`, y ofrece `structlog.contextvars` para el contexto por petición y `structlog.testing.capture_logs` para los tests.

## Goals / Non-Goals

**Goals:**
- Un único punto de configuración, idempotente, que usen FastAPI y Streamlit.
- Eventos con nombre y campos tipados, comprobables en los tests por sus campos y no por subcadenas.
- `request_id` presente en todos los eventos de una petición, también en los emitidos desde hilos.

**Non-Goals:**
- Integrar Logfire, Langfuse u OpenTelemetry.
- Calcular métricas agregadas.
- Cambiar qué se registra en las reglas de privacidad: solo cambia el formato y se añaden eventos.

## Decisions

### 1. structlog sobre `logging` estándar con `ProcessorFormatter`

- **Cadena común** (`shared`), que también se aplica a los registros de terceros:

  ```
  merge_contextvars → add_log_level → add_logger_name → TimeStamper(fmt="iso", utc=True)
  → redact_sensitive → StackInfoRenderer → format_exc_info
  ```

- **Configuración de structlog:**

  ```
  structlog.configure(
      processors=[*shared, ProcessorFormatter.wrap_for_formatter],
      logger_factory=structlog.stdlib.LoggerFactory(),
      wrapper_class=structlog.stdlib.BoundLogger,
      cache_logger_on_first_use=False,
  )
  ```

- **Salida:** un único `StreamHandler` en la raíz con `ProcessorFormatter(foreign_pre_chain=shared, processors=[remove_processors_meta, JSONRenderer() | ConsoleRenderer()])`.
- **Por qué:**
  - Los registros de terceros (uvicorn, LiteLLM, httpx), que usan `logging`, salen con el mismo formato y los mismos campos.
  - `LOG_LEVEL` sigue funcionando con los niveles de `logging`.
  - pytest sigue capturando la salida.
- **`cache_logger_on_first_use=False`:** `capture_logs` no intercepta loggers ya cacheados. El coste es despreciable frente a una llamada al LLM.
- **Alternativas descartadas:**
  - structlog autónomo (`PrintLogger`): dejaría a los terceros con otro formato y sin `request_id`.
  - Formateador JSON de `logging` (`python-json-logger`): no tiene el contexto por petición ni los processors de structlog, que es lo que enseña la lección.
- **Campo del nombre del evento:** se mantiene como `event`, el valor por defecto de structlog y el que espera `capture_logs`. La lección usa `EventRenamer("msg")`, pero no hay ningún agregador que exija `msg`; si se integrara uno, basta con añadir ese processor al final de la cadena.

### 2. `app/logging_config.py`: configuración idempotente y testeable

- **Interfaz:** `configure_logging(settings, *, stream=None)`.
  - Resuelve el formato: `LOG_FORMAT`, y en modo `auto`, consola si `APP_ENV=development` y JSON en otro caso.
  - Configura structlog y sustituye solo el handler que ella misma instaló, marcado con un atributo. Así no toca el handler de `caplog` ni el de Streamlit.
  - Pone el logger `app` en `LOG_LEVEL` y la raíz en INFO como mínimo, como hasta ahora.
  - Mantiene `SDK_LOGGERS` en WARNING como mínimo; la lista se mueve aquí desde `main.py`.
  - Redirige los loggers de uvicorn (`uvicorn`, `uvicorn.error`, `uvicorn.access`) al handler de la raíz, quitando los suyos y activando `propagate`.
- **`stream` inyectable:** permite comprobar la salida real (JSON o consola) en los tests sin capturar stdout.
- **Por qué un módulo aparte:** lo usan FastAPI (lifespan) y Streamlit; en `main.py` obligaría al chat a importar la aplicación FastAPI.

### 3. Eventos de la aplicación

- **Loggers:** cada módulo usa `logger = structlog.get_logger(__name__)` y emite `logger.<nivel>("evento", campo=valor, ...)`.
- **Nombres de evento:**
  - Se mantienen los existentes: `estimation_completed`, `estimation_failed`, `estimation_chat_completed`, `estimation_chat_failed`, `llm_cache_hit`, `llm_cache_store`, `llm_cache_unavailable` y `llm_fallback_skipped`.
  - Los mensajes de texto libre pasan a `llm_response_truncated`, `llm_refusal`, `llm_usage_missing`, `llm_native_call_failed` (cliente nativo) y `pricing_missing`.
- **Por qué mantener los nombres:** son los que ya conocen los tests y la documentación; solo cambia que los campos van estructurados en lugar de en el texto.

### 4. Ciclo de vida de las llamadas en la pasarela

- **Eventos por intento:**
  - `llm_call_started` (INFO): `provider`, `model` e `attempt`, antes de cada intento.
  - `llm_call_completed` (INFO): `provider`, `model` (exacto), `attempt`, `latency_ms`, `input_tokens`, `output_tokens`, `cost_usd`, `finish_reason`, `fallback_used` y `streaming`, al construir el resultado.
  - `llm_call_failed` (WARNING): `provider`, `model`, `attempt`, `error_type`, `status_code` y `action`. Sustituye a `llm_attempt_failed`, y también registra el fallo a mitad de stream, con acción `propagate`.
- **Aciertos de caché:** devuelven antes de llamar, así que no emiten `llm_call_*`. Solo aparece `llm_cache_hit`.
- **Alternativa descartada:** un único evento por consulta con la lista de intentos. Es más compacto, pero pierde la secuencia temporal y no se emite si el proceso muere a mitad.

### 5. `request_id` por petición HTTP

- **Middleware ASGI propio** (`RequestIdMiddleware` en `logging_config.py`), registrado en `main.py`:
  1. Lee `X-Request-ID` y lo acepta solo si cumple `^[A-Za-z0-9._-]{1,64}$`; si no, genera `uuid4().hex`.
  2. Hace `clear_contextvars()` y `bind_contextvars(request_id=...)`.
  3. Añade la cabecera `X-Request-ID` a la respuesta.
  4. Limpia el contexto al terminar.
- **Por qué ASGI puro y no `BaseHTTPMiddleware`:** no envuelve la respuesta en otra tarea ni bufferiza el cuerpo, y sigue funcionando si se añade un endpoint en streaming.
- **Hilos:** `anyio.to_thread.run_sync` y el threadpool de Starlette copian el contexto al hilo, así que los eventos de la caché (en hilo) llevan el `request_id`. Se comprueba con un test.
- **Validación:** evita que un cliente inyecte saltos de línea o textos largos en los registros.

### 6. `request_id` por turno en el chat

- `streamlit_app.py` llama a `configure_logging` una vez por proceso, con `st.cache_resource`.
- Cada mensaje enviado se procesa dentro de `structlog.contextvars.bound_contextvars(request_id=uuid4().hex)`, de modo que la pasarela, la caché y `log_chat_turn` comparten el identificador del turno.

### 7. Redacción de campos sensibles

- **Processor `redact_sensitive`:** sustituye por `"[REDACTED]"` los valores de las claves `api_key`, `messages`, `content`, `transcription`, `prompt`, `system` y `estimation`. Está en la cadena común, así que se aplica a todo.
- **Por qué:** es una segunda barrera. La primera es no pasar nunca esos datos a los eventos, y la cubren los tests de cada módulo.
- **Alternativa descartada:** buscar patrones (emails, teléfonos) en todos los valores. Es costoso, da falsos positivos y no sustituye a la regla de no registrar contenido.

### 8. Configuración

- `LOG_FORMAT: Literal["auto", "console", "json"]`, por defecto `auto`, sin prefijo y documentada en `.env.example`.
- `LOG_LEVEL` y `APP_ENV` no cambian.

### 9. Tests

- **Fixture:** un fixture autouse en `tests/conftest.py` restaura la configuración de structlog y elimina el handler propio tras cada test (`structlog.reset_defaults()`).
- **Tests de eventos:** pasan a `structlog.testing.capture_logs()` y comprueban `event`, `log_level` y los campos.
  - Los de privacidad comprueban que ningún valor del evento contiene el texto de prueba.
- **Formato:** `configure_logging(settings, stream=StringIO())` y se parsea la salida JSON línea a línea.
- **Middleware:** `TestClient` sobre la app completa, comprobando la cabecera de respuesta y el `request_id` en los eventos capturados.
- **Prueba de punta a punta sin contenido:** una estimación con LiteLLM simulado, formato JSON y nivel DEBUG; ninguna línea contiene la transcripción, la estimación ni la clave.

## Risks / Trade-offs

- [Reescribir unos 10 ficheros de tests] → Cambio mecánico. Los tests ganan precisión porque comprueban campos y no subcadenas.
- [El contexto podría no propagarse a algún hilo o tarea] → Tests explícitos para la caché en hilo y para el streaming del chat.
- [Uvicorn reconfigura sus loggers al arrancar] → `configure_logging` se llama en el lifespan, después del arranque de uvicorn, y redirige sus loggers a la raíz.
  - Consecuencia, verificada en la prueba manual: las dos líneas que uvicorn emite antes del lifespan («Started server process» y «Waiting for application startup») salen en su formato propio.
  - Se acepta: no contienen datos ni pertenecen a ninguna petición.
  - Alternativas descartadas:
    - configurar el registro al importar `app.main`: leería la configuración real (`.env`) también en los tests;
    - `--log-config` de uvicorn: obligaría a mantener la configuración del registro en dos sitios.
- [Más volumen de INFO por los eventos `llm_call_started`] → Se acota con `LOG_LEVEL=WARNING`.
- [Los experimentos de la Sesión 1 no llaman a `configure_logging`] → structlog usa su configuración por defecto, con salida legible por consola. No se garantiza el formato JSON fuera del servicio, y no hace falta.

## Migration Plan

1. `uv sync` instala structlog.
2. Sin configurar nada, en desarrollo la salida es legible por consola. Para JSON: `LOG_FORMAT=json` o `APP_ENV=production`.
3. Rollback: revertir los commits.
