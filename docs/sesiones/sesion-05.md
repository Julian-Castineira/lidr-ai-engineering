# Sesión 05 · Funcionalidades avanzadas

## Enunciado resumido

El ejercicio previo al directo («memoria conversacional y contexto enriquecido») hace que el estimador deje de ser transaccional: en lugar de una transcripción y una estimación, una conversación sobre el mismo proyecto, con memoria y con documentos adjuntos.

| Paso | Qué pide |
|---|---|
| 1 y 2. Estado y endpoint de sesión | `ConversationHistory`, `ProjectMetadata` (`project_name`, `assumed_team_size`, `mentioned_technologies`, `agreed_scope`) y `Session`, en un diccionario en la memoria del proceso, con la volatilidad justificada en los docstrings. `POST /sessions` crea una sesión vacía y devuelve su `session_id` |
| 3. Adjuntos | `POST /sessions/{session_id}/estimate` como `multipart/form-data`, con `transcript` y una lista opcional `attachments`. Dos caminos: multimodal directo (A) o extracción local del texto (B) |
| 4. Memoria en el prompt | Bloque `<project_metadata>` en el system prompt, actualizado tras cada respuesta con una heurística o con un extractor LLM |
| 5. Ventana deslizante | `MAX_TURNS = 6` por defecto y configurable; un turno es un par de mensaje y respuesta; se descartan los más antiguos y el system prompt se conserva siempre |
| 6. Cliente | Sesión creada al cargar la página, selector de ficheros, memoria visible y botón «Nueva conversación» |
| 7. Tests | Continuidad (dos turnos actualizan la memoria), adjunto (el contenido de un PDF influye) y ventana (tras 8 turnos, el historial enviado nunca supera el máximo) |

El README debe justificar dos decisiones: el camino de los adjuntos y la forma de extraer la memoria.

Quedan **fuera de alcance**, porque se ven en el directo o solo en el material teórico: resumen acumulativo y anclas, tier dinámico, Actor-Critic-Boss, búsqueda web, function calling y persistencia de la memoria entre reinicios. Tampoco se han hecho la salida JSON estructurada, los guardrails ni la caché semántica del directo de la Sesión 4: la estimación sigue siendo Markdown.

**Plazo:** domingo 20-12-2026. Esta entrega se cierra el 24-12-2026, fuera de plazo.

## Qué se ha hecho

Son tres cambios de OpenSpec, cada uno con su propuesta, specs, diseño y tareas, verificados con `openspec-verify-change` y archivados en `openspec/changes/archive/`.

| Cambio | Qué añade | Dónde |
|---|---|---|
| `add-estimation-sessions` (pasos 1, 2, 4 y 5) | Sesiones en memoria, turno multi-mensaje, memoria del proyecto con extractor LLM y fusión por código, ventana deslizante y prompt `estimation/v4` | `app/routers/sessions.py`, `app/services/sessions.py`, `project_memory.py` y `session_service.py`, `app/schemas/session.py`, `app/prompts/` |
| `add-session-attachments` (paso 3) | Adjuntos PDF y Word con extracción local, límites y presupuesto de texto, y la memoria leyendo también los documentos | `app/services/attachments.py`, bloque `<adjuntos>` de `estimation/v4` |
| `add-conversation-form` (paso 6) | Turno en streaming (SSE) e interfaz conversacional con memoria visible, adjuntos y «Nueva conversación» | `POST …/estimate/stream`, `streamlit_app.py`, `app/ui/` |

Los endpoints sin sesión (`POST /api/v1/estimate` y su variante en streaming) no cambian.

### Sesiones, memoria y ventana

- **Endpoints** bajo `/api/v1`:
  - `POST /sessions` crea la sesión (201, UUID v4);
  - `GET /sessions/{session_id}` devuelve los contadores y la memoria, nunca el texto de la conversación;
  - `POST /sessions/{session_id}/estimate` es el turno: un formulario con `transcript` y los tres parámetros de la Sesión 4, que pueden cambiar de un turno a otro.

  La respuesta es la de `POST /api/v1/estimate` más `session_id`, `turn`, `project_metadata`, `memory_updated` y `attachments`. Una sesión inexistente o caducada es un 404 y dos turnos a la vez en la misma sesión, un 409.
- **Estado** (`app/services/sessions.py`): `ConversationHistory`, `Session` e `InMemorySessionStore`, tras el protocolo `SessionStore`. Las sesiones caducan tras 1 h sin actividad y hay un máximo de 100. Los docstrings y el README explican qué se pierde por vivir en el proceso: desaparecen al reiniciar y obligan a un solo worker.
- **Ventana deslizante:** se conservan turnos completos con dos límites, `SESSION_MAX_TURNS` (6) y `SESSION_MAX_HISTORY_CHARS` (100.000 caracteres). Una consulta lleva como máximo 13 mensajes: 6 pares y el mensaje nuevo. El system prompt no está en el historial: se genera en cada turno con la memoria vigente, así que la ventana no puede descartarlo.
- **Memoria del proyecto** (`project_metadata`): los cuatro campos del enunciado y dos más, `explicit_constraints` y `rejected_options`, que hacen falta para olvidar lo que el usuario rectifica. Se inserta en el system prompt de cada turno y se actualiza después de cada estimación en dos pasos:
  1. una segunda consulta al LLM, con salida estructurada, lee la memoria vigente y el mensaje del usuario y devuelve solo los cambios;
  2. una función pura los valida, los sanea y los fusiona.

  El modelo propone y el código decide, porque ese texto vuelve al system prompt. Si la extracción falla, el turno se responde igual y la memoria no incorpora los hechos de esa consulta.
- **Prompts:** `estimation/v4` (memoria, reglas de conversación y adjuntos) y `project_memory/v1` (extracción). La `v3` entregada no se ha tocado.

### Adjuntos

- **Extracción local** (`app/services/attachments.py`) con `pypdf` y `python-docx`, en un hilo y antes de consultar al modelo. El texto entra en el mensaje del usuario dentro de un bloque `<adjuntos>`, con el contenido escapado y el nombre del fichero saneado.
- **Sin recortes silenciosos:** un documento del que no sale texto, o que no cabe, se rechaza con un 422 que dice por qué. El tipo lo deciden la extensión y la firma del contenido, no el `Content-Type` del cliente.
- **Límites configurables** (`ATTACHMENTS_*`): 3 ficheros, 5 MiB por fichero, 100 páginas, 10 MiB descomprimidos y 10 s de extracción. El texto comparte con el mensaje el presupuesto de 60.000 caracteres.
- **La memoria también lee los documentos**, con una frontera en el código: lo que sale de un adjunto solo puede añadir hechos, nunca retirar ni sustituir los que fijó el usuario.

### Turno en streaming e interfaz

- **`POST /api/v1/sessions/{session_id}/estimate/stream`:** el mismo formulario y el mismo prompt que el turno sin streaming. Emite `delta` por fragmento y termina con `done` (la misma respuesta, con la memoria ya actualizada) o `error`. Los errores HTTP salen antes de abrir el stream. Si el cliente corta durante los fragmentos, se registra `estimation_cancelled`, no se guarda nada y la sesión queda libre; si la estimación ya había terminado, el turno se guarda.
- **Interfaz** (`streamlit_app.py`): una conversación por turnos sobre una sesión que se crea al cargar la página. El formulario lleva el mensaje, el selector de ficheros (PDF y Word) y los tres parámetros; la barra lateral muestra la sesión abreviada, el botón «Nueva conversación», la memoria del proyecto y las métricas del último turno.
- **Coherencia con el servicio:** si un envío no termina (corte, timeout o recarga), la interfaz consulta el estado de la sesión antes de seguir y avisa si el servicio guardó un turno que ella no recibió entero. Con la sesión caducada, conserva la conversación y el mensaje escrito y propone empezar otra.
- **La interfaz sigue siendo un cliente más de la API:** no importa los servicios ni necesita claves. El estado de la conversación vive en `app/ui/conversation.py`, sin Streamlit, y se prueba sin él.

### Tests

| Momento | Tests sin red | Tests `live` (API real, opt-in) |
|---|---|---|
| Al empezar la sesión | 496 | 12 |
| Al terminar la sesión | 1.617 | 32 |

- **Los tres del enunciado** (`tests/unit/test_sessions_endpoint.py`, con `httpx.AsyncClient` sobre la aplicación y el LLM simulado, que captura los mensajes):
  - `test_continuity_second_turn_carries_the_project_memory`;
  - `test_attachment_text_reaches_the_user_message_inside_its_block`;
  - `test_window_never_sends_more_than_max_turns`, con 8 turnos.
- **Por pieza:** almacén (caducidad, máximo y concurrencia), fusión y saneado de la memoria, fallo del extractor, extracción de PDF y Word con cada límite, ficheros construidos para agotar recursos, errores HTTP, streaming con corte real por ASGI, registros sin contenido, cliente (`httpx.MockTransport`) e interfaz (`AppTest`).
- **Sin binarios en el repositorio:** los PDF y los Word de prueba se generan en memoria (`tests/documents.py`).
- **`live`:** conversación de tres turnos con una rectificación, sesión con un PDF y un Word, turno en streaming con un PDF y la evaluación del prompt de extracción (16 casos con resultado esperado).

## Decisiones

### Las dos que pide el enunciado

- **Adjuntos por extracción local (camino B).** Con el multimodal directo, el turno queda atado a un proveedor y el respaldo entre Anthropic y Gemini deja de funcionar en cuanto hay un documento. Con el B, el documento es texto: pasa por la misma pasarela, la misma caché y el mismo presupuesto que el mensaje, y su coste se conoce antes de consultar al modelo. A cambio no lee imágenes ni documentos escaneados, y lo dice: un PDF sin texto se rechaza.
- **Memoria con extractor LLM, no con heurística.** Unas expresiones regulares no entienden «seremos tres» ni «ya no usamos Rails», y la memoria existe para eso. El coste es una segunda consulta por turno (unos 0,0006 USD y entre 1 y 2 s), y una tercera si hay adjuntos. Lo determinista se queda en código: la fusión, el saneado, los límites y el nombre tomado del título de la estimación.

El README las desarrolla en «Sesiones de estimación».

### Desviaciones respecto al enunciado

- **Rutas bajo `/api/v1`** (`/api/v1/sessions…`), por la convención del servicio; el enunciado dice `/sessions`.
- **El estado está en `app/services/sessions.py` y `ProjectMetadata` en `app/schemas/session.py`**, por la estructura por capas: así la interfaz usa el contrato sin importar los servicios.
- **`ProjectMetadata` tiene seis campos**, los cuatro del enunciado y dos más.
- **La ventana tiene además un presupuesto de caracteres.** Sin él, una sesión con adjuntos grandes llevaría el prompt por encima de los 100.000 tokens, a partir de los cuales `claude-haiku-5-5` cobra 5 veces más toda la petición.
- **Los adjuntos van en un bloque `<adjuntos>` con el contenido escapado**, en lugar del separador `--- attachment: … ---` que propone el enunciado: un documento no puede cerrar su bloque ni abrir otro.
- **Prompt `v4`** en una carpeta nueva; una versión entregada no se edita.
- **El mínimo de 50 caracteres solo se exige en el primer turno sin adjuntos**, porque una rectificación («ya no usamos HubSpot») es corta por naturaleza.
- **El turno en streaming** no lo pide el enunciado: se añade para que la interfaz conserve el pintado progresivo de la Sesión 4.
- **Rama `sesion-05`:** el flujo de entregas del repositorio usa `sesion-NN`. La rama `pre-session-05` que pide el checklist se crea sobre el mismo commit entregado.

### Hallazgos técnicos durante la implementación

- **El presupuesto de los adjuntos no podía ser independiente.** El plan inicial les daba 120.000 caracteres propios; con el historial lleno, la consulta siguiente habría pasado al tramo caro. Comparten los 60.000 del mensaje, y un test vigila que el peor caso (unos 81.000 tokens) quede por debajo del umbral.
- **Las reglas del prompt no bastan como frontera.** Un documento escrito por un tercero puede conseguir que el modelo no las siga. En un turno con adjuntos la memoria se extrae en dos consultas: la del mensaje, que es la única que rectifica, y la de los documentos, cuyo resultado solo puede añadir. En la prueba real, el modelo no obedeció la instrucción escrita en el documento; la frontera la cubren los tests sin red, con el LLM simulado obedeciéndola.
- **La evaluación del prompt de extracción detectó una regresión.** Al añadir los adjuntos, un caso sin adjuntos empezó a fallar; se corrigió antes de dar el prompt por bueno. Se ejecuta antes y después de tocarlo.
- **Un `.docx` puede declarar un tamaño y expandirse a otro.** La extracción lo copia entrada a entrada sin descomprimir más de lo que declara. El plazo de extracción es cooperativo, porque un hilo no se puede interrumpir desde fuera: el peor caso medido con ficheros hostiles es de 4,4 s.
- **Streamlit dibuja los bloques de código `mermaid` como diagramas**, y un nodo con imagen hace que el navegador pida una URL sin ningún clic: una vía de exfiltración para un texto que escribe el modelo a partir de documentos ajenos. La interfaz deja sin lenguaje todos los bloques de código y neutraliza las imágenes (`inert_markdown`). Comprobado en el navegador: sin neutralizar, dos peticiones; neutralizado, ninguna.
- **El estado de la conversación está fuera del script de Streamlit**, en un objeto con sus transiciones (abrir, enviar, completar, fallar y resincronizar) como métodos: el script solo pinta y las transiciones se prueban sin Streamlit. `st.form(clear_on_submit=True)` se descartó porque vacía también el mensaje y los adjuntos cuando el servicio rechaza el envío, justo cuando hay que reenviarlos.

### Privacidad y seguridad

- **El identificador de sesión es la única credencial de la sesión** (no hay autenticación): nunca se registra completo, solo sus 8 primeros caracteres, también en la ruta de la línea de acceso.
- **Registros sin contenido:** ni mensajes, ni estimaciones, ni memoria, ni el nombre o el texto de un adjunto (solo recuentos). El logger de `pypdf` queda silenciado, porque sus avisos citan el documento.
- **Texto no confiable en tres sitios:** en el prompt (adjuntos escapados y delimitados), en la memoria (saneada, acotada y escrita solo por código) y en la pantalla (mensaje, memoria y nombres de fichero como texto plano; estimación, avisos y datos de las métricas como Markdown sin HTML, sin imágenes y sin diagramas).
- **Límites conocidos:** un documento puede añadir un hecho falso a un campo vacío de la memoria (se ve en la respuesta del mismo turno y se corrige con un mensaje), y no hay guardrails sobre la entrada ni la salida.

## Cómo probarlo

```bash
uv sync
cp .env.example .env                 # ANTHROPIC_API_KEY (y GEMINI_API_KEY para el respaldo)

# Sin coste
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy app experiments streamlit_app.py

# Con la API real (unos 0,02 USD entre los tres)
uv run pytest -m live tests/live/test_sessions_live.py
uv run pytest -m live tests/live/test_session_attachments_live.py
uv run pytest -m live tests/live/test_session_stream_live.py -s
```

**Conversación (el ejercicio):** dos terminales.

```bash
uv run uvicorn app.main:app                   # el servicio, con un solo worker
uv run streamlit run streamlit_app.py         # la interfaz, en http://localhost:8501
```

1. Escribe «Estima el proyecto descrito en el documento adjunto.», adjunta un PDF o un Word con una propuesta y pulsa «Enviar»: la estimación llega en streaming y la barra lateral muestra la memoria con hechos del documento.
2. Envía «Contad con un equipo de tres personas.» y después «Ya no usamos X: usaremos Y.»: el equipo aparece en la memoria y la tecnología retirada pasa a «Opciones descartadas».
3. Pulsa «Nueva conversación»: sesión nueva y paneles vacíos.
4. Reinicia uvicorn y envía otro mensaje: la interfaz avisa de que la sesión ha caducado y conserva lo escrito.

**Con `curl`:** el README trae la conversación de dos turnos, el turno con adjuntos y el turno en streaming, y `/docs` documenta los cuatro endpoints.

## Verificación

- **Sin red:** 1.617 tests en verde, sin regresiones en los de las sesiones anteriores. `ruff check`, `ruff format --check` y `mypy --strict` sin errores. `openspec validate --specs` en verde.
- **Con la API real (del 22 al 24-12-2026):** cifras con `claude-haiku-5-5`, sin caché.

  | Prueba | Resultado |
  |---|---|
  | `live`, conversación de tres turnos | Estimaciones de 5,1 a 7,7 s y de 0,0012 a 0,0013 USD (4.420 + 1.489, 5.548 + 1.435 y 6.243 + 1.136 tokens); extracciones de 1,3 a 2,0 s y unos 0,0006 USD. La rectificación retira la tecnología y la deja en `rejected_options`. Total: 0,0055 USD |
  | `live`, turno con un PDF y un Word | Extracción local en 63 ms. Estimación: 10,3 s, 4.589 + 2.405 tokens, 0,0017 USD; las dos extracciones de la memoria, 0,0006 y 0,0007 USD. El turno siguiente, sin adjuntos, sigue usando los datos de los documentos. Total del test: 0,0086 USD |
  | `live`, evaluación de `project_memory/v1` | 16 de 16 casos, 0,0098 USD |
  | `live`, turno en streaming con un PDF | Primer fragmento a los 4,6 s y respuesta completa a los 10,7 s, en 113 fragmentos; `done` trae en la memoria un hecho que solo consta en el PDF. Total del test: 0,0044 USD |
  | Dos turnos a la vez en la misma sesión | 409 para el segundo y 200 para el primero, con un solo turno guardado |
  | Conversación repetida en otra sesión | Las cuatro consultas desde la caché: 0 USD |
  | Interfaz en el navegador, tres turnos con un PDF | Pintado progresivo; memoria con los hechos del documento, «3 personas» tras el segundo turno y la tecnología retirada en «Opciones descartadas» tras el tercero. 0,0014, 0,0018 y 0,0015 USD por estimación |
  | «Nueva conversación» y reinicio del servicio | Sesión nueva y paneles vacíos; tras el reinicio, aviso de sesión caducada con la conversación y el mensaje conservados |
  | `curl -N` cortado a los 6 s | 106 fragmentos recibidos, `estimation_cancelled` en el registro, `turn_count` sin cambios y el turno siguiente aceptado |
  | Registros de las pruebas manuales | Ningún mensaje, texto de documento, estimación ni identificador completo |

  Un turno cuesta unos 0,002 USD contando la extracción de la memoria, y unos 0,0025 USD con un adjunto. Los precios de `app/services/pricing.py` se comprobaron de nuevo en la documentación oficial el 24-12-2026.
- **Verificación de OpenSpec:** los tres cambios pasaron `openspec-verify-change` sin hallazgos críticos abiertos. En los dos primeros, dos revisiones independientes cotejaron cada escenario de las specs con su test; las divergencias que encontraron (cinco en el primero, con el código corregido y un test que fallaba antes) se resolvieron antes de archivar. En el tercero, una revisión independiente cotejó sus 70 escenarios con el cuerpo de sus tests sin encontrar ninguno sin cubrir; sus dos avisos (un nombre de variable mal citado en la documentación y ficheros aún sin commitear) y seis de sus siete sugerencias se aplicaron, entre ellas pasar por el filtro de Markdown los datos del panel de métricas, y la séptima quedó justificada.

### Checklist del ejercicio

Criterios de «hecho»:

- [x] `POST /sessions` crea una sesión y devuelve un `session_id` (en `/api/v1/sessions`).
- [x] `POST /sessions/{session_id}/estimate` acepta la transcripción y adjuntos opcionales, y la respuesta respeta el schema Pydantic existente (lo amplía con los campos de la sesión).
- [x] Tras varios turnos, el LLM mantiene la coherencia con el proyecto en curso (prueba `live` de tres turnos: no olvida su nombre).
- [x] La `project_metadata` se actualiza visiblemente entre turnos (en la respuesta, en `GET /api/v1/sessions/{session_id}` y en la barra lateral).
- [x] El historial respeta el límite de la ventana deslizante.
- [x] Los tests del paso 7 pasan en local.

Entregables:

- [x] Rama con todos los cambios (`sesion-05`, y `pre-session-05` en el mismo commit).
- [x] README con cómo se levanta, cómo se ejecutan los tests, qué camino de adjuntos se ha elegido y por qué, y cómo se extrae la `project_metadata`.
- [ ] (Opcional) Captura o GIF con una conversación de tres turnos y el panel de memoria visible.
- [ ] Enlace de la rama enviado a Santiago (lo envía el autor; el plazo para entrar en la revisión grupal ya ha pasado).
