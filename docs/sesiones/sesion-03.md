# Sesión 03 · Patrones de diseño para wrappers de modelos

## Enunciado resumido

La sesión trata los wrappers que se ponen alrededor de un modelo para llevarlo a producción. Cada uno se trabaja en una lección:

| Wrapper | Lección |
|---|---|
| Interfaz conversacional | Streamlit, Gradio y Chainlit |
| Abstracción de proveedores con estrategias de fallback | LiteLLM |
| Cacheo de respuestas | exact-match, semántico y prompt caching |
| Streaming de respuestas largas | StreamingResponse, SSE y WebSockets |
| Observabilidad | logging estructurado con structlog, trazabilidad por petición |

**Ejercicio entregable** (wrapper de interfaz conversacional): un `streamlit_app.py` en la raíz del proyecto, sobre el estimador CAG de la Sesión 2, para pegar la transcripción de una reunión y ver la estimación sin curl ni Swagger.
- **Nivel 1 (obligatorio):** chat con `st.chat_message` y `st.chat_input`, con el historial en `st.session_state`.
- **Nivel 2 (obligatorio):** la respuesta se muestra token a token.
- **Nivel 3 (opcional):** barra lateral con el system prompt, el contexto CAG y las métricas de la última llamada.
- **Requisitos:** misma lógica LLM y mismo system prompt que el endpoint, y la API key fuera del código.

El wrapper de proveedores, la caché y el logging quedaban para la sesión en vivo. En esta entrega se han implementado también, como tres cambios más sobre la misma aplicación.

**Plazo:** el ejercicio vencía el lunes 30-11-2026 y se entrega el 01-12-2026, un día tarde.

## Qué se ha hecho

Son cuatro cambios de OpenSpec, cada uno con su propuesta, specs, diseño y tareas, verificados con `openspec-verify-change` y archivados en `openspec/changes/archive/2026-12-01-*`.

| Cambio | Qué añade | Dónde |
|---|---|---|
| `add-streamlit-chat` (el ejercicio) | Chat con streaming, conversación multiturno acotada y panel de contexto y métricas | `streamlit_app.py`, `estimation_service.build_chat_request`, `llm_service.stream_raw`, prompt `estimation_system.v2.md` |
| `add-provider-gateway` | Pasarela multiproveedor (Anthropic y Google Gemini) con LiteLLM, con reintentos y fallback por tipo de error | `app/services/llm_gateway.py` |
| `add-response-cache` | Caché exact-match en memoria o en Redis, con fallo transparente si la caché no responde | `app/services/cache.py`, `docker-compose.yml` |
| `add-structured-logging` | Registro estructurado con structlog, ciclo de vida de cada llamada al LLM y `X-Request-ID` | `app/logging_config.py` |

### Interfaz de chat (el ejercicio)

- **Nivel 1:** chat con historial en `st.session_state` y botón «Nueva estimación».
  - El primer mensaje es la transcripción, validada con los mismos límites que el endpoint y enviada delimitada en `<transcripcion>`.
  - Los siguientes son repreguntas («¿y sin el blog?») que se envían con todo el historial.
  - `CHAT_MAX_TURNS` (6) y `CHAT_MAX_FOLLOWUP_CHARS` (2.000) acotan el coste.
- **Nivel 2:** `st.write_stream` sobre un iterable de la pasarela. Al agotarse, el iterable expone el mismo resultado tipado que la consulta normal (tokens, coste, latencia) o un error tipado, también si el corte se produce a mitad del stream.
- **Nivel 3:** la barra lateral, pintada al final del script para mostrar la llamada recién terminada, incluye:
  - el system prompt y los 5 ejemplos CAG;
  - proveedor, modelo y motivo de finalización;
  - si respondió el respaldo o la caché;
  - tokens, latencia y coste.
- **Mismo system prompt que el endpoint:** el prompt pasa a `v2`, que añade a `v1` una sección de repreguntas; `v1` se conserva sin cambios. Lo usan el endpoint y el chat.
- **API key** leída de `.env` con la configuración existente, sin `st.secrets`. Si falta, se muestra un aviso que nombra la variable.

### Pasarela de proveedores con fallback

- **Cadena de modelos:**
  - principal: `LLM_PROVIDER` + `LLM_MODEL` (`anthropic` / `claude-haiku-5-5`);
  - respaldos: `LLM_FALLBACK_MODELS` (`gemini/gemini-3.5-flash-lite` por defecto; `none` los desactiva);
  - si a un respaldo le falta su clave, se omite con un aviso.
- **Política de errores** de la lección, implementada en la pasarela:

  | Error | Acción |
  |---|---|
  | autenticación, permiso, petición inválida o negativa del modelo | se propaga |
  | 429, timeout o conexión | reintento con backoff y después rotación al siguiente modelo |
  | 5xx o modelo no encontrado | rotación inmediata |
  | fallan todos | `all_providers_failed` (HTTP 503) |

  En streaming, el fallback solo se aplica antes del primer fragmento.
- **Contrato:** la respuesta del endpoint añade `provider` real y `fallback_used`. El coste se calcula con la tabla propia, que ahora incluye el precio de Gemini (0,30 / 2,50 USD por millón de tokens de entrada / salida).

### Caché de respuestas

- **Clave:** SHA-256 de la cadena de modelos, el system prompt, los mensajes con los espacios normalizados, `max_tokens` y `effort`. Cambiar el prompt, las tarifas o los ejemplos invalida la caché sin hacer nada más.
- **Qué se guarda:** solo respuestas completas del proveedor principal. No se guardan respuestas truncadas, negativas, errores ni respuestas del respaldo.
- **Respuesta servida desde caché:** coste 0, `cache_hit: true` y la latencia de la consulta a la caché. En streaming se vuelve a emitir palabra a palabra.
- **Almacenamiento:** en memoria por defecto (TTL de 24 h y un máximo de entradas) o en Redis con `CACHE_URL`.
  - `docker-compose.yml` levanta Redis 8.12, accesible solo en `127.0.0.1` y sin persistencia en disco.
  - Si Redis cae, se registra un aviso y la consulta sigue contra el LLM.

### Registro estructurado y trazabilidad

- **Formato:** structlog sobre `logging` estándar. Consola legible en desarrollo y una línea JSON por evento en `test` y `production`; `LOG_FORMAT` permite forzar uno u otro. Los registros de uvicorn, LiteLLM y httpx salen con el mismo formato.
- **Ciclo de vida de cada llamada:**
  - `llm_call_started`;
  - `llm_call_completed`: latencia, tokens, coste, `finish_reason`, `fallback_used` y `streaming`;
  - `llm_call_failed`: categoría del error y acción (`retry`, `rotate` o `propagate`).

  A estos se suman los eventos de caché y de estimación.
- **Trazabilidad por petición:** `request_id` en cada evento. Se toma de `X-Request-ID` si es válido o se genera, y se devuelve en la respuesta. Cada turno del chat tiene el suyo.
- **Privacidad:** ningún evento incluye transcripciones, respuestas ni claves. Como segunda barrera, los campos con nombre sensible se sustituyen por `[REDACTED]`.

### Tests

| Momento | Tests sin red | Tests `live` (API real, opt-in) |
|---|---|---|
| Al empezar la sesión | 185 | — |
| Al terminar la sesión | 384 | 9 |

- **Sin red:** el LLM se simula con objetos reales de LiteLLM; la interfaz se prueba con `streamlit.testing.AppTest`, y los registros, con `structlog.testing.capture_logs`.
- **`live`:** streaming nativo, Anthropic y Gemini a través de la pasarela, un fallback real y la caché contra Redis.

## Decisiones

### Desviaciones respecto al enunciado y a la lección

- **Google Gemini en lugar de OpenAI como segundo proveedor**, a decisión del autor.
- **Fallback propio sobre `litellm.completion` y no con el `Router` de LiteLLM.** En el spike, el `Router` pasaba al respaldo también ante un 401: con una clave inválida, Gemini respondía sin que nada lo indicara. Eso contradice la tabla de la lección, donde la autenticación se propaga, y además encarece cada estimación y envía las transcripciones a otro proveedor. LiteLLM se usa como interfaz común, y la política de errores es el `call_with_fallback` del notebook.
- **El chat importa los servicios en lugar de llamar al endpoint.** No exige tener FastAPI levantado, y el endpoint JSON no permite streaming.
- **Conversación multiturno** con repreguntas, en lugar de un turno por mensaje.
- **Respuestas del respaldo fuera de la caché.** Con un TTL de 24 h, una respuesta dada durante una caída de Anthropic se seguiría sirviendo cuando Anthropic ya estuviera disponible.
- **El nombre del evento se queda en `event`** (valor por defecto de structlog), en lugar del `EventRenamer("msg")` de la lección: ningún consumidor exige `msg`.
- **Wrapper, caché y logging hechos antes de la sesión en vivo.** El enunciado los dejaba para el directo; la implementación en vivo del programa puede diferir en detalles.

### Hallazgos técnicos durante la implementación

- **LiteLLM copia el `.env` al entorno del proceso al importarse** (modo `DEV` por defecto). Expone las claves a cualquier proceso hijo y hacía que los tests vieran la clave real. La pasarela fija `LITELLM_MODE=PRODUCTION` y el mapa de precios local antes de importarlo, y un test lo comprueba.
- **LiteLLM envía a Anthropic la versión de API `2023-06-01`**, y no se puede cambiar. `claude-haiku-5-5` responde con normalidad, también con `effort`. La pasarela no envía parámetros de muestreo. Los experimentos de la Sesión 1 siguen con el SDK nativo y la API `2026-10-21`.
- **Una negativa de Claude llega como `finish_reason="content_filter"`**, no como excepción. La pasarela la convierte en `refusal` y no cambia de proveedor.
- **`LLM_FALLBACK_MODELS=` vacío no desactiva el fallback.** El proyecto trata una variable vacía como no definida, así que el valor explícito es `none`.
- **En Windows, `localhost` resuelve primero a IPv6**, donde el Redis de Docker no escucha: la primera conexión tardaba 540 ms frente a 4 ms con `127.0.0.1`. La documentación usa `127.0.0.1`.
- **Las dos primeras líneas de arranque de uvicorn no salen en JSON**, porque se emiten antes de que el lifespan configure el registro. Se acepta, ya que no contienen datos; queda documentado en el diseño y en el README.

### Privacidad y seguridad

- **Datos enviados a terceros:** con fallback, la transcripción se envía también a Google. Está documentado y se desactiva con `LLM_FALLBACK_MODELS=none`.
- **Datos guardados:** la caché conserva estimaciones durante 24 h. Redis es local y no escribe en disco, y la caché se desactiva con `CACHE_ENABLED=false`.
- **Validación de `X-Request-ID`:** solo se acepta un formato acotado, para evitar inyectar texto en los registros.
- **Cadena de suministro:** `litellm==1.111.1` va con versión exacta y hashes en `uv.lock`. Las versiones comprometidas en marzo de 2026 (1.82.7 y 1.82.8) quedan muy atrás.

## Cómo probarlo

```bash
uv sync
cp .env.example .env                 # ANTHROPIC_API_KEY y GEMINI_API_KEY

# Sin coste
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy app experiments streamlit_app.py

# Con la API real (menos de 0,01 USD)
uv run pytest -m live
```

**Chat (el ejercicio):** `uv run streamlit run streamlit_app.py`.
1. Pega una transcripción y comprueba que la estimación llega en streaming y que el panel lateral muestra las métricas.
2. Repregunta «¿y sin el blog?».
3. Pulsa «Nueva estimación» y repite la transcripción: debe salir desde la caché.

**API con registros JSON:** `APP_ENV=production uv run uvicorn app.main:app 2> app.log`.
- Dos `POST /api/v1/estimate` idénticos con `X-Request-ID`: el segundo devuelve `cache_hit: true`.
- `grep '"request_id": "<id>"' app.log` muestra la secuencia de eventos de cada petición.

**Fallback:** arranca con `LLM_MODEL=claude-modelo-inexistente` y envía una transcripción nueva. Debe responder Gemini con `fallback_used: true`.

**Redis:** `docker compose up -d redis` y `CACHE_URL=redis://127.0.0.1:6379/0`. El acierto de caché sobrevive a un reinicio de uvicorn, y con Redis parado el servicio sigue respondiendo.

## Verificación

- **Sin red:** 384 tests en verde, sin regresiones en los de las sesiones 1 y 2. `ruff check`, `ruff format --check` y `mypy --strict` sin errores.
- **Con la API real (01-12-2026):** los 9 tests `live` pasan; el de Redis requiere Docker. Pruebas manuales:

  | Prueba | Resultado |
  |---|---|
  | Chat, primera estimación (transcripción de la Sesión 2) | 3.617 + 1.913 tokens, 8,3 s, 0,0013 USD |
  | Chat, repregunta «¿y sin el blog?» | 4.428 + 1.260 tokens, 5,2 s, 0,0011 USD. Estimación revisada de 43 h y 2.570,00 EUR, totales coherentes con la tabla |
  | Endpoint con Anthropic | 7,3 s, 0,0011 USD, `fallback_used: false` |
  | Endpoint con el modelo principal inexistente | Responde Gemini en 1,4 s (2.354 + 331 tokens), 0,0015 USD. Estimación con el formato exigido y totales coherentes (80 h, 4.780,00 EUR) |
  | Caché en memoria | 6,6 s → 0,1 ms en el segundo envío, coste 0 |
  | Caché en Redis | 8,0 s → 2,2 ms; la clave queda con TTL de 86.399 s, sobrevive al reinicio del servicio y, con Redis parado, el servicio responde 200 y registra `llm_cache_unavailable` (`TimeoutError`) |
  | Registros con `APP_ENV=production` | `demo-1`: `llm_call_started` → `llm_call_completed` (9,1 s, 3.577 + 2.045 tokens, 0,00138 USD) → `estimation_completed`. `demo-2`: `llm_cache_hit` → `estimation_completed`. Ninguna línea contiene la transcripción ni la estimación |

  Coste total de la verificación real: menos de 0,03 USD.
- **Verificación de OpenSpec:** los cuatro cambios pasaron `openspec-verify-change` sin hallazgos críticos. Todos los avisos y sugerencias se corrigieron antes de archivar:
  - desviaciones entre el diseño y el código;
  - escenarios cubiertos a medias, como la caducidad de la caché de punta a punta o un `X-Request-ID` con salto de línea;
  - `assert` en código de ejecución.

### Checklist del ejercicio

- [x] `streamlit run streamlit_app.py` abre una interfaz de chat en el navegador.
- [x] Se puede pegar una transcripción de reunión y se recibe una estimación de software.
- [x] La conversación persiste en pantalla: se pueden hacer varias preguntas seguidas.
- [x] La respuesta se muestra en streaming, no de golpe.
- [x] La API key se lee desde `.env`, no está en el código.
- [x] Nivel 3 (opcional): barra lateral con el system prompt, el contexto CAG y las métricas de la última llamada.
