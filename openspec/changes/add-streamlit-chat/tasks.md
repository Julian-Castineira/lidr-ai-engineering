# Tasks

## 1. Dependencias

- [x] 1.1 Añadir `uv add streamlit` (1.67.0, vigente en PyPI el 2026-12-01) y verificar:
  - que `uv.lock` se actualiza;
  - que `uv run python -c "import streamlit; from streamlit.testing.v1 import AppTest"` funciona;
  - que `uv run pytest` sigue en verde (185 tests).

## 2. Configuración

- [x] 2.1 Escribir tests de `Settings` y verificar rojo:
  - `CHAT_MAX_TURNS` (6) y `CHAT_MAX_FOLLOWUP_CHARS` (2.000) por defecto;
  - lectura sin prefijo;
  - valores menores que 1 rechazados nombrando la variable.
- [x] 2.2 Ampliar `app/config.py` con `chat_max_turns` y `chat_max_followup_chars` (con `validation_alias`) y verificar que pasan los tests de 2.1.
- [x] 2.3 Documentar las dos variables en `.env.example` y verificar que pasa `test_env_example_matches_settings`.

## 3. Mensajes de error compartidos

- [x] 3.1 Mover `ERROR_MESSAGES` de `app/routers/estimations.py` a `app/services/schemas.py` (D4), con el router importándolo. Verificar que los tests del endpoint pasan sin cambios y que hay un mensaje por cada `ErrorType`.

## 4. Servicio de LLM: consulta en streaming

- [x] 4.1 Ampliar `FakeClient` en `tests/conftest.py` con `messages.stream(**kwargs)`: context manager con `text_stream` (fragmentos configurables, o excepción tras N fragmentos) y `get_final_message()`. Guarda los kwargs en `.calls`.
- [x] 4.2 Escribir tests de `stream_raw` y verificar rojo:
  - fragmentos «Hola», « mundo» y resultado con texto, modelo, `id`, `end_turn`, tokens, latencia ≥ 0 y `cost_usd` 0,002;
  - `.result` es `None` antes de agotar el stream;
  - errores 401, 429 y timeout al abrir, sin fragmentos y con el mismo `QueryError` que `call_raw`;
  - conexión perdida tras un fragmento: 1 fragmento y `connection`;
  - sin clave: `configuration` y sin llamada;
  - `refusal`;
  - `max_tokens` con aviso registrado;
  - misma petición que `call_raw` (`system`, `max_tokens`, `output_config`, historial multiturno);
  - segunda iteración vacía.
- [x] 4.3 Implementar `TextStream` y `stream_raw` en `app/services/llm_service.py` (D2), reutilizando `_build_request`, `_to_result`, `_failed_call` y `build_client`. Verificar que pasan los tests de 4.2 y todos los de `llm_service`, sin cambiarlos.

## 5. Contexto: prompt v2 y conversación del chat

- [x] 5.1 Escribir tests y verificar rojo:
  - `PROMPT_VERSION` es `v2`;
  - el system prompt incluye la sección «Repreguntas» después de «Formato de salida»;
  - se mantienen el orden rol → tarifas → ejemplos → formato y el resto de tests de `build_estimation_prompt`;
  - `estimation_system.v1.md` se puede cargar y no contiene «Repreguntas».
- [x] 5.2 Crear `app/prompts/estimation_system.v2.md` (v1 + sección «Repreguntas») y cambiar `PROMPT_VERSION` a `v2`. Verificar que pasan los tests de 5.1 y los existentes de contexto y endpoint.
- [x] 5.3 Escribir tests de `build_chat_request` y verificar rojo:
  - solo la transcripción: un mensaje idéntico al `user_message` del endpoint y el mismo `system`;
  - con repregunta: orden usuario/asistente/usuario;
  - `</transcripcion>` neutralizado en las repreguntas;
  - transcripción menor de 50 caracteres o mayor que el máximo;
  - repregunta vacía o de 2.001 caracteres;
  - 7.º turno de usuario con `CHAT_MAX_TURNS` 6.

  Todos los rechazos son `ChatInputError` con un mensaje que indica el límite.
- [x] 5.4 Implementar `ChatRequest`, `ChatInputError` y `build_chat_request` en `app/services/estimation_service.py` (D3) y verificar que pasan los tests de 5.3.
- [x] 5.5 Escribir el test e implementar `log_chat_turn` (D6). Verificar con `caplog`:
  - `estimation_chat_completed` con modelo, tokens, latencia, coste, `finish_reason`, `prompt_version` y turno;
  - `estimation_chat_failed` con la categoría;
  - el texto de la transcripción y de la respuesta no aparece en el registro.

## 6. Interfaz Streamlit

- [x] 6.1 Escribir tests con `AppTest` (stream y configuración simulados) y verificar rojo:
  - primer envío válido: mensaje de usuario y de asistente con el texto concatenado;
  - repregunta: 4 mensajes en orden;
  - transcripción corta: aviso y sin llamada;
  - límite de turnos: aviso;
  - `QueryError` `rate_limit`: `st.error` con el mensaje genérico y sin mensaje del asistente en el historial;
  - fallo a mitad del stream: sin turno guardado;
  - barra lateral con el system prompt, los 5 ejemplos y «aún no hay llamadas» antes de la primera llamada;
  - métricas de la última llamada tras ella;
  - `finish_reason` `length` con aviso;
  - «Nueva estimación» vacía historial y métricas;
  - sin `ANTHROPIC_API_KEY`: aviso nombrando la variable y sin llamada.
- [x] 6.2 Implementar `streamlit_app.py` (D1, D5). Verificar:
  - que pasan los tests de 6.1;
  - que no usa `unsafe_allow_html`;
  - que no contiene ninguna clave ni `st.secrets`.
- [x] 6.3 Añadir `streamlit_app.py` a la comprobación de mypy (comando documentado) y verificar que `uv run mypy app experiments streamlit_app.py` pasa en modo strict.

## 7. Test live

- [x] 7.1 Añadir `tests/live/test_stream_live.py`:
  - `stream_raw` real con `max_tokens` bajo y `effort` `low`, con skip si no hay clave;
  - comprobar que llega más de un fragmento, que el resultado es `QueryResult` con tokens y coste, y que el texto concatenado coincide con `result.content`.

  Ejecutar `uv run pytest -m live` y anotar el coste.

## 8. Documentación

- [x] 8.1 Actualizar `README.md`:
  - sección «Interfaz de chat» con `uv run streamlit run streamlit_app.py`;
  - estructura con `streamlit_app.py`;
  - comando de mypy;
  - variables `CHAT_*`.
- [x] 8.2 Actualizar `CLAUDE.md` (estructura y comandos) y el `context` de `openspec/config.yaml` (Streamlit en el stack, `streamlit_app.py` y prompt v2). Verificar que `openspec validate add-streamlit-chat --strict` pasa.

## 9. Verificación final

- [x] 9.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, todos en verde y sin regresiones.
- [x] 9.2 Probar a mano `uv run streamlit run streamlit_app.py` con la transcripción de prueba de la Sesión 2 (landing + HubSpot + blog) y la repregunta «¿y sin el blog?». Marcar el checklist del enunciado:
  - la interfaz se abre;
  - llega la estimación;
  - la conversación persiste;
  - la respuesta llega en streaming;
  - la API key sale de `.env`.

  Anotar las métricas mostradas.
- [ ] 9.3 Definition of Done: tests en verde sin regresiones, documentación actualizada y specs coherentes con el código (`openspec-verify-change`).

## Workflow follow-up

- Archivar el cambio con `openspec-archive-change` tras la verificación, antes de empezar el cambio 2 (`add-provider-router`).
