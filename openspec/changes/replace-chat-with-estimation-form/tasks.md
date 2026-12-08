# Tasks

## 1. Dependencia y configuración

- [ ] 1.1 Ejecutar `uv add "httpx>=0.29.0"` (tras la aprobación del usuario) y comprobar:
  - `httpx` aparece como dependencia directa en `pyproject.toml`;
  - `uv.lock` no cambia otras versiones;
  - `uv run pytest` sigue en verde (línea base: 504 tests).
- [ ] 1.2 Escribir en `tests/unit/test_config.py` los tests de `ESTIMATION_API_URL` y `ESTIMATION_API_TIMEOUT_S` y verificar que fallan:
  - valores por defecto `http://127.0.0.1:8000` y 180;
  - override por variable de entorno;
  - `ftp://ejemplo`, una cadena vacía y un timeout 0 fallan nombrando la variable;
  - `.env.example` documenta ambas.
- [ ] 1.3 Añadir los dos campos a `Settings` en `app/config.py` (diseño, decisión 4) y documentarlos en `.env.example`, en una sección de la interfaz que sustituye a la del chat. Verificar que pasan los tests de 1.2.

## 2. Cliente HTTP de la interfaz

- [ ] 2.1 Crear el paquete `app/ui/` y `tests/unit/ui/` (con `__init__.py`). Escribir `tests/unit/ui/test_estimation_client.py` con `httpx.MockTransport` y verificar que falla:
  - el cuerpo enviado tiene la transcripción y los tres valores del contrato, y la cabecera `X-Request-ID` es la indicada;
  - un 200 se parsea como `EstimationSuccess` con la `EstimationResponse` completa y el `request_id` de la cabecera de respuesta;
  - un 422 con `detail` lista da `validation` con los `msg` y el campo;
  - un 422 con `detail` objeto (negativa del modelo) y un 503 `all_providers_failed` dan `service` con `detail.message` tal cual;
  - `httpx.ConnectError` da `unreachable`, y el mensaje contiene la URL y el comando de uvicorn;
  - `httpx.ReadTimeout` da `timeout`, y el mensaje contiene los segundos configurados;
  - un 500 con cuerpo no JSON y un 200 que no valida dan `unexpected` con el código HTTP;
  - las tres tablas de etiquetas cubren exactamente los miembros de `ProjectType`, `DetailLevel` y `OutputFormat`.
- [ ] 2.2 Implementar `app/ui/estimation_client.py` (decisiones 1, 2 y 3) y verificar que pasan los tests de 2.1, `ruff` y `mypy`.

## 3. Formulario de Streamlit

- [ ] 3.1 Reescribir `tests/unit/test_streamlit_app.py` con `AppTest`, sustituyendo la fábrica del cliente por uno sobre `MockTransport`, y verificar que falla con la interfaz actual:
  - al abrir, se muestran el área de texto, los tres selectores con sus etiquetas y opciones y el botón, el panel indica «aún no hay estimaciones» y no se ha llamado al servicio;
  - un envío correcto con `data_pipeline`, `detailed` y `phases_table` llega al servicio con esos valores, y se muestran la estimación y las métricas (proveedor, modelo, `prompt_version`, tokens, latencia, coste, motivo de finalización y `request_id`);
  - las indicaciones de respaldo y de caché, y el coste «n/d» cuando es nulo;
  - el aviso de truncado con `finish_reason` `length`;
  - una transcripción vacía muestra un aviso sin llamar al servicio;
  - el servicio caído, un 422 de validación y un 503 muestran su aviso, y no queda visible la estimación anterior;
  - dos envíos llevan `X-Request-ID` distintos;
  - una estimación con `<script>` no se interpreta como HTML;
  - el proceso de la interfaz no necesita `ANTHROPIC_API_KEY`.
- [ ] 3.2 Reescribir `streamlit_app.py` como formulario (decisiones 5 y 6) y verificar que pasan los tests de 3.1. No debe importar `app.services` (lo comprueba un test que inspecciona los imports del script).

## 4. Eliminación del chat y de los prompts v1/v2

- [ ] 4.1 Eliminar `tests/unit/test_chat_request.py`, `tests/unit/test_chat_logging.py` y `tests/unit/test_estimation_prompt.py`. Quitar de `tests/unit/test_examples.py` los tests de `render_example` y de su equivalencia con `example_view`, conservando los de `example_view`. Quitar de `tests/unit/test_config.py` los casos de `CHAT_*`.
- [ ] 4.2 Eliminar del código (decisión 7):
  - del servicio: `CHAT_PROMPT_VERSION`, `EstimationPrompt`, `ChatRequest`, `ChatInputError`, `build_system_prompt`, `build_estimation_prompt`, `build_chat_request`, `log_chat_turn` y sus auxiliares;
  - `render_example`;
  - `chat_max_turns` y `chat_max_followup_chars` de `Settings` y `.env.example`;
  - `app/prompts/estimation_system.v1.md` y `.v2.md`.

  Actualizar los docstrings del servicio y de `app/prompts/`. Verificar con `grep` que no quedan referencias a lo eliminado fuera de `openspec/changes/archive/` y `docs/sesiones/sesion-0[1-3].md`. Después, verificar que pasan la suite completa, `ruff` y `mypy`.

## 5. Documentación

- [ ] 5.1 Actualizar el README:
  - la sección de la interfaz, que pasa a «Interfaz de estimación (Streamlit)» y explica que necesita el servicio levantado, con los dos comandos, sus controles, sus métricas y la dependencia del servicio;
  - las variables `ESTIMATION_API_*`;
  - la tabla de eventos, sin `estimation_chat_*`;
  - el `request_id` por envío;
  - el árbol de estructura, con `app/ui/`;
  - el stack, con httpx;
  - la frase sobre el prompt `v2` del chat.
- [ ] 5.2 Actualizar `CLAUDE.md` (`app/ui/` y la interfaz como cliente HTTP del endpoint) y el `context` de `openspec/config.yaml`:
  - sin chat ni `v2`;
  - formulario sobre HTTP;
  - httpx en el stack.

  Verificar que no quedan menciones al chat como funcionalidad vigente.

## 6. Verificación final

- [ ] 6.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, y comprobar que todo pasa. Anotar el número de tests antes (504) y después.
- [ ] 6.2 Levantar `uv run uvicorn app.main:app` y `uv run streamlit run streamlit_app.py` y comprobar a mano:
  - una estimación real con cada `output_format`, con métricas y `request_id`;
  - el mismo `request_id` en los registros del servicio;
  - una segunda petición idéntica sale de la caché;
  - con el servicio parado, la interfaz muestra el aviso con el comando de arranque.

  Anotar latencia, tokens y coste para la memoria de la sesión.
- [ ] 6.3 Definition of Done:
  - tests nuevos en verde y sin regresiones;
  - README, `.env.example`, `CLAUDE.md` y el `context` de OpenSpec al día;
  - specs coherentes con el código, con `openspec validate --strict` en verde.

## Workflow follow-up

- Verificar el cambio con `openspec-verify-change` y resolver o justificar sus hallazgos.
- Archivar el cambio y comprobar que `openspec/specs/` incorpora `estimation-form`, retira `estimation-chat` y aplica los deltas de `estimation-context` y `structured-logging`.
- Cerrar la sesión:
  - memoria `docs/sesiones/sesion-04.md`;
  - fila del índice del README;
  - versión 0.4.0 en `pyproject.toml` y `app/__init__.py`;
  - PR, tag `entrega-sesion-04` y rama `pre-session-04` (estos tres, con confirmación del usuario).
