# Design: sustituir el chat por un formulario de estimación

## Context

- **Interfaz actual.** `streamlit_app.py` es el chat de la Sesión 3 y consume los servicios en su propio proceso:
  - construye la pasarela con `LLMGateway.from_settings`, que necesita las API keys;
  - llama a `build_chat_request`, que usa el prompt `v2` con `string.Template`;
  - recibe la respuesta en streaming;
  - registra cada turno con `log_chat_turn`.
- **Endpoint.** Desde `add-prompt-templates`, `POST /api/v1/estimate`:
  - recibe `transcription`, `project_type`, `detail_level` y `output_format`;
  - responde con `EstimationResponse`, que incluye `prompt_version`;
  - devuelve los errores 502, 503, 504 y el 422 de negativa como `{"detail": {"error_type", "message"}}`;
  - devuelve los errores de validación como el 422 estándar de FastAPI, `{"detail": [{"type", "loc", "msg", ...}]}`, en el que solo los mensajes propios (longitud máxima y `prompt_version`) están en español;
  - devuelve `X-Request-ID` y acepta uno válido (`[A-Za-z0-9._-]{1,64}`).
- **Código que sobra al quitar el chat.**
  - En `app/services/estimation_service.py`: `CHAT_PROMPT_VERSION`, `EstimationPrompt`, `ChatRequest`, `ChatInputError`, `_load_template`, `_examples_section`, `_user_message`, `build_system_prompt`, `build_estimation_prompt`, `_thousands`, `_validate_history`, `build_chat_request` y `log_chat_turn`.
  - En `app/context/examples.py`: `render_example`.
  - En la configuración: `chat_max_turns` y `chat_max_followup_chars`.
  - Los prompts `estimation_system.v1.md` y `v2.md`.
  - `experiments/` no usa nada de lo anterior; lo he comprobado con grep.
- **Cliente HTTP.** `httpx` 0.29.0 ya está instalado como dependencia transitiva y ofrece `MockTransport` para probar sin red.
- **Streaming en la pasarela.** `GatewayStream` es un iterador síncrono de fragmentos de texto. Gestiona la caché (si acierta, reproduce el texto palabra a palabra), los reintentos y el respaldo antes del primer fragmento, y deja `result` con un `QueryResult` o un `QueryError` al agotarse.
- **SSE en FastAPI.** FastAPI 0.165 tiene SSE nativo (`fastapi.sse.EventSourceResponse` y `ServerSentEvent`), con ping de keep-alive cada 15 s y las cabeceras `Cache-Control: no-cache` y `X-Accel-Buffering: no`. Un prototipo confirmó tres cosas:
  - una dependencia que lanza `RequestValidationError` devuelve un 422 normal antes de abrir el stream;
  - el `request_id` del middleware llega al generador síncrono, que se ejecuta en el threadpool;
  - `data` se codifica en JSON, así que los saltos de línea de un fragmento no rompen el formato SSE.

## Goals / Non-Goals

**Goals:**
- Una sola ruta de estimación, la del endpoint, con un único prompt vigente (`v3`).
- Una interfaz que sea un cliente fino de la API, sin lógica de negocio ni API keys, y probable sin red.
- Conservar el pintado progresivo del chat mediante un endpoint en streaming que respete la validación, la caché, el respaldo y los registros del endpoint actual.
- Trazabilidad de cada envío de la interfaz hasta los registros del servicio.
- Eliminar el código, la configuración, los prompts y los requisitos del chat sin dejar referencias colgando.

**Non-Goals:**
- Un selector de versión del prompt y la vista del system prompt en la interfaz (ver la propuesta).
- Cambiar el contrato de `POST /api/v1/estimate`, la pasarela, la caché o las plantillas `v3`.

## Decisions

### 1. Cliente HTTP en `app/ui/estimation_client.py`; `streamlit_app.py` solo presenta

**Decisión.** Se crea el paquete nuevo `app/ui/` con `estimation_client.py`, que contiene:
- `EstimationClient`: envuelve un `httpx.Client` con `base_url`, timeout y un `transport` inyectable;
- `stream_estimate(request: EstimationRequest, *, request_id: str) -> EstimationStream`. `EstimationStream` es un iterador de fragmentos de texto, compatible con `st.write_stream`, que al agotarse deja en `outcome` el resultado. Sigue el mismo patrón que `GatewayStream`;
- `EstimationSuccess(response: EstimationResponse, request_id: str)`, que conserva el `request_id` de la cabecera de respuesta;
- `EstimationFailure(kind, message)`, con `kind` en `unreachable`, `timeout`, `validation`, `service` o `unexpected`;
- las etiquetas en español de los tres enums (`PROJECT_TYPE_LABELS`, `DETAIL_LEVEL_LABELS` y `OUTPUT_FORMAT_LABELS`).

`streamlit_app.py` solo pinta el formulario, llama al cliente y muestra el resultado.

**Alternativas.**
- *Todo en `streamlit_app.py`*: el mapeo de errores y el parseo solo se podrían probar con `AppTest`, que es más lento y frágil.
- *Ponerlo en `app/services/`*: ese paquete contiene la lógica del servidor (pasarela, caché, estimación), y mezclar ahí un cliente del propio servidor confundiría las capas.

**Por qué un paquete nuevo.** Separa el código de apoyo de la interfaz del código del servidor. La regla de capas se mantiene: la interfaz no importa `app/services/`.

### 2. Reutilizar los contratos `EstimationRequest` y `EstimationResponse`

**Decisión.** El cliente serializa `EstimationRequest` con `model_dump(mode="json")`. Valida el evento `done` con `EstimationResponse.model_validate` y el evento `error` con `ErrorDetail`. Si la validación falla, devuelve `EstimationFailure(kind="unexpected")`.

**Alternativa.** Duplicar el contrato en un `TypedDict` de la interfaz. Lo descarto porque permitiría que interfaz y servicio divergieran sin que fallara ningún test.

### 3. Mapeo de errores

| Situación | `kind` | Mensaje mostrado |
|---|---|---|
| `httpx.ConnectError` (servicio caído o URL errónea) | `unreachable` | «El servicio de estimación no responde en `<URL>`. Levántalo con `uv run uvicorn app.main:app`.» |
| `httpx.TimeoutException` | `timeout` | «El servicio ha tardado más de N s en completar la estimación. Vuelve a intentarlo.» |
| 422 con `detail` lista (validación de FastAPI) | `validation` | Los `msg` de cada error, precedidos del campo (`loc` sin `body`/`query`) |
| Evento `error` (`error_type`, `message`), antes o a mitad del texto | `service` | `message` tal cual (los mensajes genéricos de `ERROR_MESSAGES`); el texto parcial se descarta |
| 422 con `detail` objeto (por compatibilidad con el contrato de errores) | `service` | `detail.message` |
| Otro estado, JSON inválido, evento desconocido o stream que termina sin `done` ni `error` | `unexpected` | «Respuesta inesperada del servicio (HTTP N).» |

Los errores del proveedor no llegan como códigos HTTP: el stream ya está abierto con 200, así que llegan como evento `error`. Antes de abrir el stream solo hay errores de validación (422 con `detail` lista).

**Alternativa.** Traducir los mensajes en inglés de Pydantic. Lo descarto por alcance: el servicio es la fuente de los mensajes y la interfaz los muestra tal cual. El caso más común, la transcripción vacía, lo filtra antes la propia interfaz con un aviso en español, sin llamar al servicio.

### 4. Configuración: `ESTIMATION_API_URL` y `ESTIMATION_API_TIMEOUT_S`

**Decisión.** Dos campos nuevos en `Settings`:
- `estimation_api_url: str`, con el patrón `^https?://\S+$` y por defecto `http://127.0.0.1:8000`;
- `estimation_api_timeout_s: float`, con `gt=0` y por defecto 180.

Se eliminan `chat_max_turns` y `chat_max_followup_chars`.

**Alternativa.** `AnyHttpUrl` de Pydantic. Lo descarto porque normaliza la URL añadiendo una barra final, y eso complica el `base_url` sin aportar nada en una URL local.

**Por qué 180 s y cómo se mide.** Es un plazo total del envío, que el cliente comprueba mientras lee el stream. No se usa el timeout de lectura de httpx porque el ping de keep-alive del servidor (cada 15 s) lo renovaría indefinidamente; el de httpx queda como timeout de conexión y de lectura entre bytes. El peor caso teórico del servicio es de unos 6 minutos. Por proveedor hay 1 + `LLM_MAX_RETRIES` (2) intentos de hasta `LLM_TIMEOUT_S` (60 s) cada uno, más el backoff, y dos proveedores en la cadena. Ningún usuario espera tanto: 180 s es un límite de espera de la interfaz, no del servicio. Si salta el timeout, la interfaz cierra la conexión y el servicio deja de consumir el stream (decisión 9): la estimación no se completa ni se guarda en la caché, y un reenvío vuelve a llamar al proveedor.

**Por qué en `Settings` y no en `st.secrets`.** Es la misma fuente de configuración que el resto del proyecto, con validación y `.env.example`.

### 5. Formulario con `st.form`, selectores con etiquetas y `st.spinner`

**Decisión.** El formulario es un `st.form` con:
- un `st.text_area` para la transcripción;
- tres `st.selectbox`, cuyas `options` son los miembros del enum y cuyo `format_func` es la etiqueta en español;
- un botón de envío.

Los valores por defecto son `web_saas`, `medium` y `line_items`, el caso más habitual y el de las pruebas del cambio anterior. La estimación se pinta con `st.write_stream(stream)` y, al terminar, se sustituye por la de `done`. Hasta el primer fragmento, la interfaz muestra un `st.spinner`.

El último resultado (éxito o fallo) se guarda en `st.session_state.last`:
- la estimación y las métricas siguen visibles al volver a pintar la página;
- un fallo sustituye al resultado anterior, de modo que nunca se muestran juntas la estimación antigua y la petición fallida.

**Alternativa.** Controles sueltos fuera de un `st.form`. Lo descarto porque cada cambio de selector repintaría la página, y el formulario agrupa la entrada en un único envío.

**Presentación.** La estimación se muestra con `st.write_stream` y `st.markdown` (sin `unsafe_allow_html`) y la barra lateral reutiliza la presentación de métricas del chat. Se añaden:
- `prompt_version`;
- el `request_id`;
- el aviso de truncado cuando `finish_reason` es `length`.

### 6. `request_id` por envío en `X-Request-ID`

**Decisión.** La interfaz genera el identificador con `app.logging_config.new_request_id()`, que da un uuid4 en hex válido para el middleware. Lo envía en `X-Request-ID` y muestra el que devuelve el servicio en la cabecera de la respuesta.

**Alternativa.** Dejar que lo genere el servicio y leerlo de la respuesta. Lo descarto porque si el servicio no responde no habría identificador, y con el propio se puede buscar en los registros aunque la petición haya fallado por timeout.

**Registros de la interfaz.** La interfaz deja de registrar eventos: no llama al LLM, y los eventos de la estimación (`prompt_rendered`, `llm_call_*`, `estimation_completed` y `estimation_failed`) los emite el servicio con ese `request_id`. Desaparecen `estimation_chat_completed` y `estimation_chat_failed`.

### 7. Eliminación del código del chat y de los prompts `v1`/`v2`

**Decisión.**
- En `estimation_service.py` quedan solo:
  - `FinishReason` y `to_finish_reason`;
  - `EstimationOutcome`;
  - `estimate` y la nueva `stream_estimate` (decisión 9);
  - `_metrics`.
- Se eliminan `render_example` y su uso en tests, porque `example_view` cubre la presentación de las plantillas.
- Se borran `estimation_system.v1.md` y `.v2.md`.
- `ChatMessage`, en `app/services/schemas.py`, se conserva: lo usan la pasarela y la caché para los mensajes.

**Alternativa.** Conservar `v2` como versión elegible. Lo descarto porque su formato (`string.Template` con sección de repreguntas) no encaja en el loader de plantillas, y mantener dos mecanismos es justo lo que el cambio quiere evitar.

### 8. Tests

- **`tests/unit/test_estimate_stream_endpoint.py`** (nuevo), con `FakeLiteLLM` en modo stream. Comprueba:
  - los eventos `delta` y `done` y su concatenación;
  - el 422 antes del stream, sin llamada;
  - el `error` antes y a mitad del texto;
  - la caché;
  - el registro con `capture_logs`, sin contenido;
  - el `request_id`;
  - OpenAPI.
- **`tests/unit/ui/test_estimation_client.py`** (nuevo), con `httpx.MockTransport` y sin red. Comprueba:
  - el cuerpo y la cabecera enviados;
  - el parseo de un stream SSE con `delta` y `done`, incluidos fragmentos con saltos de línea y comillas;
  - el `error` a mitad del stream;
  - un stream sin evento final;
  - el plazo total superado;
  - cada fila de la tabla de errores, incluidos los dos 422;
  - `ConnectError` y `TimeoutException` simulados;
  - JSON inválido;
  - que las etiquetas cubren todos los miembros de los enums.
- **`tests/unit/test_streamlit_app.py`** (reescrito) usa `AppTest` con el cliente sustituido por uno sobre `MockTransport`, igual que el chat sustituía `LLMGateway.from_settings`. Comprueba:
  - los controles;
  - un envío correcto con métricas;
  - la transcripción vacía sin llamada;
  - el servicio caído;
  - el error 503;
  - el truncado;
  - el HTML no interpretado;
  - el `request_id` distinto por envío.
- **Tests eliminados:** `test_chat_request.py`, `test_chat_logging.py` y `test_estimation_prompt.py`.
- **Tests ajustados:**
  - `test_config.py` (variables nuevas y eliminadas, y `.env.example`);
  - `test_examples.py` (sin `render_example`).
- **Prueba `live`:** en `tests/live/test_estimate_live.py` se añade una estimación real por el endpoint en streaming. La interfaz contra el servicio real se comprueba a mano.

### 9. Endpoint `POST /api/v1/estimate/stream` con SSE nativo de FastAPI

**Decisión.**
- **Path operation.** Es una función síncrona generadora con `response_class=EventSourceResponse` y el mismo cuerpo y el mismo `?prompt_version` que el endpoint actual.
- **Validación antes del stream.** La longitud máxima y la versión del prompt se resuelven en dependencias compartidas por los dos endpoints (`validated_request` y `resolved_prompt_version`), de modo que los 422 se emiten antes de abrir el stream.
- **Servicio.** `stream_estimate(request, *, version, gateway, settings, loader) -> EstimationStream`:
  - renderiza las plantillas;
  - abre `gateway.stream(...)` con el mismo system y el mismo mensaje de usuario que `estimate`, de modo que la caché la comparten los dos endpoints;
  - itera los fragmentos y, al agotarse, deja en `outcome` un `EstimationOutcome` o un `QueryError`;
  - registra `estimation_completed` o `estimation_failed` con los mismos campos que `estimate` más `streaming=True`.
- **Eventos.** El router traduce:
  - cada fragmento a `ServerSentEvent(event="delta", data=fragmento)`;
  - el final a `event="done"`, con la `EstimationResponse` completa;
  - un fallo a `event="error"`, con el `ErrorDetail` y el mensaje genérico de `ERROR_MESSAGES`.

**Alternativas.**
- *NDJSON con `StreamingResponse`*: es más simple de parsear, pero no es estándar para navegadores ni trae keep-alive ni las cabeceras contra buffering.
- *`sse-starlette`*: añade una dependencia para algo que FastAPI ya ofrece.
- *WebSocket*: es bidireccional y no hace falta; complica los tests y el cliente.
- *Mantener solo `POST /api/v1/estimate` con un spinner*: lo descarta el usuario, porque se pierde el pintado progresivo.

**Contrato y errores.** Una vez abierto el stream, el estado HTTP es 200 y no se puede cambiar. Por eso los fallos del proveedor, antes o durante el texto, viajan como evento `error`; el cliente descarta el texto parcial. Los reintentos y el respaldo siguen ocurriendo en la pasarela antes del primer fragmento, como en el chat. Una vez enviado texto no se cambia de proveedor.

**Desconexión del cliente.** Si el cliente corta la conexión, FastAPI deja de consumir el generador del endpoint, pero no lo cierra: lo itera en el threadpool con `iterate_in_threadpool` y lo abandona, así que el cierre quedaría en manos del recolector de basura. La prueba manual lo confirmó: tras un corte solo constaba `llm_call_started`. Por eso el cierre se hace explícito en dos puntos:
- **Endpoint.** Una dependencia con `yield` (`stream_closer`) entrega un `ExitStack` donde el endpoint registra `closing(iter(stream))`. Las dependencias de ámbito de petición y el productor SSE de FastAPI comparten la pila de salida de la petición, y la dependencia se resuelve antes, así que su salida se ejecuta después de que el productor termine, tanto si el stream acaba bien como si se corta.
- **Pasarela.** `GatewayStream` cierra en un `finally` el stream de LiteLLM (`CustomStreamWrapper.close()`, que cierra la respuesta HTTP del proveedor).

Al cerrarse, la llamada al proveedor se abandona, el resultado no se guarda en la caché y en lugar de `estimation_completed` o `estimation_failed` se registra `estimation_cancelled`, con la versión del prompt y el `request_id`. Si el corte llega antes del primer fragmento, el cierre espera a que termine el paso en curso del hilo (la apertura de la llamada, con sus reintentos), porque un hilo no se puede interrumpir. Lo cubren un test que corta la conexión por ASGI (`http.disconnect`) y la prueba manual.

## Risks / Trade-offs

- **[La interfaz depende del servicio levantado]** → Se mitiga con un aviso con el comando de arranque y con el README, que indica los dos comandos (uvicorn y streamlit).
- **[Fallo a mitad del stream con estado 200]** → Se mitiga con el evento `error` final; el cliente descarta el texto parcial y lo muestra como error. Lo cubren tests del endpoint y del cliente.
- **[Dos endpoints de estimación]** → Comparten las dependencias de validación, el render, la caché y el formato del registro; sus tests comprueban la equivalencia del contrato `done` con la respuesta de `POST /api/v1/estimate`.
- **[Mensajes de validación de Pydantic en inglés]** → Se mitigan así:
  - la interfaz filtra en español la transcripción vacía;
  - los límites propios del servicio ya se devuelven en español;
  - el resto solo aparece con datos manipulados.
- **[Timeout de la interfaz menor que el peor caso del servicio]** → Lo documenta el aviso. El servicio abandona la llamada al proveedor al cortarse la conexión, así que no hay trabajo huérfano.
- **[`app/ui/` es un paquete nuevo]** → Va justificado en la decisión 1 y documentado en `CLAUDE.md` y en el `context` de OpenSpec.
- **[Dependencia directa nueva (`httpx`)]** → Ya está instalada; declararla fija lo que usa el código. Requiere la aprobación del usuario antes de implementar.

## Migration Plan

1. Configuración, endpoint en streaming y cliente, con sus tests, mientras el chat sigue funcionando.
2. Reescritura de `streamlit_app.py` y de sus tests.
3. Eliminación del código, los prompts, la configuración y los tests del chat.
4. Documentación.
5. Verificación manual con uvicorn y Streamlit.

**Rollback:** revertir los commits del cambio. No hay datos ni migraciones.

## Open Questions

- Ninguna que bloquee. Queda pendiente la aprobación de `httpx` como dependencia directa.
