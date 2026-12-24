# Proposal

## Why

Las sesiones de estimación (cambios `add-estimation-sessions` y `add-session-attachments`) solo se pueden usar con `curl` o con Swagger. La interfaz sigue siendo el formulario de la Sesión 4: una transcripción, una estimación, sin conversación, sin memoria y sin adjuntos. Quien estima con el cliente delante (la persona de la consultora que usa la herramienta, y el profesor que la evalúa) no puede iterar la estimación en el navegador, que es lo que pide el paso 6 del ejercicio de la Sesión 5.

Además, el turno de una sesión responde de una vez: en las pruebas reales del cambio anterior, entre 5 y 11 s de estimación más 1,2 a 3 s de actualización de la memoria, sin nada en pantalla mientras tanto. El endpoint sin sesión ya resolvió esto con streaming en la Sesión 4.

El objetivo es que una persona pueda mantener en el navegador una conversación de estimación sobre un proyecto: enviar la transcripción, adjuntar documentos, ver la respuesta a medida que se genera, rectificar y ver qué recuerda el servicio.

## What Changes

**Servicio**

- Endpoint nuevo `POST /api/v1/sessions/{session_id}/estimate/stream`, con Server-Sent Events. Mismo formulario `multipart/form-data`, misma validación y mismo orden de comprobaciones que el turno actual, que no cambia.
  - Eventos: `delta` por fragmento de texto y un único evento final, `done` o `error`.
  - `done` lleva el mismo cuerpo que la respuesta 200 del turno actual (`SessionEstimationResponse`), y se emite después de actualizar la memoria y guardar el turno.
  - Lo que hoy es un 400, 404, 409, 413 o 422 lo sigue siendo, antes de abrir el stream. Un fallo o una negativa del LLM termina el stream con `error` y deja la sesión como estaba.
- Corte del cliente: si llega antes de que termine la estimación, se abandona la llamada al proveedor, no se guarda nada, se registra `estimation_cancelled` y la sesión queda libre. Si llega con la estimación ya completa, el turno se guarda igual, como en el endpoint sin streaming.
- Los dos endpoints de turno comparten la reserva de la sesión («un turno a la vez»), que se libera antes de emitir `done`.

**Interfaz**

- `streamlit_app.py` pasa de formulario de una sola estimación a conversación por turnos:
  - crea una sesión al abrirse y la reutiliza; «Nueva conversación» crea otra;
  - muestra los mensajes del usuario (con el nombre de sus adjuntos) y las estimaciones, en orden;
  - formulario con el mensaje, un control para adjuntar PDF y Word y los tres selectores de siempre;
  - panel lateral con la memoria del proyecto, las métricas del último turno y el identificador de la sesión abreviado.
- **BREAKING (solo para la interfaz):** el formulario deja de llamar a `POST /api/v1/estimate/stream`. Ese endpoint y `POST /api/v1/estimate` siguen en la API, sin cambios.
- Cliente de la interfaz (`app/ui/estimation_client.py`): creación y consulta de sesiones y envío del turno en streaming como formulario con ficheros. Traduce los fallos nuevos: sesión caducada (404), sesión ocupada (409), envío demasiado grande (413) y adjunto rechazado, que nombra por su fichero.
- Presentación segura: el Markdown de la estimación se muestra sin cargar las imágenes que referencie. Con adjuntos de terceros, una estimación puede traer una imagen cuya URL saque datos de la conversación al cargarse.
- Tras un envío que no termina con `done`, la interfaz consulta el estado de la sesión y avisa si el servicio guardó un turno que ella no recibió entero.

**Sin cambios**

- Sin variables de entorno nuevas y sin dependencias nuevas: `anyio` ya es dependencia directa, y Starlette, que llega con FastAPI, ya se importa en `app/`.
- Sin cambios en los prompts (`estimation/v4`, `project_memory/v1`), en los modelos ni en el modelo de datos de las sesiones.

### Fuera de alcance

- Conservar la conversación al recargar la página: el estado vive en la sesión de Streamlit, y una recarga empieza una conversación nueva.
- Editar o borrar turnos, y borrar sesiones: la sesión abandonada caduca por inactividad (`SESSION_TTL_S`).
- Lanzar en paralelo las dos extracciones de la memoria de un turno con adjuntos, y guardar la procedencia de cada hecho de la memoria (sugerencias del cambio anterior).
- Autenticación, salida estructurada, guardrails, caché semántica y persistencia de las sesiones.
- El cierre de la Sesión 05 (memoria de la entrega, versión 0.5.0, PR, tag y fusión), que va después de archivar este cambio.

## Capabilities

### New Capabilities

Ninguna.

### Modified Capabilities

- `estimation-sessions`: turno en streaming, con sus eventos, sus errores y el corte del cliente; la regla de un turno a la vez y la documentación de los endpoints pasan a cubrir los dos endpoints de turno.
- `estimation-form`: la interfaz pasa de una estimación suelta a una conversación con sesión, adjuntos, memoria visible y fallos nuevos, y deja de cargar las imágenes del Markdown.

## Impact

**Código**

| Capa | Fichero | Cambio |
|---|---|---|
| Servicio | `app/services/session_service.py`, `app/services/estimation_service.py` | El turno se parte en fases (preparar, completar) para que el streaming reutilice el único punto de guardado; turno en streaming |
| Router | `app/routers/sessions.py` | Dependencia de reserva del turno, endpoint SSE y su documentación |
| Interfaz | `app/ui/estimation_client.py` | Sesiones, turno en streaming con ficheros y fallos nuevos; desaparece `stream_estimate` |
| Interfaz | `app/ui/markdown.py` (nuevo) | Neutraliza las imágenes del Markdown y deja sin lenguaje sus bloques de código |
| Interfaz | `app/ui/conversation.py` (nuevo) | Estado de la conversación y sus transiciones, sin Streamlit |
| Interfaz | `streamlit_app.py` | Conversación por turnos |
| Tests | `tests/unit/test_session_stream_endpoint.py` (nuevo), `tests/unit/ui/test_markdown.py` (nuevo), `tests/unit/ui/test_conversation.py` (nuevo), `tests/live/test_session_stream_live.py` (nuevo) | |
| Tests | `tests/sse.py` (nuevo), `tests/http_forms.py` (nuevo) | Lectura de eventos SSE y de formularios multipart, compartida por los tests |
| Tests | `tests/unit/test_session_service.py`, `tests/unit/ui/test_estimation_client.py`, `tests/unit/test_streamlit_app.py`, `tests/session_api.py` | |
| Documentación | `README.md`, `CLAUDE.md`, `openspec/config.yaml`, `Purpose` de `openspec/specs/estimation-form/spec.md` | En `.env.example` solo cambia el comentario de `ESTIMATION_API_TIMEOUT_S`; no hay variables nuevas |

**Contratos**

- Nuevo: `POST /api/v1/sessions/{session_id}/estimate/stream` (`text/event-stream`).
- Sin cambios: `POST /api/v1/sessions`, `GET /api/v1/sessions/{session_id}`, `POST /api/v1/sessions/{session_id}/estimate`, `POST /api/v1/estimate` y `POST /api/v1/estimate/stream`.
- Modelo de datos y migraciones: ninguno. Las sesiones siguen en la memoria del proceso, con un solo worker.

**Riesgos y rollback**

- El cambio en la API es aditivo: quitar el endpoint nuevo no afecta a los demás.
- La interfaz se revierte con `streamlit_app.py` y `app/ui/`, que no comparten estado con el servicio. No hay datos persistidos que migrar ni que deshacer.
- La interfaz puede quedar desfasada respecto al servicio si un turno se guarda y su respuesta no llega; lo cubre la consulta del estado tras un envío incompleto (ver `design.md`).
- Riesgo que queda: un enlace del Markdown de una estimación sigue siendo un enlace; solo se neutralizan las imágenes, que se cargan sin intervención del usuario.

**LLM: modelo, coste, latencia y evaluación**

- Modelos y prompts: los mismos. `anthropic/claude-haiku-5-5` con respaldo `gemini/gemini-3.5-flash-lite`; `estimation/v4` y `project_memory/v1`. El turno en streaming hace las mismas consultas que el turno actual, con la misma clave de caché.
- Coste por turno, sin cambios (medido en el cambio anterior): entre 0,0012 y 0,0022 USD la estimación y unos 0,0006 USD cada extracción de memoria (una, o dos con adjuntos).
- Latencia: la estimación completa sigue tardando entre 5 y 11 s; lo que cambia es que el texto empieza a verse con el primer fragmento. `done` llega cuando termina la memoria: entre 1,2 y 3 s después del último fragmento, según lo medido. El tiempo hasta el primer fragmento de un turno de sesión no está medido: se anota en la verificación.
- Evaluación: no cambia ningún prompt ni ningún modelo, así que no hay que repetir la evaluación de `project_memory/v1`. Tests sin red con el LLM simulado para todo el comportamiento, una prueba real del turno en streaming (dos turnos, uno con adjunto) y una comprobación manual de la interfaz.
- Gasto real previsto: menos de 0,03 USD en total, y solo con tu aprobación. El cambio anterior gastó 0,081 USD frente a los 0,08 aprobados.
