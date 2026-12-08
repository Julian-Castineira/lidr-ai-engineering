# Tasks

## 1. Dependencia y configuración

- [x] 1.1 Ejecutar `uv add "httpx>=0.29.0"` y comprobar:
  - `httpx` aparece como dependencia directa en `pyproject.toml`;
  - `uv.lock` no cambia otras versiones;
  - `uv run pytest` sigue en verde (línea base: 504 tests).
- [x] 1.2 Escribir en `tests/unit/test_config.py` los tests de `ESTIMATION_API_URL` y `ESTIMATION_API_TIMEOUT_S` y verificar que fallan:
  - valores por defecto `http://127.0.0.1:8000` y 180;
  - override por variable de entorno;
  - `ftp://ejemplo`, una URL sin esquema y un timeout 0 fallan nombrando la variable (una variable vacía equivale a no definida, como en el resto del proyecto);
  - `.env.example` documenta ambas.
- [x] 1.3 Añadir los dos campos a `Settings` en `app/config.py` (diseño, decisión 4) y documentarlos en `.env.example`, en una sección de la interfaz que sustituye a la del chat. Verificar que pasan los tests de 1.2.

## 2. Endpoint de estimación en streaming

- [x] 2.1 Escribir `tests/unit/test_estimate_stream_endpoint.py` con `FakeLiteLLM` en modo stream, sin red, y verificar que falla:
  - 200 con `text/event-stream`, los eventos `delta` en orden y un `done` cuya `estimation` es la concatenación y que valida como `EstimationResponse` con `prompt_version` `v3`;
  - un cuerpo sin `project_type`, una transcripción demasiado larga y `?prompt_version=v99` dan 422 con el mismo cuerpo que `POST /api/v1/estimate`, sin llamar al LLM;
  - todos los proveedores fallan antes del texto: un único evento `error` con `all_providers_failed`, sin `delta` ni `done`;
  - un fallo a mitad del stream: los `delta` emitidos y un `error` final `connection`, sin el mensaje literal del proveedor;
  - un segundo envío idéntico sale de la caché (`done` con `cache_hit` verdadero y coste 0, sin llamada), también si la primera estimación se hizo por `POST /api/v1/estimate`;
  - con `capture_logs`, un único `estimation_completed` o `estimation_failed` con los campos de `estimate` y `streaming=True`, sin transcripción ni estimación;
  - el `X-Request-ID` enviado vuelve en la respuesta y está en los eventos registrados;
  - OpenAPI incluye el endpoint con `prompt_version` y `text/event-stream`.
- [x] 2.2 Implementar `stream_estimate` en `app/services/estimation_service.py`, las dependencias de validación compartidas y el endpoint en `app/routers/estimations.py` (diseño, decisión 9). Verificar:
  - que pasan los tests de 2.1;
  - que los de `test_estimate_endpoint.py` siguen en verde sin cambios;
  - `ruff` y `mypy`.
- [x] 2.3 Cerrar de forma explícita el stream cuando el cliente corta la conexión, porque FastAPI abandona el generador sin cerrarlo (hallazgo de la prueba manual de 7.2; diseño, decisión 9):
  - dependencia `stream_closer` en el router;
  - cierre del stream de LiteLLM en `GatewayStream`;
  - tests que lo reproducen: `test_client_disconnect_cancels_the_provider_call` (corte por ASGI) y `test_closing_early_closes_the_provider_stream`. Antes del arreglo, el primero fallaba.

## 3. Cliente HTTP de la interfaz

- [x] 3.1 Crear el paquete `app/ui/` y `tests/unit/ui/` (con `__init__.py`). Escribir `tests/unit/ui/test_estimation_client.py` con `httpx.MockTransport` y verificar que falla:
  - el cuerpo enviado tiene la transcripción y los tres valores del contrato, la cabecera `X-Request-ID` es la indicada y la ruta es la del streaming;
  - un stream con varios `delta` (incluidos saltos de línea y comillas) y un `done` produce los fragmentos en orden y deja un `EstimationSuccess` con la `EstimationResponse` y el `request_id` de la cabecera;
  - un `error` antes o a mitad del texto deja `service` con el mensaje tal cual;
  - un stream que termina sin evento final, un evento desconocido o un `done` que no valida dejan `unexpected`;
  - un 422 con `detail` lista da `validation` con los `msg` y el campo;
  - un 500 con cuerpo no JSON da `unexpected` con el código HTTP;
  - `httpx.ConnectError` da `unreachable`, y el mensaje contiene la URL y el comando de uvicorn;
  - `httpx.ReadTimeout` y el plazo total superado dan `timeout`, y el mensaje contiene los segundos;
  - las tres tablas de etiquetas cubren exactamente los miembros de `ProjectType`, `DetailLevel` y `OutputFormat`.
- [x] 3.2 Implementar `app/ui/estimation_client.py` (decisiones 1, 2, 3 y 4) y verificar que pasan los tests de 3.1, `ruff` y `mypy`.

## 4. Formulario de Streamlit

- [x] 4.1 Reescribir `tests/unit/test_streamlit_app.py` con `AppTest`, sustituyendo la fábrica del cliente por uno sobre `MockTransport`, y verificar que falla con la interfaz actual:
  - al abrir, se muestran el área de texto, los tres selectores con sus etiquetas y opciones y el botón, el panel indica «aún no hay estimaciones» y no se ha llamado al servicio;
  - un envío correcto con `data_pipeline`, `detailed` y `phases_table` llega al servicio con esos valores, y se muestran la estimación completa y las métricas (proveedor, modelo, `prompt_version`, tokens, latencia, coste, motivo de finalización y `request_id`);
  - las indicaciones de respaldo y de caché, y el coste «n/d» cuando es nulo;
  - el aviso de truncado con `finish_reason` `length`;
  - una transcripción vacía muestra un aviso sin llamar al servicio;
  - un `error` a mitad del stream, el servicio caído y un 422 muestran su aviso, y no quedan visibles la estimación ni las métricas anteriores;
  - dos envíos llevan `X-Request-ID` distintos;
  - una estimación con `<script>` no se interpreta como HTML;
  - el proceso de la interfaz no necesita `ANTHROPIC_API_KEY`.
- [x] 4.2 Reescribir `streamlit_app.py` como formulario con `st.write_stream` (decisiones 5 y 6) y verificar que pasan los tests de 4.1. No debe importar `app.services` (lo comprueba un test que inspecciona los imports del script).

## 5. Eliminación del chat y de los prompts v1/v2

- [x] 5.1 Eliminar `tests/unit/test_chat_request.py`, `tests/unit/test_chat_logging.py` y `tests/unit/test_estimation_prompt.py`. Quitar de `tests/unit/test_examples.py` los tests de `render_example` y de su equivalencia con `example_view`, conservando los de `example_view`. Quitar de `tests/unit/test_config.py` los casos de `CHAT_*`.
- [x] 5.2 Eliminar del código (decisión 7):
  - del servicio: `CHAT_PROMPT_VERSION`, `EstimationPrompt`, `ChatRequest`, `ChatInputError`, `build_system_prompt`, `build_estimation_prompt`, `build_chat_request`, `log_chat_turn` y sus auxiliares;
  - `render_example`;
  - `chat_max_turns` y `chat_max_followup_chars` de `Settings` y `.env.example`;
  - `app/prompts/estimation_system.v1.md` y `.v2.md`.

  Actualizar los docstrings del servicio y de `app/prompts/`. Verificar con `grep` que no quedan referencias a lo eliminado fuera de `openspec/changes/archive/` y `docs/sesiones/sesion-0[1-3].md`. Después, verificar que pasan la suite completa, `ruff` y `mypy`.

## 6. Prueba live y documentación

- [x] 6.1 Añadir a `tests/live/test_estimate_live.py` una estimación real por `POST /api/v1/estimate/stream` (formato `line_items`, sin caché) que compruebe:
  - varios `delta`;
  - un `done` con `cache_hit` falso;
  - que la concatenación coincide con `estimation`.

  Ejecutarla (unos 0,0015 USD) y anotar latencia, tokens y coste.
- [x] 6.2 Actualizar el README:
  - la tabla de endpoints, con `POST /api/v1/estimate/stream`, sus eventos y un ejemplo con `curl -N`;
  - la sección de la interfaz, que pasa a «Interfaz de estimación (Streamlit)» y explica que necesita el servicio levantado, con los dos comandos, sus controles y sus métricas;
  - las variables `ESTIMATION_API_*`;
  - la tabla de eventos, sin `estimation_chat_*` y con `streaming`;
  - el `request_id` por envío;
  - el árbol de estructura, con `app/ui/`;
  - el stack, con httpx;
  - la frase sobre el prompt `v2` del chat.
- [x] 6.3 Actualizar `CLAUDE.md` (`app/ui/` y la interfaz como cliente HTTP del endpoint en streaming) y el `context` de `openspec/config.yaml`:
  - sin chat ni `v2`;
  - formulario sobre HTTP con SSE;
  - los dos endpoints;
  - httpx en el stack.

  Verificar que no quedan menciones al chat como funcionalidad vigente.

## 7. Verificación final

- [x] 7.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, y comprobar que todo pasa. Anotar el número de tests antes (504) y después: 495 en verde (se retiran los tests del chat y de los prompts v1/v2 y se añaden los del formulario, el cliente y el endpoint en streaming) y 12 `live` excluidos.
- [ ] 7.2 Levantar `uv run uvicorn app.main:app` y `uv run streamlit run streamlit_app.py` y comprobar a mano:
  - una estimación real con cada `output_format`, con pintado progresivo, métricas y `request_id`;
  - el mismo `request_id` en los registros del servicio;
  - una segunda petición idéntica sale de la caché;
  - con el servicio parado, la interfaz muestra el aviso con el comando de arranque;
  - si se corta la conexión a mitad del stream, el servicio no falla y su registro queda coherente.

  Anotar latencia, tokens y coste para la memoria de la sesión.
- [ ] 7.3 Definition of Done:
  - tests nuevos en verde y sin regresiones;
  - README, `.env.example`, `CLAUDE.md` y el `context` de OpenSpec al día;
  - specs coherentes con el código, con `openspec validate --strict` en verde.

## Workflow follow-up

- Verificar el cambio con `openspec-verify-change` y resolver o justificar sus hallazgos.
- Archivar el cambio y comprobar que `openspec/specs/` incorpora `estimation-form`, retira `estimation-chat` y aplica los deltas de `estimation-api`, `estimation-context` y `structured-logging`.
- Cerrar la sesión:
  - memoria `docs/sesiones/sesion-04.md`;
  - fila del índice del README;
  - versión 0.4.0 en `pyproject.toml` y `app/__init__.py`;
  - PR, tag `entrega-sesion-04` y rama `pre-session-04` (estos tres, con confirmación del usuario).
