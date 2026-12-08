# Proposal: sustituir el chat por un formulario de estimación

## Why

Tras `add-prompt-templates`, el endpoint estima con parámetros tipados (`project_type`, `detail_level`, `output_format`) y plantillas `v3`. La interfaz de Streamlit, sin embargo, sigue siendo el chat de la Sesión 3: no permite elegir esos parámetros, usa el prompt `v2` y su propio camino de código (servicios llamados en proceso, `string.Template`, límites `CHAT_*`). Hay así dos prompts, dos rutas de validación y dos formas de registrar una estimación para un mismo producto.

El ejercicio de la Sesión 4 pide una interfaz con los parámetros como controles del formulario. Además, el comercial que estima una reunión necesita elegir el tipo de proyecto, el detalle y el formato, no conversar. El objetivo es una sola ruta de estimación, la del endpoint, con un único prompt vigente, y una interfaz que sea un cliente fino de la API. Debe estar listo para la entrega del domingo 13-12-2026.

## What Changes

- **BREAKING (interfaz):** `streamlit_app.py` deja de ser un chat y pasa a ser un formulario con:
  - un área de texto para la transcripción;
  - tres selectores (`project_type`, `detail_level`, `output_format`) con etiquetas en español;
  - un botón «Estimar».

  El formulario llama por HTTP al nuevo endpoint en streaming del servicio FastAPI, que hay que tener levantado, y pinta la estimación en Markdown a medida que se genera, como hacía el chat. La barra lateral muestra las métricas de la respuesta: proveedor, modelo, respaldo, caché, versión del prompt, tokens, latencia, coste, motivo de finalización y `request_id`.
- Nuevo endpoint `POST /api/v1/estimate/stream`, que admite el mismo cuerpo, la misma validación y el mismo `?prompt_version` que `POST /api/v1/estimate`. Responde con Server-Sent Events:
  - `delta`, con cada fragmento de texto;
  - `done`, con la respuesta completa y sus métricas, el mismo contrato que `EstimationResponse`;
  - `error`, con `error_type` y `message` si la estimación falla una vez abierto el stream.

  Los errores de validación siguen siendo un 422 antes de abrir el stream. `POST /api/v1/estimate` no cambia.
- La interfaz deja de importar la pasarela y los servicios. Solo usa la configuración (URL del servicio y timeout) y un cliente HTTP. Sin API keys: las necesita el servicio, no la interfaz.
- Cada envío genera un `request_id`, lo manda en `X-Request-ID` y lo muestra, de modo que la petición se sigue en los registros del servicio.
- Errores:
  - con el servicio caído o un timeout, la interfaz muestra un aviso que indica cómo levantarlo;
  - un 422 muestra el mensaje de validación del servicio;
  - un 502, 503 o 504 muestra el mensaje genérico que devuelve el servicio.
- **BREAKING (configuración):** se eliminan `CHAT_MAX_TURNS` y `CHAT_MAX_FOLLOWUP_CHARS`. Se añaden `ESTIMATION_API_URL` (por defecto `http://127.0.0.1:8000`) y `ESTIMATION_API_TIMEOUT_S` (por defecto 180 s, un límite de espera para el usuario; el diseño explica su relación con los reintentos del servicio).
- Se elimina el código del chat y del prompt antiguo:
  - en `estimation_service.py`: `build_chat_request`, `build_estimation_prompt`, `build_system_prompt`, `log_chat_turn`, `ChatInputError`, `ChatRequest`, `EstimationPrompt` y `CHAT_PROMPT_VERSION`;
  - `app/prompts/estimation_system.v1.md` y `v2.md`, y con ellos `string.Template`;
  - `render_example`, que solo usaba el prompt `v2`.
- La consulta en streaming de la pasarela (capacidad `llm-gateway`) pasa a usarla el nuevo endpoint, con caché y respaldo incluidos.
- Dependencia: `httpx` pasa a ser dependencia directa. Ya está instalada como transitiva (0.29.0), y su `MockTransport` permite probar la interfaz sin red. **Requiere tu aprobación.**

### Fuera de alcance

- Selector de versión del prompt en la interfaz: la versión se elige con `?prompt_version` en la API.
- Mostrar el system prompt o los ejemplos en la interfaz: vive en el servicio, y la respuesta ya informa de `prompt_version`.
- Repreguntas sobre una estimación, salida JSON, guardrails, caché semántica y `reference_projects`.
- Las memorias de sesiones anteriores (`docs/sesiones/sesion-0[1-3].md`), que describen lo entregado entonces y no se reescriben.

## Capabilities

### New Capabilities

- `estimation-form`: interfaz web de formulario del estimador. Cubre los parámetros como controles, la llamada al servicio HTTP, la presentación de la estimación y de las métricas, los errores y la privacidad.

### Modified Capabilities

- `estimation-api`: se añade el endpoint de estimación en streaming (SSE).
- `estimation-chat`: se retiran todos sus requisitos y la capacidad desaparece, sustituida por `estimation-form`.
- `estimation-context`:
  - se retiran los requisitos del chat («Conversación del chat de estimación», «Límites de la conversación del chat» e «Instrucciones para repreguntas») y «Selección de ejemplos parametrizable», que solo admitía el constructor `v2`;
  - «Prompt versionado» deja de mencionar `v1` y `v2`;
  - «Construcción determinista del contexto» deja de mencionar la selección de ejemplos.
- `structured-logging`: «Identificador de turno en el chat» se sustituye por un identificador por envío del formulario, que viaja en `X-Request-ID` hasta los eventos del servicio.

## Impact

| Capa | Ficheros |
|---|---|
| Interfaz | `streamlit_app.py`, reescrito como formulario y cliente HTTP |
| Servicio | `app/routers/estimations.py` (endpoint de streaming); `app/services/estimation_service.py`, que queda con `estimate`, la nueva estimación en streaming y las métricas; `app/context/examples.py`, sin `render_example` |
| Prompts | `app/prompts/estimation_system.v1.md` y `.v2.md` (eliminados) |
| Configuración | `app/config.py` y `.env.example` (`CHAT_*` fuera, `ESTIMATION_API_*` dentro) |
| Dependencias | `pyproject.toml` y `uv.lock` (`httpx` directa) |
| Tests | Se reescribe `tests/unit/test_streamlit_app.py` con `AppTest` y `httpx.MockTransport`. Se eliminan `test_chat_request.py`, `test_chat_logging.py` y `test_estimation_prompt.py`. Se ajustan `test_config.py` y `test_examples.py` |
| Docs | README (sección de la interfaz, tabla de eventos y variables), `CLAUDE.md` y `context` de `openspec/config.yaml` |

- **API pública:** el contrato de `POST /api/v1/estimate` no cambia. Se añade `POST /api/v1/estimate/stream`, sin dependencias nuevas: el soporte de SSE es nativo de FastAPI 0.165.
- **Modelo y coste:** el mismo, `claude-haiku-5-5` vía la pasarela con respaldo `gemini-3.5-flash-lite`. Cada estimación desde la interfaz cuesta lo mismo que una del endpoint: unos 0,001-0,0015 USD y 7-10 s.
- **Calidad:** no cambia, porque el prompt es el `v3` ya evaluado. La calidad de la interfaz se comprueba con los tests de `AppTest` y con una prueba manual con el servicio real.
- **Riesgos:**
  - la interfaz ya no funciona sin el servicio levantado; se mitiga con un aviso claro y la instrucción en el README;
  - un fallo a mitad del stream llega cuando el estado HTTP ya es 200; se mitiga con el evento `error`, y la interfaz descarta el texto parcial.
- **Rollback:** revertir el merge del cambio. No hay datos ni migraciones.
