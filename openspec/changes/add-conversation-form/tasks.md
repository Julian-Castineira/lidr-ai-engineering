# Tasks

Un commit por grupo. Los tests de cada grupo se escriben antes que su código y deben fallar por el motivo esperado.

## 1. Turno por fases y turno en streaming en el servicio

- [x] 1.1 Partir `run_turn` (`app/services/session_service.py`) en preparar, consultar y completar, sin cambiar su firma ni su comportamiento (decisión 2). Verificación: `uv run pytest tests/unit/test_session_service.py tests/unit/test_sessions_endpoint.py tests/unit/test_session_attachments_endpoint.py` pasa sin modificar ningún test.
- [x] 1.2 Escribir en `tests/unit/test_session_service.py` los tests del turno en streaming, con `FakeLiteLLM`, y comprobar que fallan:
  - los fragmentos son los del proveedor y el cierre devuelve el mismo `TurnOutcome` que `run_turn` para la misma entrada (misma memoria, mismo `turn`, mismas consultas al LLM);
  - con adjuntos, el cierre hace las dos extracciones en el orden `message`, `attachments`;
  - un fallo del proveedor, antes o después del primer fragmento, devuelve el `QueryError` y deja la sesión como estaba, sin consulta de extracción;
  - dejar de consumir los fragmentos registra `estimation_cancelled` y no guarda nada ni en la sesión ni en la caché;
  - una estimación truncada se guarda.
- [x] 1.3 Implementar la función de stream gemela de `query_estimation` en `app/services/estimation_service.py` (la usa también `stream_estimate`) y el turno en streaming en `session_service.py`, y actualizar los docstrings de los dos módulos. Verificación: los tests de 1.2 pasan y `uv run pytest tests/unit/test_estimate_stream_endpoint.py` sigue en verde sin cambios.

## 2. Reserva compartida y endpoint en streaming

- [x] 2.1 Añadir a `tests/session_api.py` el envío de un turno en streaming y la lectura de sus eventos, y escribir en `tests/unit/test_session_stream_endpoint.py` los tests de los requisitos «Turno de estimación en streaming» (seis escenarios), «Memoria actualizada antes del evento final» (tres) y «Errores de un turno en streaming» (siete), más «Turno simultáneo durante un stream» y «Documentación del turno en streaming». Verificación: fallan porque la ruta no existe.
- [x] 2.2 Convertir la reserva del turno en una dependencia con `yield` que depende de `current_session` y de `validated_turn` y entrega una reserva que se libera una sola vez (decisión 3), y usarla en `create_session_estimation`, que la libera antes de responder. Verificación: `uv run pytest tests/unit/test_sessions_endpoint.py tests/unit/test_session_attachments_endpoint.py` pasa sin modificar ningún test, incluido el orden 413, 400, 404, 422 y 409.
- [x] 2.3 Implementar `POST /api/v1/sessions/{session_id}/estimate/stream` en `app/routers/sessions.py`: generador asíncrono sobre `iterate_in_threadpool`, `stream_closer`, fase de completar protegida de la cancelación, liberación antes de `done` y `_turn_response` para el evento final (decisiones 1, 4, 5 y 6), con `require_form`, `max_body_size` y las respuestas 400, 404, 409, 413 y 422 documentadas. Verificación: los tests de 2.1 pasan.
- [x] 2.4 Escribir los tests del requisito «Corte del cliente en un turno en streaming» (cuatro escenarios: el de la espera al proveedor se añadió al implementar) con el arnés ASGI de `tests/unit/test_estimate_stream_endpoint.py`, que pasa a `tests/session_api.py` como `LiveTurn`, y uno más que compruebe que la llamada al proveedor se cierra antes de que la sesión quede libre. Verificación: pasan, y el del corte con la estimación completa falla si se quita la protección de la cancelación.
- [x] 2.5 Documentar el endpoint: descripción de OpenAPI, sección de sesiones del `README.md` (ejemplo con `curl -N`, eventos, errores y qué se guarda si el cliente corta) y línea de `routers/` del `CLAUDE.md`. Verificación: el ejemplo del README se ejecuta tal como está escrito en 6.3.

## 3. Cliente de la interfaz

- [x] 3.1 Escribir en `tests/unit/ui/test_estimation_client.py`, con `httpx.MockTransport`, los tests de las tres operaciones (decisión 8) y comprobar que fallan:
  - crear sesión y leer estado, con sus fallos (servicio caído, 404, respuesta inesperada);
  - el turno envía un formulario multipart con `transcript`, los tres parámetros y cada fichero en `attachments` con su nombre y su contenido, y la cabecera `X-Request-ID`;
  - fragmentos y resultado final con `SessionEstimationResponse`;
  - fallos: evento `error`, stream cortado sin evento final, plazo total, 404 (`session_expired`), 409 (`session_busy`), 413 (`too_large`), 422 de campo y 422 de adjunto, que antepone el nombre del fichero señalado por su posición.
- [x] 3.2 Implementar las tres operaciones en `app/ui/estimation_client.py` y retirar `stream_estimate`, `STREAM_PATH` y sus tests. Verificación: los tests de 3.1 pasan, `uv run mypy app experiments streamlit_app.py` no da errores salvo los de `streamlit_app.py`, que se resuelven en el grupo 5, y el módulo sigue sin importar `app.services`.

## 4. Presentación segura del Markdown

- [x] 4.1 Escribir `tests/unit/ui/test_markdown.py` y la función de `app/ui/markdown.py` que neutraliza las imágenes (decisión 10): imagen en línea, imagen por referencia, varias en un texto, `!` y `[` separados, texto sin imágenes intacto y resultado idempotente. Verificación: los tests fallan antes de escribir la función y pasan después.
- [x] 4.2 Dejar sin lenguaje los bloques de código del Markdown que pinta la interfaz, para que ningún bloque `mermaid` se dibuje (decisión 10; hallazgo de la revisión de seguridad del grupo 5): tests en `tests/unit/ui/test_markdown.py` (acentos graves y virgulillas, mayúsculas, entidades, sufijos, sangría, citas, listas, bloque partido entre fragmentos, texto sin bloques intacto e idempotencia) y el escenario «Diagrama en la estimación» en `tests/unit/test_streamlit_app.py`. Verificación: los tests fallan antes del cambio y pasan después.

## 5. Interfaz conversacional

- [x] 5.1 Reescribir `tests/unit/test_streamlit_app.py` con `AppTest` y un servicio simulado con `httpx.MockTransport`, cubriendo los nueve requisitos de la spec delta de `estimation-form` (44 escenarios, con el de 4.2), y comprobar que fallan. Los tests de «Configuración del cliente del servicio», que no cambia, se conservan. Los adjuntos se suben con `file_uploader.set_value` y se generan con `tests/documents.py`.
- [x] 5.2 Implementar en `streamlit_app.py` la sesión, la conversación y el formulario (decisión 9): creación al abrir, `st.chat_message`, contenedor del turno en curso repintado con el texto neutralizado, claves con generación para el mensaje y los adjuntos, y relanzado tras cada envío. Verificación: pasan los tests de «Sesión de la conversación», «Conversación por turnos», «Formulario de estimación», «Estimación a través del servicio HTTP» y «Privacidad y presentación segura».
- [x] 5.3 Implementar el panel lateral: memoria del proyecto como texto, métricas del último turno con su número, identificador de la sesión abreviado y «Nueva conversación». Verificación: pasan los tests de «Memoria del proyecto visible» y «Métricas de la última estimación».
- [x] 5.4 Implementar la presentación de los fallos nuevos y la resincronización (decisión 11). Verificación: pasan los tests de «Presentación de errores del servicio» y «Conversación coherente con el servicio», y `test_interface_does_not_import_the_services` sigue en verde.
- [x] 5.5 Documentar la interfaz: sección del `README.md` (cómo lanzarla, qué muestra, qué pasa al recargar y al reiniciar el servicio, y por qué no se cargan las imágenes), `CLAUDE.md`, `context` de `openspec/config.yaml` y `## Purpose` de `openspec/specs/estimation-form/spec.md`. Verificación: `openspec validate --specs` pasa y los comandos del README son los de 6.3.

## 6. Verificación de integración

- [ ] 6.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy app experiments streamlit_app.py` y `openspec validate add-conversation-form --strict`, y verificar que todo pasa sin regresiones. Anotar el número de tests.
- [ ] 6.2 Con la API real, solo con aprobación expresa y menos de 0,01 USD: `tests/live/test_session_stream_live.py`, una conversación en streaming de dos turnos, el primero con un PDF generado en el test. Verificar que llegan fragmentos, que `done` trae la memoria con un hecho del documento y que el segundo turno conserva el contexto. Anotar el tiempo hasta el primer fragmento, la latencia total, los tokens y el coste de cada consulta, escribiendo la salida completa en un fichero.
- [ ] 6.3 Con el servicio (`uv run uvicorn app.main:app`, `LOG_FORMAT=json`) y la interfaz (`uv run streamlit run streamlit_app.py`) levantados, solo con aprobación expresa y menos de 0,02 USD, comprobar y anotar:
  - conversación de tres turnos con un adjunto en el primero: pintado progresivo, panel de memoria y métricas, formulario vacío tras cada turno;
  - «Nueva conversación», y reinicio del servicio a mitad de una conversación (aviso de sesión caducada);
  - el ejemplo `curl -N` del README, y un corte con Ctrl+C durante los fragmentos: `estimation_cancelled` en el registro, la sesión libre y `turn_count` sin cambios; anotar si uvicorn registra el corte como error;
  - el supuesto de la decisión 10: sin neutralizar, el navegador pide la imagen de un Markdown y la de un nodo de un diagrama Mermaid; neutralizados, no pide ninguna;
  - el registro no contiene mensajes, texto de adjuntos, estimaciones ni el identificador completo de la sesión.
- [ ] 6.4 Comprobar la Definition of Done y anotar el resultado: tests nuevos en verde y sin regresiones; documentación al día (README, OpenAPI, `CLAUDE.md`, `openspec/config.yaml`; `.env.example` no cambia); cada escenario de las specs delta cubierto por un test o por una comprobación anotada de 6.3; y ninguna divergencia entre el código y los artefactos. Si la implementación obliga a desviarse, los artefactos se actualizan antes de seguir.

## 7. Verificación previa al archivado

- [ ] 7.1 Verificar el cambio con `openspec-verify-change`: tareas, requisitos y escenarios de las specs delta contra el código y los tests, decisiones del diseño, documentación y convenciones del repo. Resolver o justificar cada hallazgo y anotar el resultado antes de archivar.

## Workflow follow-up

- Archivar el cambio con `openspec-archive-change`, sincronizando las specs de `estimation-sessions` y `estimation-form`.
- Cierre de la Sesión 05, cada paso con confirmación: memoria `docs/sesiones/sesion-05.md` con las cifras reales y el checklist del enunciado, fila del índice del `README.md`, versión 0.5.0, comprobación de `PRICING_VERIFIED_ON`, push, PR `sesion-05 → main`, rama `pre-session-05`, tag `entrega-sesion-05` y fusión con `--no-ff`.
