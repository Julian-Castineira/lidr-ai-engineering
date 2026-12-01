# Proposal

## Why

La Sesión 3 del Máster («Patrones de diseño para wrappers de modelos») pide un wrapper de interfaz conversacional para el estimador de la Sesión 2. Hoy el servicio solo se puede probar con curl, Postman o Swagger, y la estimación llega de golpe tras 5–20 s de generación. El ejercicio pide un `streamlit_app.py` en la raíz:
- un chat donde pegar la transcripción (nivel 1);
- la estimación en streaming token a token (nivel 2);
- de forma opcional, un panel con el contexto CAG y las métricas de la última llamada (nivel 3).

Para quién:
- el profesor, que evalúa la entrega de forma aislada con un checklist de 5 puntos;
- el propio autor, que usará esta interfaz para iterar sobre el estimador en las sesiones siguientes.

Objetivo: una interfaz de demostración local que reutilice la lógica LLM y el system prompt del endpoint, sin duplicar código y sin exponer la API key. Es la primera de las cuatro piezas de la Sesión 3, y la única con plazo de entrega. Las otras tres (wrapper de proveedores, caché y observabilidad) llegan en cambios posteriores.

## What Changes

- **Interfaz de chat** `streamlit_app.py` en la raíz, ejecutable con `uv run streamlit run streamlit_app.py`:
  - Nivel 1: `st.chat_input` y `st.chat_message`, con el historial en `st.session_state`, de modo que la conversación persiste entre las re-ejecuciones del script.
  - Nivel 2: la respuesta se pinta en streaming con `st.write_stream`.
  - Nivel 3: barra lateral con el system prompt activo (solo lectura), los ejemplos CAG precargados y las métricas de la última llamada. Las métricas son modelo, tokens de entrada y salida, latencia, coste en USD y motivo de finalización.
  - Botón «Nueva estimación» que vacía la conversación.
  - Los errores se muestran con un mensaje genérico, sin detalles internos, alineados con los mensajes de la API.
- **Conversación multiturno acotada**:
  - El primer mensaje es la transcripción: se valida con los mismos límites que el endpoint (mínimo 50 caracteres y el máximo configurado) y se envía delimitada en `<transcripcion>`.
  - Los mensajes siguientes son repreguntas sobre la estimación (p. ej. «¿y sin el blog?») y se envían con el historial completo.
  - Límites configurables de turnos y de caracteres por repregunta, para acotar el coste.
- **Streaming en la capa LLM**: nueva consulta en streaming que entrega el texto por fragmentos y, al terminar, el mismo resultado tipado (`QueryResult` / `QueryError`) que la consulta normal, con tokens, coste, latencia y motivo de parada. Los errores del proveedor, también a mitad del stream, se devuelven tipados y no se propagan como excepciones.
- **System prompt v2**: copia del v1 con una sección que indica cómo responder a las repreguntas (estimación revisada completa, con el mismo formato). La usan tanto el endpoint como el chat, para que el system prompt sea el mismo en ambos. El v1 se conserva sin cambios.
- **Configuración**: nuevas variables `CHAT_MAX_TURNS` y `CHAT_MAX_FOLLOWUP_CHARS`, documentadas en `.env.example`. La API key se sigue leyendo de `.env` con la configuración existente; no se introduce `st.secrets`.
- **Tests**:
  - unitarios sin red para el streaming (cliente simulado), la construcción de la conversación y la app (`streamlit.testing.v1.AppTest` con el LLM simulado);
  - un test `live` opt-in de streaming contra la API real.
- **Documentación**: README (cómo lanzar la interfaz y las nuevas variables), `CLAUDE.md` y el `context` de `openspec/config.yaml` (Streamlit en el stack y `streamlit_app.py` en la estructura).

### Fuera de alcance

- Abstracción de proveedores con LiteLLM, fallback a Gemini, caché de respuestas y logging estructurado. Son los cambios 2–4 de esta sesión; el ejercicio conecta Streamlit directamente con la capa LLM, que se refactoriza después.
- Endpoint de streaming (SSE) en la API HTTP: la interfaz importa el servicio y no llama al endpoint.
- Persistencia de conversaciones, autenticación, despliegue (Streamlit Community Cloud) y multiusuario.
- Cambios en el contrato de `POST /api/v1/estimate`.

## Capabilities

### New Capabilities

- `estimation-chat`: interfaz conversacional del estimador. Cubre el chat con historial de sesión, la respuesta en streaming, la barra lateral con el contexto y las métricas, el reinicio de la conversación, la presentación de errores y la lectura segura de la API key.

### Modified Capabilities

- `llm-client`: se añade la consulta en streaming, con el mismo contrato de resultado, métricas y errores tipados que la consulta síncrona. Los requisitos existentes no cambian.
- `estimation-context`: se añade la construcción de la conversación del chat (transcripción delimitada como primer turno, repreguntas y límites). El prompt versionado pasa a la v2, con instrucciones para las repreguntas.

## Impact

- **Ficheros nuevos**:
  - `streamlit_app.py`
  - `app/prompts/estimation_system.v2.md`
  - tests en `tests/unit/` (streaming, conversación y app) y en `tests/live/` (streaming)
- **Ficheros modificados**:
  - `app/services/llm_service.py` (consulta en streaming)
  - `app/services/estimation_service.py` (conversación y `PROMPT_VERSION = "v2"`)
  - `app/config.py`
  - `tests/conftest.py` (cliente simulado con `messages.stream`)
  - `.env.example`, `pyproject.toml`, `uv.lock`, `README.md`, `CLAUDE.md` y `openspec/config.yaml`
- **API HTTP**: sin cambios de contrato. El endpoint usa el prompt v2, cuya única diferencia es la sección de repreguntas, que no aplica a una consulta de un solo turno. No hay modelo de datos ni migraciones.
- **Dependencias**: `streamlit` como dependencia de runtime. La versión vigente en PyPI el 2026-12-01 es la 1.67.0 (Python ≥ 3.11), fijada en `uv.lock`.
- **LLM: modelo, coste y latencia**:
  - Modelo `claude-haiku-5-5`, con la configuración vigente.
  - Primer turno: el mismo coste que el endpoint, menos de 0,003 USD.
  - Cada repregunta reenvía el system prompt y el historial: unos 4.000–12.000 tokens de entrada. Con los límites por defecto (6 turnos), una conversación completa cuesta menos de 0,02 USD.
  - La latencia total no cambia, pero el primer texto aparece en 1–3 s en lugar de esperar a la respuesta completa.
- **Evaluación**:
  - Del flujo, con tests deterministas (fragmentos y resultado final del stream, conversación construida, app con el LLM simulado) y un test `live` de streaming.
  - De la interfaz, de forma manual con el checklist del enunciado.
  - De la calidad de las repreguntas, de forma manual con transcripciones ficticias.
- **Riesgos**:
  - Prompt injection en las repreguntas. Van como turnos de usuario, el system prompt mantiene la restricción de tratar la entrada como datos y la salida se pinta como Markdown sin HTML (`unsafe_allow_html` desactivado).
  - Coste creciente por turno, acotado por los límites configurables.
  - Privacidad: la conversación solo vive en la sesión del navegador y en memoria del proceso, y no se registran transcripciones ni salidas.
  - La app es local y sin autenticación; no se despliega.
- **Rollback**: el cambio solo añade ficheros y amplía módulos en la rama `sesion-03`. Para revertirlo basta con no fusionar o revertir los commits. El endpoint puede volver al prompt v1 cambiando `PROMPT_VERSION`.
