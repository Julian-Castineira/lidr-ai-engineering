# Design

## Context

Ver `proposal.md` (Why). Estado de partida y hechos verificados en el spike del 2026-12-01 (LiteLLM 1.111.1, documentación oficial, código fuente y llamadas reales):

**Estado de partida del código**
- El endpoint (`estimation_service.estimate`) usa `aquery_claude` con un `AsyncAnthropic` creado en el lifespan. El chat usa `llm_service.stream_raw`.
- Ambos devuelven `QueryResult` / `QueryError`, y `to_finish_reason` normaliza los `stop_reason` de Anthropic.
- La configuración es `Settings` (pydantic-settings). Lee `.env` sin volcarlo a `os.environ`, así que las claves deben pasarse de forma explícita a cualquier cliente.

**Hechos de LiteLLM**
- Habla con Anthropic por httpx propio y fija `anthropic-version: 2023-06-01`, sin opción de cambiarla. Con esa versión, `claude-haiku-5-5` responde con normalidad, también con `reasoning_effort` (llamada real verificada).
- `reasoning_effort` se traduce a `thinking: adaptive` + `output_config.effort` en Claude y a `thinking_level` en Gemini 3.x, que admite hasta `high`.
- `finish_reason` normalizado:
  - `end_turn`/`stop_sequence` → `stop`;
  - `max_tokens` → `length`;
  - `refusal` (Claude) y `SAFETY`/`PROHIBITED_CONTENT`/`OTHER`… (Gemini) → `content_filter`, sin excepción.
- Excepciones `litellm.*` que heredan de `openai.*`: `AuthenticationError` (401), `PermissionDeniedError`, `NotFoundError`, `BadRequestError` (con las subclases `ContextWindowExceededError`, `ContentPolicyViolationError` y `UnsupportedParamsError`), `RateLimitError`, `Timeout`, `APIConnectionError`, `ServiceUnavailableError` e `InternalServerError`.
- Streaming con `stream_options={"include_usage": True}`: llega un chunk final con `usage` y `choices` vacío (verificado con Anthropic).
- `import litellm` descarga en segundo plano el mapa de precios desde GitHub, salvo con `LITELLM_LOCAL_MODEL_COST_MAP=True`.
- **El `Router` hace fallback también ante un 401** (verificado con una clave inválida: `attempted_fallbacks=1`).

## Goals / Non-Goals

**Goals:**
- Una sola capa (`llm_gateway.py`) importa LiteLLM. El resto de la aplicación sigue viendo `QueryResult` / `QueryError`.
- Política de fallback explícita, testeable fila a fila y sin reintentos duplicados.
- Tests unitarios sin red ni claves, también para el streaming.

**Non-Goals:**
- Sustituir `llm_service.py`: sigue siendo el cliente nativo para los experimentos de la Sesión 1 (API `2026-10-21`).
- Cooldowns o balanceo entre despliegues, propios del Router.

## Decisions

### 1. `litellm.completion` con una política de fallback propia, no el `Router`

- **Decisión:** la pasarela llama a `litellm.acompletion` (endpoint) y a `litellm.completion` con `stream=True` (chat) modelo a modelo, y decide qué hacer con cada error según la tabla de la lección. Es el `call_with_fallback` del notebook.
- **Por qué:** el `Router` rota ante cualquier error, incluido un 401, y no ofrece forma de excluirlo. Las únicas listas por tipo son `context_window_fallbacks` y `content_policy_fallbacks`. Eso enmascararía una clave mal configurada sirviendo desde Gemini sin que nadie lo note.
- **Alternativas descartadas:**
  - `Router` con alerta posterior (`x-litellm-attempted-fallbacks`): detecta el problema, pero ya ha enviado la petición al respaldo.
  - SDK `anthropic` y `google-genai` con adaptadores propios: el autor eligió LiteLLM como capa de abstracción, que es la herramienta del curso.

### 2. `LLMGateway`: objeto con dependencias inyectables

- **Interfaz:** `LLMGateway(routes, *, settings, configuration_error=None, completion=litellm.completion, acompletion=litellm.acompletion, sleep=time.sleep, asleep=anyio.sleep)`.
  - `configuration_error` lo fija `from_settings` cuando falta la clave del proveedor principal. Con él, `acomplete` y `stream` devuelven ese error `configuration` sin llamar a ningún proveedor.
  - `async acomplete(messages, *, system, max_tokens=None, effort=None) -> QueryResult | QueryError`.
  - `stream(messages, *, system, max_tokens=None, effort=None) -> GatewayStream`. Es un iterable de `str` de un solo uso, con `.result`, que sustituye al `TextStream` de `stream_raw` sin cambiar su contrato.
  - `LLMGateway.from_settings(settings)` construye la cadena de rutas y registra un aviso por cada respaldo sin clave.
- **Ciclo de vida:** se crea una vez, en el lifespan (`app.state.llm_gateway`) y en Streamlit (`st.cache_resource`). LiteLLM no tiene un cliente que cerrar.
- **Por qué inyectar:** los tests pasan funciones falsas que devuelven objetos reales de LiteLLM (`ModelResponse`, `ModelResponseStream`) o lanzan sus excepciones reales. Así se prueba la conversión y la política sin red y sin `mock_response` en el código de producción. `sleep` inyectable evita esperas reales en los tests de backoff.
- **Alternativa descartada:** `mock_response` / `mock_testing_fallbacks` de LiteLLM, que obligan a pasar parámetros de test por el código de producción.

### 3. Configuración de la cadena

- **Rutas:** `ModelRoute(provider, model, api_key)`.
  - El principal es `LLM_PROVIDER` (ahora `anthropic | gemini`) + `LLM_MODEL`.
  - Los respaldos salen de `LLM_FALLBACK_MODELS`, una lista separada por comas de `proveedor/modelo`, con un validador que rechaza un formato o un proveedor desconocido nombrando la variable.
  - Por defecto, `gemini/gemini-3.5-flash-lite`.
  - El valor `none` desactiva los respaldos. No sirve dejarla vacía, porque el proyecto usa `env_ignore_empty=True` y una variable vacía cuenta como ausente: daría la cadena por defecto. Se parsea con `NoDecode` y un validador propio en lugar de JSON.
- **Claves:**
  - `ANTHROPIC_API_KEY` y la nueva `GEMINI_API_KEY`, ambas `SecretStr | None` sin prefijo.
  - Se pasan como `api_key=` en cada llamada, porque pydantic-settings no las pone en `os.environ`.
  - El modelo se envía a LiteLLM como `f"{provider}/{model}"`.
- **Clave ausente:**
  - Principal sin clave: error `configuration` en la consulta y fallo de arranque en el servicio, como hoy.
  - Respaldo sin clave: se omite con un aviso.
- **Alternativas descartadas:**
  - `LLM_PRIMARY_MODEL` nuevo: duplicaría `LLM_MODEL` y rompería la configuración existente.
  - JSON para la lista: más incómodo en `.env` que una lista separada por comas.

### 4. Clasificación de errores y acción

`map_litellm_error(exc) -> QueryError` va de lo más específico a lo más general. `Timeout` se comprueba antes que `APIConnectionError`, porque hereda de ella vía `openai.APITimeoutError`.

| Excepción de LiteLLM | `error_type` | Acción |
|---|---|---|
| `AuthenticationError` | `authentication` | propagar |
| `PermissionDeniedError` | `permission` | propagar |
| `ContentPolicyViolationError` | `refusal` | propagar |
| `BadRequestError` y subclases (`ContextWindowExceededError`, `UnsupportedParamsError`) | `bad_request` | propagar |
| `RateLimitError` | `rate_limit` | reintentar y luego rotar |
| `Timeout` | `timeout` | reintentar y luego rotar |
| `APIConnectionError` | `connection` | reintentar y luego rotar |
| `NotFoundError` | `not_found` | rotar |
| `InternalServerError`, `ServiceUnavailableError`, otros `APIError` ≥ 500 | `server` | rotar |
| resto de `APIError` | `api` | rotar |

- **Reintentos:** hasta `LLM_MAX_RETRIES` (2) por modelo, con espera `min(0.5 × 2^n, 8)` s. Cada llamada a LiteLLM lleva `num_retries=0` y `max_retries=0` para no duplicar reintentos, y `timeout=LLM_TIMEOUT_S` por intento.
- **Cadena agotada:** con al menos dos modelos, `QueryError("all_providers_failed")`, que se añade a `ErrorType` y a `ERROR_MESSAGES` y el router traduce a 503. Con un único modelo se devuelve su error, que es el comportamiento actual de la Sesión 2.
- **Alternativa descartada:** reintentar también los 5xx antes de rotar. La lección indica rotar, y el respaldo es la vía más rápida cuando el proveedor está caído.

### 5. Conversión de la respuesta

- **Texto y motivo:** `content = choices[0].message.content or ""`. `finish_reason`:
  - `stop` → `stop_reason="stop"`;
  - `length` → `"length"`, con aviso de truncado;
  - `content_filter` → `QueryError("refusal")`, sin rotar;
  - cualquier otro valor se guarda tal cual.
  - `to_finish_reason` acepta también `stop` y `length`, además de los valores de Anthropic que sigue usando el cliente nativo.
- **Métricas:**
  - `model` = `response.model` sin prefijo de proveedor;
  - `provider` = el de la ruta;
  - tokens = `usage.prompt_tokens` y `usage.completion_tokens`;
  - coste = `pricing.calculate_cost(model, fallback_model=route.model)` con la tabla propia;
  - `latency_ms` medida por intento correcto;
  - `fallback_used` = la ruta no es la principal;
  - `attempts` = número total de llamadas.
  - `QueryResult` gana `fallback_used: bool = False` y `attempts: int = 1`, de modo que el cliente nativo no cambia.
- **Parámetros:**
  - `reasoning_effort` = `effort` o `settings.effort`, solo si no es `None`. En Gemini, `xhigh` y `max` se acotan a `high`.
  - `max_tokens` se envía siempre: LiteLLM pone 4096 por defecto si falta.
  - El system prompt va como primer mensaje `system`; LiteLLM lo traslada al campo `system` de Anthropic y a `system_instruction` de Gemini.
  - No se envían `temperature`, `top_p` ni `top_k`.

### 6. Streaming con fallback solo antes del primer fragmento

- **Apertura:** `completion(..., stream=True, stream_options={"include_usage": True})`. La pasarela lee chunks hasta el primero con texto.
- **Fallo antes del primer texto** (al abrir o en un chunk inicial vacío): se aplica la misma política de reintentos y rotación que en `acomplete`.
- **Tras el primer texto:**
  - cada delta se entrega con `yield`;
  - `finish_reason` y `usage` se toman del chunk en que llegan;
  - un error posterior termina la iteración con `QueryError` mapeado, sin rotar.
- **Final del stream:**
  - `content_filter` da `refusal`;
  - sin chunk de `usage`, los tokens quedan a 0, el coste a `None` y se registra un aviso.
- **Por qué:** rehacer un stream ya mostrado duplicaría o mezclaría texto. Además, `claude-haiku-5-5` no admite el prefill que necesita la continuación a mitad de stream de LiteLLM.

### 7. LiteLLM sin red al importar y con los registros acotados

- **Sin red:** `llm_gateway.py` hace `os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")` antes de `import litellm` y fija `litellm.suppress_debug_info = True`.
- **Sin volcar `.env`:** también fija `LITELLM_MODE=PRODUCTION` antes del import. En su modo por defecto (`DEV`), `import litellm` ejecuta `load_dotenv()` y copia todo el `.env` a `os.environ`, verificado durante la implementación. Eso expondría las claves a cualquier proceso hijo y haría que los tests vieran la clave real. La configuración sigue leyéndose solo con pydantic-settings.
- **Registros:** `main.configure_logging` añade los loggers `LiteLLM`, `LiteLLM Router` y `LiteLLM Proxy` a `SDK_LOGGERS`, para mantenerlos en WARNING como mínimo, porque en DEBUG registran los cuerpos de las peticiones.
- **Por qué:** importar no debe descargar nada de terceros ni alterar el entorno del proceso, los tests deben funcionar sin red ni claves reales y el coste lo calcula la tabla propia y verificada.

### 8. Migración de las capas

- **Endpoint y servicio:**
  - `estimation_service.estimate(transcription, *, gateway, settings)`.
  - El router obtiene la pasarela con la dependencia `get_llm_gateway(request)`, que sustituye a `get_llm_client`, y devuelve `fallback_used` en `EstimationResponse`.
  - El registro `estimation_completed` añade `provider`, `fallback_used` y `attempts`.
- **Lifespan:** valida la clave del proveedor principal (el error nombra la variable), construye la pasarela y ya no crea `AsyncAnthropic`.
- **Chat:** `streamlit_app.py` usa `get_gateway().stream(...)`, muestra el proveedor y el uso de respaldo en la barra lateral y comprueba la clave del proveedor principal.
- **Cliente nativo:** `llm_service._to_result` fija `provider="anthropic"`. `stream_raw`, `acall_raw` y `Conversation` siguen disponibles para los experimentos.

### 9. Precios de Gemini

- `PRICING["gemini-3.5-flash-lite"]`: 0,30 USD/MTok de entrada y 2,50 de salida, sin tramos por longitud de prompt.
- Verificado el 2026-12-01 en aistudio.google.com/docs/pricing, en el nivel de pago estándar. La salida incluye los tokens de razonamiento.
- Se actualiza `PRICING_VERIFIED_ON`.

### 10. Qué se registra por llamada

- Por cada intento fallido, un aviso `llm_attempt_failed` con `provider`, `model`, `error_type`, `status_code`, `attempt` y `action` (`retry`, `rotate` o `propagate`).
- Si un respaldo se omite al arrancar, un aviso con la variable que falta.
- Nunca se registran mensajes, respuestas ni claves.
- El cambio 4 lo migrará a structlog.

## Risks / Trade-offs

- [Versión de API `2023-06-01` impuesta por LiteLLM] → Verificado que Haiku 5.5 funciona. La app no envía muestreo. Si Anthropic retirase esa versión, sería un bloqueo que no podemos resolver por configuración; el test `live` lo detectaría.
- [La API interna de LiteLLM cambia con mucha frecuencia] → Versión exacta en `pyproject.toml` y hashes en `uv.lock`. Tests unitarios con objetos reales de LiteLLM, de modo que una actualización que rompa la conversión falla en CI.
- [Transcripciones enviadas a Google en el fallback] → Documentado; se desactiva con `LLM_FALLBACK_MODELS=none`.
- [El backoff alarga la latencia antes de rotar: hasta 0,5 + 1 s más los timeouts] → Acotado por `LLM_MAX_RETRIES` y `LLM_TIMEOUT_S`. Los 5xx rotan sin espera.
- [Peso de dependencias: unos 60 paquetes y ~47 MB] → Aceptado para usar la herramienta del curso; solo es una dependencia de runtime.
- [Gemini puede responder con otro estilo o calidad] → Mismo system prompt y formato. `provider` y `model` en la respuesta; revisión manual con la transcripción de prueba.

## Migration Plan

1. `uv sync` instala LiteLLM.
2. Añadir `GEMINI_API_KEY` a `.env`. Sin ella, el servicio arranca solo con Anthropic y lo avisa.
3. No hay cambios incompatibles en la API: `fallback_used` es un campo nuevo y `all_providers_failed` solo aparece con respaldos configurados.
4. Rollback por configuración con `LLM_FALLBACK_MODELS=none`; rollback completo revirtiendo los commits.

## Open Questions

- Resuelta en la implementación: Gemini informa el uso de tokens en streaming igual que Anthropic. Verificado con el test `live` `test_gemini_stream_reports_usage`.
