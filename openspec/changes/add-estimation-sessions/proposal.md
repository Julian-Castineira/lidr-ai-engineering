# Proposal

## Why

El estimador de la Sesión 4 es transaccional: cada petición lleva una transcripción y devuelve una estimación, y el servicio no recuerda nada entre peticiones. Estimar un proyecto real no funciona así. Quien estima lee el resultado y lo corrige: «seremos tres», «ya no usamos Rails», «añade el módulo de pagos». Hoy cada corrección obliga a reenviarlo todo, y el modelo no sabe qué se acordó antes.

La Sesión 5 del Máster («Funcionalidades avanzadas») pide convertir el estimador en una conversación sobre un mismo proyecto, apoyada en dos estructuras distintas:
- el **historial**: los mensajes en bruto, acotado por una ventana deslizante;
- la **memoria**: hechos del proyecto destilados en una estructura tipada (`project_metadata`), que se conservan aunque la ventana descarte los mensajes de los que salieron.

Este cambio cubre los pasos 1, 2, 4 y 5 del enunciado: sesiones, endpoint de varios turnos, memoria y ventana. Los adjuntos (paso 3) y la interfaz conversacional con streaming (paso 6) son los dos cambios siguientes: `add-session-attachments` y `add-conversation-form`.

Para quién:
- quien usa el estimador, que itera sobre una estimación sin repetir el contexto;
- quien integra o revisa el servicio, que puede ver qué recuerda el sistema de cada conversación y con qué límites.

Objetivo: que tras varios turnos el modelo mantenga el nombre y los hechos acordados del proyecto, que esa memoria sea visible y verificable en cada respuesta, y que el contexto enviado al modelo tenga un tamaño acotado.

## What Changes

- **Endpoints nuevos** bajo `/api/v1` (`app/routers/sessions.py`):
  - `POST /api/v1/sessions` → 201 con el estado de la sesión nueva: `session_id` (UUID v4), contadores a cero y memoria vacía.
  - `GET /api/v1/sessions/{session_id}` → `session_id`, `turn_count`, `history_turns`, `max_turns` y `project_metadata`, sin el contenido del historial.
  - `POST /api/v1/sessions/{session_id}/estimate` → un turno. Recibe un formulario `multipart/form-data` con `transcript`, `project_type`, `detail_level` y `output_format`. Responde con los campos de `EstimationResponse` más `session_id`, `turn`, `project_metadata` y `memory_updated`.
  - Errores nuevos: 404 `session_not_found` (sesión inexistente o caducada) y 409 `session_busy` (otro turno de la misma sesión en curso). Los errores del proveedor se traducen igual que en `POST /api/v1/estimate`.
  - Un formulario que el servidor no puede leer, o con un campo de más de 1 MiB, responde 400: es el límite por campo del servidor HTTP y no se cambia.
  - El mínimo de 50 caracteres se exige solo en el primer turno: los siguientes admiten mensajes cortos, porque una rectificación como «ya no usamos Rails» tiene 18.
- **Los endpoints sin sesión no cambian.** `POST /api/v1/estimate` y `POST /api/v1/estimate/stream` siguen igual, con la versión `v3` por defecto.
- **Estado de la sesión** (`app/services/sessions.py`): `ConversationHistory`, `Session` e `InMemorySessionStore`, detrás del protocolo `SessionStore`. Vive en la memoria del proceso, con caducidad por inactividad y un máximo de sesiones.
- **Ventana deslizante:**
  - el historial conserva como máximo `SESSION_MAX_TURNS` turnos completados (6 por defecto) y `SESSION_MAX_HISTORY_CHARS` caracteres (100.000 por defecto);
  - cada consulta lleva el system prompt, esos turnos y el mensaje nuevo;
  - el system prompt no se guarda en el historial: se genera en cada turno con la memoria vigente, así que la ventana no puede descartarlo.
- **Memoria del proyecto** (`app/schemas/session.py`, `app/services/project_memory.py`):
  - `ProjectMetadata` tiene los cuatro campos del enunciado (`project_name`, `assumed_team_size`, `mentioned_technologies`, `agreed_scope`) y dos de la lección (`explicit_constraints`, `rejected_options`), necesarios para rectificar.
  - Tras cada turno, un extractor LLM con salida estructurada lee **solo el mensaje del usuario** y la memoria actual y devuelve los hechos nuevos o retirados.
  - El código fusiona esos hechos con la memoria, los sanea y aplica los límites de cada campo.
  - De la respuesta del modelo solo se toma, con una expresión regular, el nombre del título, y solo si el proyecto aún no tiene nombre.
  - Si el extractor falla, el turno se responde igual y la memoria conserva lo anterior.
- **Plantillas de prompts:**
  - `app/prompts/estimation/v4/`: la `v3` más las reglas de conversación, el bloque `<project_metadata>` (se omite si la memoria está vacía) y un mensaje de usuario distinto para el primer turno y para los siguientes. La `v3` no se edita.
  - `app/prompts/project_memory/v1/`: el prompt del extractor, con ejemplos que incluyen una rectificación.
  - La huella del evento `prompt_rendered` se calcula sin la memoria, para que no derive de datos del usuario.
- **Pasarela y caché** (`app/services/llm_gateway.py`, `app/services/cache.py`): la consulta asíncrona acepta un esquema de salida opcional, que pasa a formar parte de la clave de caché cuando se usa. Las claves de las consultas sin esquema no cambian.
- **Configuración:** `SESSION_MAX_TURNS`, `SESSION_MAX_HISTORY_CHARS`, `SESSION_TTL_S`, `SESSION_MAX_SESSIONS`, `SESSION_PROMPT_VERSION` (`v4`, validada al arrancar), `SESSION_MEMORY_MAX_TOKENS` y `SESSION_MEMORY_EFFORT`.
- **Registro:** eventos de sesión y de extracción, sin contenido ni valores de la memoria. El identificador de sesión aparece solo abreviado (8 caracteres) en los eventos del servicio y en la URL que registra el servidor HTTP, y se redactan más nombres de campo. Un `X-Request-ID` que repita un identificador de la URL se descarta (precisado en la verificación: decisión 17 del diseño).
- **Dependencia:** `python-multipart` pasa a ser dependencia directa. Ya está instalada (0.0.34) como dependencia transitiva de Streamlit.
- **Tests:** los dos tests de integración del enunciado que corresponden a este cambio (continuidad entre dos turnos y límite de la ventana tras 8 turnos), con `httpx.AsyncClient` y `ASGITransport`, más los unitarios de cada pieza. El test del adjunto llega con `add-session-attachments`.
- **Documentación:** README (sesiones, memoria, ventana, límites y cómo se extrae la memoria), `.env.example`, `CLAUDE.md`, el `context` de `openspec/config.yaml` y la descripción de OpenAPI.

### Fuera de alcance

- Adjuntos PDF y Word: cambio `add-session-attachments`.
- Endpoint de turno en streaming y formulario conversacional de Streamlit: cambio `add-conversation-form`.
- Salida JSON de la estimación, guardrails y caché semántica (directo de la Sesión 4): la estimación sigue siendo Markdown.
- Resumen acumulativo del historial, anclas, patrón «tier», Actor-Critic-Boss y evaluación con golden dataset (directo de la Sesión 5).
- Persistencia de las sesiones, autenticación, límite de peticiones y borrado explícito de una sesión: las sesiones caducan solas.

## Capabilities

### New Capabilities
- `estimation-sessions`: ciclo de vida de las sesiones (creación, estado, caducidad y máximo), turno de estimación con historial, ventana deslizante, atomicidad y concurrencia de los turnos, y su registro.
- `project-memory`: memoria tipada del proyecto por sesión. Cubre los campos y sus límites, la extracción tras cada turno, la prioridad del usuario sobre el modelo, la rectificación, la fusión y el saneado por código y el comportamiento ante un fallo de la extracción.

### Modified Capabilities
- `estimation-context`: la versión `v4` añade al system prompt las reglas de conversación y el bloque de memoria, y distingue en el mensaje de usuario el primer turno de los siguientes. La `v4` pasa a ser la versión vigente de las sesiones.
- `prompt-templates`: la huella del evento `prompt_rendered` deja fuera los datos derivados del usuario que el system prompt pueda incluir.
- `llm-gateway`: la consulta asíncrona acepta un esquema de salida opcional.
- `llm-response-cache`: la clave de caché incluye el esquema de salida cuando se pide.
- `structured-logging`: los valores de la memoria y el identificador completo de la sesión quedan fuera de los eventos del servicio y de la URL que registra el servidor, se redactan más nombres de campo y el `request_id` no puede repetir un identificador de la URL.

## Impact

- **Código nuevo:** `app/schemas/session.py`, `app/services/sessions.py`, `app/services/project_memory.py`, `app/services/session_service.py`, `app/routers/sessions.py`, `app/prompts/estimation/v4/*.j2` y `app/prompts/project_memory/v1/*.j2`.
- **Código modificado:** `app/prompts/loader.py`, `app/services/llm_gateway.py`, `app/services/cache.py`, `app/services/schemas.py`, `app/services/estimation_service.py` y `app/routers/estimations.py` (funciones compartidas con el flujo de sesiones, sin cambio de comportamiento), `app/config.py`, `app/main.py` y `app/logging_config.py`.
- **API pública:** tres endpoints nuevos. No cambia ningún contrato existente.
- **Modelo de datos:** no hay base de datos ni migraciones. El estado nuevo vive en la memoria del proceso.
- **Dependencias:** `python-multipart>=0.0.34` como dependencia directa.
- **LLM:** mismo modelo y misma cadena (`claude-haiku-5-5` con respaldo `gemini-3.5-flash-lite`). Cada turno hace dos consultas, una detrás de otra:
  - **Estimación.** El primer turno cuesta lo mismo que una estimación de hoy: unos 3.600 tokens de entrada y 1.400–2.300 de salida, 7–10 s y 0,0011–0,0015 USD (cifras de la Sesión 4). Medido después con la `v4`: unos 4.100 tokens de entrada, porque su system prompt es más largo que el de la `v3`; el coste y la latencia quedaron en ese rango. Cada turno posterior añade a la entrada los turnos anteriores de la ventana; con 6 turnos de tamaño típico, unos 16.000–18.000 tokens de entrada y 0,003 USD.
  - **Extracción.** Una llamada real durante el diseño, con un mensaje de dos frases, dio 1.163 tokens de entrada y 121 de salida en 3,6 s con el principal (unos 0,0002 USD) y 1,1 s con el respaldo. Con el prompt definitivo y una transcripción típica se prevén 3.000–5.000 tokens de entrada y menos de 0,001 USD. Crece con el tamaño del mensaje del usuario.
  - **Precio por tramos.** `claude-haiku-5-5` cuesta 5 veces más por petición cuando el prompt supera los 100.000 tokens: 0,50 y 2,50 USD por millón de tokens en lugar de 0,10 y 0,50 (página oficial de precios, comprobada el 22-12-2026; `pricing.py` ya lo calcula). El presupuesto del historial se fija para que ninguna consulta llegue a ese umbral: el peor caso son unos 81.000 tokens y 0,008 USD de entrada.
  - **Calidad.** Tests sin red de la fusión, el saneado y las plantillas; una prueba `live` con una conversación de tres turnos que comprueba que se mantiene el nombre, que la memoria cambia y que una rectificación retira una tecnología; y una revisión manual. La evaluación con un dataset de casos llega en el directo.
- **Riesgos:**
  - **Estado en el proceso.** Las sesiones se pierden al reiniciar y no se comparten entre procesos: el servicio debe ejecutarse con un solo worker. Lo exige el enunciado en esta fase y queda aislado tras `SessionStore`.
  - **Sin autenticación.** El `session_id` es la única credencial de una sesión. Es un UUID v4 aleatorio, no hay endpoint que liste sesiones y los registros solo muestran sus 8 primeros caracteres.
  - **Prompt injection persistente.** La memoria se reinyecta en el system prompt. Se mitiga con valores de una sola línea, sin `<` ni `>`, con longitud máxima, y con un bloque que los presenta como datos. Sin los guardrails del directo, el riesgo residual es que un texto breve y engañoso quede en la memoria de la propia sesión.
  - **Hechos falsos en la memoria.** El extractor no ve la estimación, así que un supuesto del modelo no puede convertirse en un hecho acordado. La memoria se devuelve en cada respuesta para que el usuario la vea y la corrija.
  - **Coste y latencia.** La entrada crece con el historial y cada turno añade la consulta de extracción (entre 1 y 4 s). La ventana y el presupuesto de caracteres acotan el coste y mantienen cada consulta en el tramo barato del modelo.
- **Rollback:** revertir el merge del cambio. No hay datos que migrar ni variables obligatorias nuevas. Las entradas de caché creadas por las sesiones caducan por TTL, y las claves existentes no cambian.
