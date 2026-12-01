# Design

## Context

Ver `proposal.md` (Why). Estado de partida que condiciona el diseño:

- `app/services/llm_service.py` es el único módulo que importa el SDK de Anthropic.
  - Comparte entre las variantes síncrona y asíncrona la construcción de la petición (`_build_request`), la conversión de la respuesta (`_to_result`, que comprueba `refusal`, avisa de truncado y calcula el coste) y el mapeo de excepciones (`map_error`).
  - No ofrece streaming.
- `app/services/estimation_service.py` construye el system prompt desde `estimation_system.{PROMPT_VERSION}.md` y el mensaje de usuario con la transcripción delimitada en `<transcripcion>`; normaliza `finish_reason`. Solo tiene una consulta asíncrona de un turno.
- Los mensajes de error genéricos por categoría (`ERROR_MESSAGES`) viven en `app/routers/estimations.py`, en la capa HTTP.
- Streamlit vuelve a ejecutar el script entero en cada interacción y es síncrono. `st.write_stream` acepta cualquier iterable de `str` y devuelve el texto concatenado. Añade la carpeta del script a `sys.path`, así que `streamlit_app.py` en la raíz puede importar `app.*`.
- SDK `anthropic` 2.14: `client.messages.stream(**kwargs)` acepta los mismos argumentos que `messages.create`, incluidos `output_config`, `extra_body` y `extra_headers`. Es un context manager con `text_stream` y `get_final_message()`. La petición HTTP, con los reintentos del SDK, se hace al entrar en el context manager.

## Goals / Non-Goals

**Goals:**
- Streaming con exactamente el mismo contrato de resultado, métricas y errores que `call_raw`, reutilizando sus piezas internas.
- La interfaz no contiene lógica de negocio: valida, llama a servicios y pinta.
- Lógica de conversación y validación testeable sin Streamlit ni red.

**Non-Goals:**
- Streaming asíncrono (lo necesitará el endpoint SSE, fuera de este cambio).
- Abstraer el proveedor: el cambio 2 sustituirá la llamada directa al SDK por el router, manteniendo el contrato de `TextStream`.

## Decisions

### 1. La interfaz importa los servicios; no llama al endpoint HTTP

- **Decisión:** `streamlit_app.py` importa `estimation_service` y `llm_service`.
- **Por qué:** no exige tener FastAPI levantado. Además, el endpoint actual devuelve JSON de una vez, así que el nivel 2 obligaría a crear antes un endpoint SSE.
- **Alternativa descartada:** cliente HTTP contra `POST /api/v1/estimate`. Añade un proceso, un despliegue y la serialización del stream, que el enunciado deja para la sesión en vivo.

### 2. `stream_raw` devuelve un objeto `TextStream` iterable con `.result`

- **Interfaz:** `stream_raw(messages, *, model, system, max_tokens, effort, client, settings) -> TextStream`.
- **Comportamiento:**
  - `TextStream` es un iterable de `str` de un solo uso.
  - Dentro de `__iter__` abre `client.messages.stream(**_build_request(...))`, hace `yield` de cada texto de `text_stream` y, al terminar, construye `.result` con `_to_result(get_final_message(), ...)`.
  - Cualquier `anthropic.AnthropicError`, al abrir o a mitad del stream, termina la iteración sin propagarse y deja `.result = _failed_call(exc, model)`.
  - Sin API key, `.result` es el error `configuration` desde el principio y la iteración no produce nada.
  - `.result` vale `None` mientras el stream no se ha agotado.
- **Por qué:** se pasa tal cual a `st.write_stream` y, al terminar, la interfaz lee las métricas sin perder el uso de tokens, que se pierde si se pasa el stream del SDK directamente. Además, mantiene `anthropic` dentro de `llm_service.py`.
- **Alternativas descartadas:**
  - Generador con un diccionario mutable de métricas (el patrón del notebook): es menos tipado y duplica la conversión de `_to_result`.
  - Generador que devuelve el resultado con `return` (`StopIteration.value`): `st.write_stream` lo descarta.
  - Callback `on_complete`: introduce un patrón nuevo innecesario.
- **Latencia:** `latency_ms` se mide desde la apertura hasta el final del stream (tiempo total, comparable con la consulta normal).
- **Variante síncrona:** porque Streamlit es síncrono. Usa `build_client(settings)`, con el mismo timeout y los mismos reintentos.

### 3. Conversación construida en `estimation_service`

- **Interfaz:** `build_chat_request(history, *, settings) -> ChatRequest(system, messages, prompt_version)`.
  - `history` es la conversación tal como la ve el usuario (`ChatMessage`: `role` y `content`, con la transcripción sin delimitar), terminada en su nuevo mensaje. Es la misma lista que guarda `st.session_state`, así que la interfaz no tiene que separar transcripción y turnos.
  - Valida que la conversación empiece por el usuario, alterne roles y termine en un mensaje del usuario.
  - Reutiliza `build_estimation_prompt` para el system prompt y el primer mensaje, así que el system prompt es idéntico al del endpoint por construcción.
  - El cálculo del system prompt se extrae a `build_system_prompt(*, num_examples, use_examples, settings)`, que `build_estimation_prompt` usa sin cambiar su comportamiento. Así la barra lateral muestra el system prompt vigente sin construir un prompt con una transcripción ficticia.
  - Las repreguntas pasan por la misma neutralización de `</transcripcion>`.
- **Validación:**
  - Lanza `ChatInputError` (subclase de `ValueError`) con un mensaje apto para el usuario.
  - Comprueba la longitud de la transcripción (`MIN_TRANSCRIPTION_CHARS` de `app/schemas/estimation.py` y `estimation_max_transcription_chars`), las repreguntas vacías o mayores que `chat_max_followup_chars` y el número de turnos de usuario mayor que `chat_max_turns`.
  - Las entradas se recortan con `strip()`, igual que `EstimationRequest`.
- **Por qué:** es lógica de negocio testeable sin Streamlit y es el sitio donde ya vive la construcción del contexto.
- **Alternativa descartada:** `Conversation` de `llm_service`. Es solo síncrona, sin streaming, guarda su propio estado (duplicaría `st.session_state`) y no sabe delimitar la transcripción.
- **Prompt v2:**
  - `estimation_system.v2.md` es una copia de v1 con una sección «Repreguntas» tras «Formato de salida». `PROMPT_VERSION = "v2"` para el endpoint y el chat.
  - Por qué: mantener un único system prompt, como pide el enunciado.
  - Alternativa descartada: v2 solo para el chat, que rompería esa igualdad.
  - v1 queda intacto, para reproducir la entrega de la Sesión 2.

### 4. Mensajes de error genéricos en la capa de servicios

- **Decisión:** `ERROR_MESSAGES` se mueve a `app/services/schemas.py` (junto a `ErrorType`) y el router lo importa desde allí. El comportamiento HTTP no cambia.
- **Por qué:** la interfaz no debe importar la capa FastAPI y no se deben duplicar los textos.
- **Alternativa descartada:** copiar el diccionario en `streamlit_app.py`, lo que haría que divergieran.

### 5. Estado de la interfaz y orden de pintado

- **`st.session_state`:**
  - `messages`: lista de `{"role", "content"}` para pintar.
  - `last_result`: `QueryResult` de la última llamada correcta (de él se derivan las métricas y el `finish_reason`), o `None`.
- **Campo del chat:** `st.chat_input` con una clave fija (`key="chat_input"`). Sin ella, el cambio de texto de ayuda entre la transcripción y las repreguntas hace que Streamlit lo trate como otro campo.
- **Tipos:** `llm_service` exporta los alias `LLMClient` y `LLMMessage` para que la interfaz y `estimation_service` no importen el SDK.
- **Flujo por envío:**
  1. Validar con `build_chat_request`; si falla, `st.warning` y no se guarda nada.
  2. Pintar el mensaje del usuario.
  3. `st.write_stream(text_stream)` dentro de `st.chat_message("assistant")`.
  4. Si `.result` es `QueryResult`, guardar ambos mensajes y las métricas.
  5. Si es `QueryError`, mostrar `st.error(ERROR_MESSAGES[...])` y no guardar el turno (el texto parcial no persiste en el siguiente rerun).
- **Barra lateral:** se pinta al final del script, para que muestre las métricas de la llamada recién terminada. Incluye el system prompt en un `st.code`/`st.text` de solo lectura, los ejemplos con `render_example` en expanders, las métricas con `st.metric` y el botón «Nueva estimación», que vacía el estado y llama a `st.rerun()`.
- **Cliente:** el cliente síncrono se crea con `st.cache_resource` (uno por proceso).
- **Configuración:** se lee con `get_settings()`. Sin `ANTHROPIC_API_KEY` se muestra `st.warning` nombrando la variable y no se llama al modelo.
- **Markdown:** `st.markdown` y `st.write_stream` sin `unsafe_allow_html`.
- **Alternativa descartada:** pintar la barra lateral arriba, porque mostraría las métricas de la llamada anterior hasta el siguiente rerun.

### 6. Qué se registra por llamada

- `llm_service` ya avisa de truncado, `refusal` y fallos con la categoría del error.
- Tras cada turno, la interfaz llama a `estimation_service.log_chat_turn(result, prompt_version, turn)`, que registra `estimation_chat_completed` con modelo, tokens, latencia, coste, `finish_reason`, `prompt_version` y número de turno, o `estimation_chat_failed` con la categoría del error.
- Nunca se registran textos.
- Es el mismo formato clave=valor que `estimation_completed`; el cambio 4 lo migra a structlog.
- **Errores y reintentos:** los reintentos del SDK (2, solo en transitorios) aplican al abrir el stream. Un fallo a mitad del stream no se reintenta, porque el texto ya se ha mostrado; el usuario puede reenviar.

### 7. Tests

- **`FakeClient` de `tests/conftest.py`:** se amplía con `messages.stream(**kwargs)`, que devuelve un context manager falso con `text_stream` (fragmentos configurables, o una excepción tras N fragmentos) y `get_final_message()` (un `Message` real creado con `make_message`).
- **La app:** se prueba con `streamlit.testing.v1.AppTest.from_file("streamlit_app.py")`, sin red. Se sustituyen `config.get_settings` y `llm_service.build_client` (este por el `FakeClient` con las respuestas del test) y se mantiene el `stream_raw` real, de modo que los tests de la interfaz cubren también la integración con el streaming. `st.cache_resource` se vacía entre tests.
- **Typecheck:** mypy pasa a incluir `streamlit_app.py`.

## Risks / Trade-offs

- [El texto parcial queda visible en pantalla tras un fallo a mitad del stream, hasta el siguiente rerun] → Se muestra `st.error` justo debajo y el turno no se guarda.
- [Un `TextStream` es de un solo uso; iterarlo dos veces no produce nada] → Documentado en el docstring y cubierto por un test.
- [El coste crece con cada repregunta, porque se reenvía el historial] → Límites `CHAT_MAX_TURNS` y `CHAT_MAX_FOLLOWUP_CHARS`, y coste visible en la barra lateral.
- [Cambiar el endpoint a v2 podría alterar sus estimaciones] → v2 solo añade la sección de repreguntas. Se comprueba con el test `live` del endpoint (estructura del Markdown) y v1 sigue disponible.
- [La API de testing de Streamlit puede variar entre versiones] → Versión fijada en `uv.lock`; los tests de la app se limitan a comportamiento observable (mensajes, avisos y barra lateral).

## Migration Plan

No hay migración de datos. Despliegue local: `uv sync` y `uv run streamlit run streamlit_app.py`. Rollback: revertir los commits; `PROMPT_VERSION = "v1"` devuelve el endpoint a su prompt original.
