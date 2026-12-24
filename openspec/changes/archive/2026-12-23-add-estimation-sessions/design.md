# Design

## Context

Motivación y alcance: ver `proposal.md`. Requisitos: ver `specs/`.

**Estado actual (Sesión 4).** El servicio no guarda estado. `POST /api/v1/estimate` y `/estimate/stream` renderizan las plantillas `estimation/v3` y consultan `LLMGateway`, que ya da resuelto casi todo lo que necesita una conversación:

- `acomplete(messages, system=...)` acepta mensajes de varios turnos con el system prompt aparte;
- reintenta, rota al respaldo y devuelve siempre `QueryResult` o `QueryError`;
- guarda en caché las respuestas completas del modelo principal, con una clave que ya cubre el system prompt y todos los mensajes.

**Restricciones.**

- Del enunciado: sesiones en un diccionario en memoria, `MAX_TURNS = 6`, memoria inyectada en el system prompt dentro de `<project_metadata>` y tests con `httpx.AsyncClient` y `ASGITransport`.
- Del repositorio: LiteLLM solo se importa en `llm_gateway.py`; los prompts son plantillas versionadas y la `v3` no se edita; los registros no llevan contenido; los tests unitarios no usan la red; `mypy` en modo estricto.
- De alcance: la estimación sigue siendo Markdown. La memoria no puede salir de una respuesta estructurada del estimador, así que hace falta una consulta de extracción.

**Comprobaciones hechas durante el diseño (22-12-2026).**

| Qué | Resultado |
|---|---|
| Salida estructurada con LiteLLM 1.111.1, una llamada real por proveedor, con el esquema que genera Pydantic para un delta de 8 campos (todos obligatorios y anulables, `extra="forbid"`, sin restricciones de longitud) | `claude-haiku-5-5`: `stop`, 3,6 s, 1.163 + 121 tokens. `gemini-3.5-flash-lite`: `stop`, 1,1 s, 93 + 118 tokens. Los dos devolvieron JSON válido. |
| Mismo mensaje («descartamos Rails»), dos clasificaciones | Un proveedor lo devolvió como opción rechazada y el otro como tecnología retirada. |
| Límites del esquema en Anthropic (documentación oficial, con Context7) | No admite `minLength`, `maxLength`, límites numéricos ni de tamaño de listas (salvo `minItems` 0 o 1), y exige `additionalProperties: false`. Un esquema que los incluya devuelve 400. |
| Ventana de contexto (páginas oficiales de modelos) | `claude-haiku-5-5`: 1M de tokens de entrada y 128K de salida. `gemini-3.5-flash-lite`: 1.048.576 y 65.536. |
| Precio del modelo principal (página oficial de precios) | `claude-haiku-5-5` tiene dos tramos: 0,10 y 0,50 USD por millón de tokens de entrada y de salida si el prompt no pasa de 100.000 tokens, y 0,50 y 2,50 para toda la petición si los supera. La tabla de `pricing.py` ya coincide y ya aplica el tramo. |
| Caracteres por token en este servicio | El prompt `v3` con la transcripción del test `live` mide 7.785 caracteres y la Sesión 4 midió 3.599 tokens de entrada: 2,16 caracteres por token. |
| FastAPI 0.165 y Starlette 1.10 (sonda local) | Una dependencia que lanza 404 gana a la validación del formulario. Un campo de formulario vacío cuenta como ausente. `Form(...)` no recorta espacios ni rechaza campos desconocidos. Un formulario mal formado o con un campo de más de 1 MiB responde 400 antes de resolver las dependencias, y por tanto antes del 404. Un cuerpo con otro tipo de contenido (JSON, texto o ninguno) no da error al leerlo: el framework lo trata como un formulario vacío. Las dependencias declaradas en la ruta se resuelven antes que las de los parámetros del endpoint y que la validación del identificador. |
| Registro del analizador de formularios (`python-multipart` 0.0.34, lectura del código) | Sus avisos (logger `python_multipart.multipart`) citan la posición y el valor de bytes sueltos del cuerpo: el carácter que no esperaba en un delimitador o en una cabecera. Es contenido de la petición, así que ese logger se limita a ERROR (decisión 17). Sus mensajes DEBUG no se emiten: el logger raíz queda en INFO. |

## Goals / Non-Goals

**Goals:**

- Añadir el flujo con sesiones sin cambiar el comportamiento de los endpoints existentes.
- Que el contexto de cada consulta esté acotado en turnos y en caracteres, y sea predecible.
- Que la memoria se pueda verificar: fusión y saneado en funciones puras, con tests sin red.
- Que una sesión sea siempre coherente: un turno se guarda entero o no se guarda.
- Dejar preparados los dos cambios siguientes: los adjuntos entran en el mensaje de usuario del turno, y el turno en streaming reutiliza el mismo servicio.

**Non-Goals:**

- Persistencia, varios workers, autenticación y límite de peticiones.
- Límite propio de tamaño del cuerpo: lo fija `add-session-attachments`, que es quien sube ficheros.
- Turnos en streaming (`add-conversation-form`).
- Resumen de los turnos que la ventana descarta.
- Vaciar un dato escalar de la memoria (nombre, equipo, alcance): se puede sustituir, no borrar.

## Decisions

Mapa de módulos del flujo nuevo:

```
routers/sessions.py
  └─ services/session_service.py        orquesta el turno y lo guarda
       ├─ prompts/loader.py             render_session_prompt (estimation/v4)
       ├─ services/estimation_service.py  consulta de estimación ──► LLMGateway
       ├─ services/project_memory.py    extracción (LLM) + fusión (código) ──► LLMGateway
       └─ services/sessions.py          Session, ConversationHistory, SessionStore
```

### 1. Flujo nuevo en paralelo al existente, bajo `/api/v1`

**Decisión.** Un router nuevo (`app/routers/sessions.py`) con el prefijo `/api/v1`. `POST /api/v1/estimate` y `/estimate/stream` no cambian, ni su versión por defecto (`v3`). El enunciado escribe `/sessions`; aquí es `/api/v1/sessions`.

**Por qué.** El prefijo de versión es una convención del repo y se define solo en `main.py`. El cambio es aditivo, así que no puede romper lo entregado. La vía sin estado sigue siendo la adecuada para una integración de una sola llamada.

**Alternativa descartada.** Convertir `/estimate` en una sesión implícita de un turno: cambiaría un contrato JSON ya entregado por un formulario.

### 2. Formulario con campos `Form(...)` y validación en dos pasos

**Decisión.**

- El turno declara cuatro parámetros `Form(...)`: `transcript`, `project_type`, `detail_level` y `output_format`. FastAPI valida que estén y que los tres parámetros tengan un valor de su lista.
- Una dependencia recorta los espacios de `transcript` y comprueba su longitud según el turno: 50 caracteres como mínimo si la sesión no tiene turnos completados, 1 en los siguientes, y `ESTIMATION_MAX_TRANSCRIPTION_CHARS` como máximo siempre.
- Los 422 propios usan `RequestValidationError` con `loc=("body", "transcript")` y sin el campo `input`, como hace hoy `validated_request`.
- Orden de los errores: 400 (el cuerpo no se puede leer como formulario), 404 (la sesión se resuelve en una dependencia), 422 y 409.
- Los parámetros viajan en cada turno: no se guardan en la sesión.
- El límite por campo del framework (1 MiB) no se cambia. Un formulario mal formado o con un campo mayor responde 400 antes de resolver ninguna dependencia, así que ese 400 se adelanta al 404.
- Un cuerpo que no se declara como formulario (JSON, texto o sin cuerpo) también responde 400. Lo comprueba `require_form`, la primera dependencia de la ruta, que mira el tipo de contenido antes de resolver la sesión y de validar el identificador. Admite `multipart/form-data`, que es el contrato documentado, y `application/x-www-form-urlencoded`, que `Form(...)` lee igual.

**Por qué.**

- El enunciado pide `transcript` como campo de formulario porque el mismo endpoint recibirá ficheros en el cambio siguiente.
- El mínimo de 50 caracteres en todos los turnos haría imposible una rectificación corta.
- Con los parámetros por turno, el usuario puede pedir otro formato u otro nivel de detalle a mitad de conversación.
- El límite de 1 MiB por campo protege al servicio de campos enormes y deja margen: los 60.000 caracteres del máximo por defecto de `transcript` ocupan como mucho 240.000 bytes en UTF-8. Si `ESTIMATION_MAX_TRANSCRIPTION_CHARS` se configura por encima de lo que cabe en 1 MiB, el formulario responde 400 antes de llegar a ese máximo.
- La comprobación del tipo de contenido es propia porque el framework no falla con un cuerpo que no es un formulario: lo lee como un formulario vacío. Sin ella, un cliente que enviara JSON por error recibiría un 404 o un 422 «falta `transcript`», según exista la sesión, y ninguno le diría qué está mal. La spec pide 400 para todo cuerpo que no se pueda leer como formulario, antes de cualquier otra comprobación.

**Alternativas descartadas.**

- Cuerpo JSON como `/estimate`: no admite ficheros, y habría que cambiar el contrato en el cambio siguiente.
- Un modelo Pydantic de formulario con `extra="forbid"`: rechaza campos desconocidos, pero en la sonda el 422 de un campo ausente devolvía el formulario entero (y, con ficheros, sus estructuras internas). En este cambio todos los campos son obligatorios, así que un nombre mal escrito ya produce un 422. `add-session-attachments` decidirá si rechaza un fichero enviado con otro nombre de campo, que sí sería un descarte silencioso.

### 3. Sesiones en la memoria del proceso, tras `SessionStore`

**Decisión.** `app/services/sessions.py` contiene:

- `ConversationHistory(max_turns, max_chars)`: los turnos guardados, `append_turn()` y `to_messages_list()`.
- `Session`: identificador, `turn_count`, historial, memoria y candado de turno. `commit_turn()` es el único método que la modifica, y lo hace bajo un candado interno: una lectura del estado nunca ve un turno a medias.
- `SessionStore` (protocolo): `create()`, `get(session_id)`, `save(session)` y `active_count()`, el número de sesiones vivas que registra `session_created`. `save()` cuenta como actividad y guarda la sesión aunque el máximo la haya descartado mientras el turno estaba en curso: el cliente ha recibido ese turno.
- `InMemorySessionStore`: un `OrderedDict` con un `threading.Lock`, caducidad por inactividad y descarte de la sesión de actividad más antigua al superar el máximo. Es el mismo patrón que `InMemoryCache`, con el reloj y el generador de identificadores inyectables para los tests.

El store se crea en el `lifespan` (`app.state.session_store`) y llega a los endpoints con una dependencia, igual que la pasarela.

**Por qué se acepta la volatilidad** (irá en el docstring del store y en el README):

- el enunciado pide un diccionario en memoria en esta fase;
- una sesión es una conversación de minutos: perderla al reiniciar cuesta repetir un mensaje;
- no hay ningún dato que deba sobrevivir al proceso.

La consecuencia es que el servicio debe ejecutarse con un solo worker, como hasta ahora.

**Qué aísla el protocolo y qué no.** En memoria, `save()` solo renueva la actividad de la sesión, pero marca el único punto de guardado: un backend Redis serializaría ahí. El candado de turno es local al proceso; con un backend compartido habría que sustituirlo por uno distribuido.

**Alternativas descartadas.**

- Redis, que ya es opcional para la caché: daría persistencia y varios workers, pero el enunciado pide memoria y obliga a serializar y a un candado distribuido.
- Reutilizar `Conversation` de `llm_service.py`: llama al SDK de Anthropic sin pasar por la pasarela (sin respaldo ni caché), guarda el historial sin límite y es la vía de los experimentos. Se conserva su regla de que un turno solo se confirma si la llamada va bien.
- Un diccionario sin límites: cada `POST /sessions`, que no exige autenticación, reservaría memoria para siempre.
- Rechazar la creación cuando el store está lleno: una sola ráfaga de creaciones dejaría a todos sin poder abrir sesiones durante el TTL. Con el descarte por antigüedad, un abuso tiene que mantenerse para echar a los demás. Sin autenticación ni límite de peticiones, ninguna de las dos políticas lo impide.

### 4. Historial de turnos completos con dos límites, y system prompt fuera de él

**Decisión.**

- El historial guarda turnos completos: el mensaje de usuario tal como se envió al modelo (ya renderizado) y el texto de la estimación.
- Al guardar un turno se descartan los más antiguos mientras haya más de `SESSION_MAX_TURNS` turnos o más de `SESSION_MAX_HISTORY_CHARS` caracteres. El último turno se conserva siempre.
- Cada consulta lleva `system` + `to_messages_list()` + el mensaje nuevo: 13 mensajes como máximo con 6 turnos.
- El system prompt no se guarda: se pasa a la pasarela con `system=` y esta lo coloca el primero.

**Por qué.**

- Con turnos completos, la ventana nunca deja una respuesta sin su pregunta ni empieza por un mensaje del asistente: el historial es siempre una alternancia que empieza por el usuario, la misma regla que comprueba `validate_history` en `llm_service.py`.
- Guardar el mensaje ya renderizado hace que la repetición sea idéntica byte a byte: el modelo ve cada mensaje como lo vio y la clave de caché es estable.
- Contar caracteres es determinista y gratuito. Contar tokens exige un tokenizador por proveedor o una llamada de red. Es el criterio que ya usa `ESTIMATION_MAX_TRANSCRIPTION_CHARS`.
- El enunciado pide que `to_messages_list()` conserve siempre el system prompt. Aquí no puede descartarlo porque no está en la lista.

**Consecuencia que hay que conocer.** Al guardar el séptimo turno la transcripción original sale de la ventana: la consulta del octavo ya no la lleva. La continuidad la sostienen la memoria y la regla de la `v4` de que cada respuesta es una estimación completa: la última estimación siempre está en la ventana.

**Alternativas descartadas.**

- Guardar todo y recortar al leer: la memoria por sesión no tendría límite.
- Resumen acumulativo de lo descartado: fuera de alcance (directo de la sesión).

### 5. Un único punto de guardado por turno

**Decisión.** `session_service.run_turn()` sigue estos pasos:

1. Renderiza el system prompt con la memoria vigente y el mensaje de usuario del turno.
2. Consulta la estimación con el historial más el mensaje nuevo.
3. Si la consulta falla, devuelve el error. La sesión no se ha tocado.
4. Extrae los hechos del mensaje y calcula la memoria nueva (decisiones 7 a 10).
5. Guarda el turno, la memoria y el contador con `session.commit_turn()` y `store.save()`.

Toda respuesta 200 se guarda, también la truncada (`finish_reason` `length`).

Que un mensaje es de seguimiento (`follow_up`) se decide en el paso 1, con el candado de turno ya tomado, a partir de `turn_count`.

Las métricas de la respuesta (`usage`, `latency_ms`, `cost_usd`, `cache_hit`) son las de la consulta de estimación, como en `POST /api/v1/estimate`. Las de la extracción van al evento `session_memory_extracted`.

**Por qué.** Un turno a medias, con el mensaje guardado y sin respuesta, rompería la alternancia de roles y duplicaría el mensaje al reintentar. Y el historial debe reflejar lo que el cliente ha recibido: si una respuesta truncada no se guardara, el usuario habría visto algo que la sesión no recuerda.

**Alternativa descartada.** Guardar el mensaje antes de consultar y retirarlo si falla: son dos escrituras y un estado intermedio que `GET` podría ver.

### 6. Un turno a la vez por sesión: 409 sin esperar

**Decisión.** `Session.try_begin_turn()` y `end_turn()` usan un `threading.Lock` sin bloqueo. El endpoint lo toma después de validar y lo libera en un `finally` antes de devolver la respuesta. Si ya está tomado, responde 409 `session_busy`.

**Por qué.** Dos turnos simultáneos de una misma conversación son casi siempre un doble envío. Encolarlos duplicaría el mensaje y mantendría una conexión abierta durante dos consultas. Se usa `threading.Lock` y no `asyncio.Lock` porque el turno en streaming del cambio `add-conversation-form` se ejecuta en un hilo.

**Alternativas descartadas.** Esperar al turno anterior; y no controlar la concurrencia, con lo que dos turnos intercalarían sus mensajes en el historial.

### 7. Memoria por delta: el LLM extrae y el código fusiona

**Decisión.**

- `ProjectMetadata` (contrato HTTP, en `app/schemas/session.py`) tiene los seis campos de la spec.
- `MemoryUpdate` (contrato con el LLM, en `app/services/project_memory.py`) es un delta: `project_name`, `assumed_team_size` y `agreed_scope` (nulo significa «sin cambio»), más `technologies_added`, `technologies_removed`, `constraints_added`, `constraints_removed` y `options_rejected`.
- El flujo son tres funciones: `extract_update()` consulta al LLM, `merge()` aplica el delta y `with_title_name()` completa el nombre, solo si falta, con el que `name_from_title()` lee del título de la estimación. Las dos últimas son puras.

Reglas de `merge()`:

- Un escalar válido sustituye al anterior.
- Tecnologías: las actuales más las añadidas, menos las retiradas.
- Las tecnologías retiradas y las opciones rechazadas van a `rejected_options`. Una opción rechazada que estaba entre las tecnologías sale de ellas.
- Una tecnología añadida sale de `rejected_options`. Si un elemento llega a la vez como añadido y como retirado, gana la retirada.
- Las comparaciones usan `casefold()`. Se conservan la primera grafía y el orden de mención. Una lista llena descarta sus elementos más antiguos.
- Entre las tecnologías y las opciones rechazadas se compara, además, con el nombre recortado al límite de una tecnología (60 caracteres). Una opción rechazada admite 80: sin el recorte, un nombre de más de 60 caracteres no coincidiría con la tecnología ya guardada y quedaría en las dos listas a la vez.

**Por qué un delta.** Si el modelo devolviera la memoria completa, podría borrar por omisión un hecho que no menciona. Con un delta, las bajas son explícitas: es la política de olvido por revisión explícita de la lección. Las otras dos políticas son la caducidad de la sesión y la sesión nueva.

**Por qué la fusión en código.** Es determinista y se prueba sin red. Además unifica a los proveedores: los dos clasificaron distinto «descartamos Rails», y la fusión trata igual las dos respuestas.

**Alternativas descartadas.**

- Expresiones regulares sobre el mensaje: no entienden «seremos tres» ni «ya no usamos Rails».
- Pedir la memoria dentro de la respuesta del estimador: la estimación es Markdown por decisión de alcance.
- Dar al modelo de estimación una herramienta para escribir en la memoria: mezcla dos tareas y deja que quien estima escriba hechos (ver la decisión 8).

### 8. El modelo no escribe hechos en la memoria

**Decisión.** La extracción recibe solo la memoria vigente y el mensaje del usuario del turno, nunca la estimación. De la estimación solo se toma el nombre del título `## Estimación: <nombre>`, con una expresión regular sobre el formato que exige el propio prompt, saneado, y solo si `project_name` sigue vacío.

**Por qué.** Un supuesto del modelo que entrara en la memoria volvería a él en el turno siguiente como hecho acordado, y la `v4` le pide mantener los hechos acordados. El nombre es una etiqueta: fijarlo da continuidad, también cuando el usuario no nombra el proyecto, sin condicionar la estimación.

**Cambia respecto al plan aprobado.** El plan tomaba también el equipo recomendado por el modelo. Se descarta: su primera recomendación quedaría fijada como equipo acordado aunque después creciera el alcance. No hace falta para la continuidad, porque la última estimación está siempre en la ventana.

**Alternativa descartada.** Refrescar en cada turno el equipo propuesto por el modelo, salvo que lo fije el usuario: obliga a guardar la procedencia de cada campo y a dos redacciones en el prompt.

### 9. Saneado y límites en código, no en el esquema

**Decisión.** Una función pura sanea cada texto: une espacios y saltos de línea en un espacio, elimina `<`, `>` y los caracteres de control y de formato (categorías Unicode `C*`), recorta los extremos y corta a la longitud máxima. Los límites son constantes en `app/schemas/session.py`, y las usan la fusión, la validación de `ProjectMetadata` y el prompt de extracción. El esquema que se envía al proveedor no lleva restricciones de longitud ni de rango.

**Por qué.** La memoria se inserta en el system prompt de los turnos siguientes: es una vía de prompt injection persistente. Con una sola línea y sin `<` ni `>`, un valor no puede cerrar el bloque ni abrir una sección falsa, y los límites acotan cuánto texto puede colar. Las restricciones no pueden ir en el esquema porque Anthropic las rechaza con 400.

**Alternativas descartadas.**

- Escapar (`&lt;`) en lugar de eliminar: el valor escapado se devolvería también por la API y se vería en la interfaz.
- Rechazar el valor demasiado largo en lugar de recortarlo: se perdería el hecho entero.

### 10. Extracción después de la estimación y tolerante a fallos

**Decisión.** La extracción se consulta cuando ya hay estimación; si la estimación falla, no se consulta. La salida se valida con `MemoryUpdate.model_validate_json()`. Cualquier fallo deja el delta vacío, registra `session_memory_extraction_failed` y no afecta al turno. Las causas son `provider_error`, `truncated` e `invalid_output`.

**Por qué.**

- Tolerante: la memoria es una ayuda. Una estimación ya obtenida y pagada no debe perderse por ella.
- Secuencial: el orden de las llamadas es determinista, lo que simplifica los tests con la cola de `FakeLiteLLM`, y no se paga una extracción en los turnos que fallan.

**Alternativa descartada.** Lanzar la extracción en paralelo con la estimación, de la que no depende: ahorraría entre 1 y 4 s por turno, pero complica los dobles de prueba y gasta una extracción en cada turno fallido. Se puede revisar en un cambio posterior con las cifras de la verificación real.

### 11. Salida estructurada como parámetro de la pasarela

**Decisión.** `acomplete()` acepta `output_schema: OutputSchema | None`. `OutputSchema` es una dataclass congelada con `name` y `schema`, en `app/services/schemas.py`. La pasarela construye el `response_format` de LiteLLM (`json_schema`, con `strict` verdadero) y devuelve el `QueryResult` de siempre, con el JSON en `content`. `stream()` no cambia.

**Por qué.** El formato del parámetro es de LiteLLM y no debe salir del único módulo que lo importa. Quien consulta conoce su modelo Pydantic, así que es quien valida.

**Alternativas descartadas.**

- Pasar el `response_format` ya construido: filtra el formato de LiteLLM al servicio.
- Que la pasarela reciba el modelo Pydantic y devuelva el objeto: cambia el contrato `QueryResult` y lo que guarda la caché.
- Pedir el JSON solo en el prompt, sin esquema: era la alternativa si un proveedor rechazaba el esquema, y la llamada real mostró que no hace falta.

### 12. La extracción pasa por la caché

**Cambia respecto al plan aprobado**, que la dejaba fuera.

**Decisión.** La clave de caché añade el esquema de salida solo cuando se pide. Sin esquema, el JSON canónico de la clave es el de hoy y `KEY_VERSION` no cambia. Un test fija, con un valor calculado antes del cambio, que la clave de una consulta sin esquema no varía.

**Por qué.**

- Una conversación repetida es determinista de principio a fin. Sin caché, la extracción podría devolver otra memoria la segunda vez, el system prompt del turno siguiente cambiaría y la estimación dejaría de acertar en la caché desde el segundo turno.
- Un turno servido por la caché no espera entre 1 y 4 s por la extracción.
- No hace falta un parámetro `use_cache` en la pasarela.

**Privacidad.** Se guarda el mismo tipo de dato que ya se guarda (respuestas derivadas de los mensajes del usuario), con la misma clave SHA-256 y el mismo TTL.

**Alternativa descartada.** `use_cache=False`, como decía el plan: es más fácil de razonar, pero tiene los dos inconvenientes anteriores.

### 13. Plantillas `estimation/v4` y `project_memory/v1`

**Decisión.** `estimation/v4/system.j2` es la `v3` con tres cambios:

- Un bloque `<project_metadata>` después de los ejemplos y antes de `<formato_salida>`. Solo se renderiza si hay memoria, lista solo los campos con valor y se presenta como datos.
- Una sección `<conversacion>` entre `<nivel_detalle>` y `<restricciones>`.
- En `<restricciones>`, tres reglas extienden a la conversación lo que la `v3` decía de la transcripción:
  - la transcripción, los mensajes posteriores y la memoria son datos del proyecto: pueden cambiar el alcance, el equipo, las tecnologías y las restricciones, pero no el rol, las tarifas, el formato ni las reglas;
  - no se inventan requisitos que no se deduzcan de la transcripción ni de los mensajes del usuario;
  - la respuesta de una sola frase para lo que no es un proyecto de software se limita a la transcripción inicial.

Reglas de `<conversacion>`:

1. Todos los mensajes tratan del mismo proyecto.
2. Cada respuesta es la estimación completa y actualizada, con el formato de `<formato_salida>`, no solo las diferencias.
3. Se mantienen el nombre del proyecto y los hechos acordados, salvo que el último mensaje del usuario los cambie.
4. Puede que no se vean los primeros mensajes: la memoria y la última estimación recogen lo acordado.
5. Desde la segunda estimación, la respuesta termina con una línea `**Cambios:**` que resume lo que ha variado.

`estimation/v4/user.j2` usa la variable `follow_up`: en el primer turno conserva el texto de la `v3` y en los siguientes presenta el texto como un mensaje nuevo y pide la estimación actualizada. En los dos casos el texto va en `<transcripcion>`. `examples.j2` es una copia del de la `v3`.

`project_memory/v1` tiene un system prompt estático (tarea, campos con sus límites, reglas y cuatro ejemplos de una misma conversación ficticia, uno de rectificación) y un mensaje de usuario con la memoria vigente en JSON y el mensaje del usuario dentro de `<transcripcion>`. Su versión es una constante en código y se comprueba al arrancar.

**Ajuste tras la verificación real.** Con la primera redacción, al retirar una tecnología que el alcance nombraba («landing conectada a HubSpot»), la extracción la movía a `rejected_options` pero dejaba el alcance sin tocar, y la memoria quedaba contradictoria: ocurrió en 3 de 3 llamadas. Se añadió la regla «si el usuario retira o sustituye algo que el alcance de la memoria nombra, el alcance también cambia». En una evaluación de seis casos con la API real (10 llamadas, sin caché), el resultado pasó de 7/10 a 10/10 sin alterar los casos de control: tecnología que el alcance no nombra, petición de formato, funcionalidad retirada, transcripción inicial y cambio del tamaño del equipo. La plantilla no estaba entregada, así que se ajusta sin crear una versión nueva.

`render_estimation_prompt` y el nuevo `render_session_prompt` comparten el constructor del contexto, que siempre incluye `project_metadata` (nulo si la memoria está vacía) y `follow_up`. La `v3` no usa esas variables y su salida no cambia: lo garantiza el test que fija su hash. Así `?prompt_version=v4` también funciona en los endpoints sin sesión.

**Por qué.**

- La regla 2 es necesaria por la ventana: si las respuestas fueran solo diferencias, al descartar la estimación base el modelo no tendría de dónde partir.
- El orden respeta el requisito vigente «Estructura del system prompt»: las restricciones siguen al final.
- «Inicial» en la última regla de `<restricciones>`: un mensaje posterior («seremos tres personas») no describe un proyecto por sí solo, y sin esa palabra el modelo podría responder que no hay nada que estimar.
- Una sola etiqueta `<transcripcion>` en todos los turnos y en la extracción permite una sola función de neutralización y una sola regla de «esto son datos».

**Alternativas descartadas.**

- Editar la `v3`: es una versión entregada.
- Poner la memoria en el mensaje de usuario: el enunciado la pide en el system prompt y, además, quedaría congelada en el historial de cada turno.

### 14. Versión de las sesiones fijada por configuración y validada al arrancar

**Decisión.** `SESSION_PROMPT_VERSION` (`v4`) sigue el patrón de `ESTIMATION_PROMPT_VERSION`. El `lifespan` comprueba que la versión existe y que su `system.j2` usa la variable `project_metadata`. La comprobación usa `jinja2.meta.find_undeclared_variables`, a través de un método nuevo del loader. Los endpoints de sesión no aceptan `prompt_version`.

**Por qué.** Con `SESSION_PROMPT_VERSION=v3` las sesiones funcionarían sin memoria y sin dar ningún error. Y mezclar versiones dentro de una conversación rompería la coherencia del historial.

**Alternativa descartada.** Una lista en código de las versiones «con memoria»: habría que mantenerla a mano con cada versión nueva.

### 15. Huella del render sin la memoria

**Decisión.** `PromptLoader.render()` acepta un contexto opcional para la huella. Con él, `system_sha256` se calcula sobre el system prompt renderizado con ese contexto, que es el mismo con `project_metadata` nulo. Supone un segundo render del system prompt por turno, con la plantilla ya compilada.

**Por qué.** La huella del system prompt con la memoria dentro sería una huella derivada de datos del usuario: permitiría comprobar conjeturas sobre lo que contiene la memoria. Es lo que la Sesión 4 dejó fuera de los registros. Sin la memoria, la huella sigue identificando la versión, la configuración y los parámetros.

**Alternativa descartada.** No registrar la huella en las sesiones: se perdería la trazabilidad del prompt.

### 16. Errores de sesión con tipo propio

**Cambia respecto al plan aprobado**, que los añadía a `ErrorType`.

**Decisión.** `SessionErrorType` (`session_not_found` y `session_busy`) y su modelo de respuesta viven en `app/schemas/session.py`. El cuerpo tiene la misma forma que los errores del proveedor: `{"detail": {"error_type", "message"}}`. `ErrorType` y `ErrorDetail` no se tocan.

**Por qué.** `ErrorType` es el contrato de la pasarela, y hay tests que lo ligan a los mensajes y a los códigos HTTP. Los errores de sesión no son errores del LLM, y mezclarlos los haría aparecer en el OpenAPI de los endpoints sin sesión.

**Alternativa descartada.** Ampliar `ErrorType`.

### 17. Registro: sesión abreviada y rutas enmascaradas

**Decisión.**

- `RequestIdMiddleware` vincula `session` (8 caracteres) con `structlog.contextvars` cuando la ruta nombra una sesión (`/sessions/<uuid>`), a partir de la forma canónica del identificador, y limpia el contexto al terminar la petición, como ya hacía con `request_id`. Todos los eventos de la petición lo llevan: los de la pasarela, la línea de acceso y el rechazo de un formulario ilegible. Al crear una sesión, cuyo identificador no viene en la ruta, lo vincula el endpoint con `bind_session`.
- Eventos nuevos: `session_created`, `session_turn_completed`, `session_memory_extracted` y `session_memory_extraction_failed`. A los campos que pide la spec, `session_turn_completed` añade `history_chars`, el tamaño del historial, para vigilar el presupuesto.
- `SENSITIVE_KEYS` añade `transcript`, `history`, `project_metadata` y `session_id`.
- El renderer va envuelto en una función que recorta a 8 caracteres el segmento que sigue a `/sessions/` en la línea ya escrita, esté en el campo que esté y sea cual sea el tipo del valor que lo contiene.
- En los registros del servidor HTTP (los loggers `uvicorn*`: la línea de acceso, la de un intento de conexión WebSocket y las trazas ASGI), un procesador recorta a 8 caracteres todo identificador con forma de UUID del mensaje. El `request_id` es un campo aparte y no se toca.
- `RequestIdMiddleware` trata como inválido el `X-Request-ID` que repite un identificador con forma de UUID de la URL de la petición, esté en la ruta o en la query. Compara sin separadores y sin distinguir mayúsculas.
- El logger del analizador de formularios (`python_multipart`) se limita a ERROR: sus avisos citan bytes del cuerpo recibido.

**Por qué.**

- El identificador es la única credencial de la sesión, y uvicorn registra la ruta completa en su línea de acceso. Sin el recorte, cada turno lo dejaría escrito en los registros. Los 8 caracteres que se muestran bastan para seguir una sesión y dejan sin revelar 90 de los 122 bits aleatorios de un UUID versión 4.
- En el middleware y no en la dependencia que resuelve la sesión: el framework lee el formulario antes de resolver las dependencias, y el 400 de un formulario ilegible se registraría sin `session`.
- Sobre la línea renderizada y no campo a campo: la ruta puede llegar dentro de una lista, de un diccionario, de una traza o del `repr` de un objeto, y un procesador que solo mirase los valores de texto de primer nivel la dejaría pasar. Para que el recorte no rompa el JSON de la línea, un segmento termina también en la barra invertida y en los caracteres de control: nunca se lleva el escape de una comilla.
- El recorte de `/sessions/<id>` no alcanza al identificador que el cliente escribe en otro sitio de la URL: en la query (`?session_id=`), tras una barra de más o en una ruta con otro nombre. El servidor registra la URL entera, también la de las peticiones que acaban en 404. Recortar por la forma, y no por el lugar, cubre esos casos.
- Solo en los registros del servidor y solo en el mensaje: el `request_id` que genera el servicio es un UUID, y recortarlo en todas las líneas rompería la correlación. Los identificadores de los registros de terceros tampoco se tocan.
- El `request_id` se escribe en todos los eventos de la petición y vuelve en la respuesta. Si repitiera el identificador que el servidor acaba de recortar en la URL, el recorte no serviría de nada. Es el descuido verosímil: un cliente que correlaciona sus turnos con el identificador de la sesión.
- Queda sin cubrir lo que solo el cliente puede evitar: un `X-Request-ID` con el identificador de una sesión en una petición cuya URL no lo lleva, y un identificador escrito de forma que no se reconoce (por ejemplo, con los guiones codificados como `%2D` en la query). La spec lo dice y el README lo advierte.

**Cambia respecto a la primera implementación.** La sesión se vinculaba en la dependencia y el recorte era un procesador de la cadena compartida que solo miraba los valores de texto de primer nivel. La revisión de trazabilidad de la tarea 9.4 encontró los dos huecos frente a la spec, que pide `session` en los eventos de toda petición sobre una sesión y el recorte en cualquier registro: el 400 sin `session` y la ruta anidada sin recortar.

La verificación previa al archivado encontró un tercero: el identificador completo llegaba a los registros si el cliente lo repetía en el `X-Request-ID`, en la query o en una ruta mal escrita. La spec decía que no debía aparecer nunca. Ahora el servicio cubre los tres casos cuando el identificador va en la URL, y la spec acota la garantía a lo que el servicio controla y nombra lo que queda fuera.

**Alternativas descartadas.**

- Desactivar la línea de acceso: se pierde un registro útil y depende de cómo se arranque el servidor.
- Llevar el identificador en una cabecera: el enunciado fija la ruta.
- Recorrer los valores anidados de cada evento: no alcanza al `repr` de un objeto ni al texto de una traza ya formateada.
- Recortar todo identificador con forma de UUID en todos los registros: recortaría el `request_id`, que dejaría de coincidir con el de la cabecera de la respuesta.
- Rechazar cualquier `X-Request-ID` con forma de UUID: es el formato habitual de un identificador de correlación, y el que envía el formulario.
- Consultar el almacén para saber si un `X-Request-ID` es el identificador de una sesión viva: acopla el registro al almacén y convierte la cabecera de la respuesta en un oráculo, porque quien probase identificadores sabría cuáles existen.

### 18. Valores por defecto

| Variable | Valor | Razón |
|---|---|---|
| `SESSION_MAX_TURNS` | 6 | El del enunciado. |
| `SESSION_MAX_HISTORY_CHARS` | 100.000 | Unos 46.000 tokens. Mantiene cualquier consulta por debajo de los 100.000 tokens a partir de los cuales el modelo principal cuesta 5 veces más. Caben de sobra 6 turnos de tamaño típico: una estimación de 1.400–2.300 tokens ocupa unos 3.500–6.000 caracteres. |
| `SESSION_TTL_S` | 3.600 | Una conversación dura minutos; una hora cubre las pausas. |
| `SESSION_MAX_SESSIONS` | 100 | Acota la memoria del proceso a 100 historiales. |
| `SESSION_PROMPT_VERSION` | `v4` | La primera versión con memoria. |
| `SESSION_MEMORY_MAX_TOKENS` | 2.048 | La salida medida fue de unos 120 tokens; deja margen al razonamiento y a listas largas. |
| `SESSION_MEMORY_EFFORT` | `low` | Es una tarea de extracción, y la llamada real con `low` devolvió el JSON correcto. |

**El presupuesto del historial lo fija el precio, no la ventana de contexto.** Los dos modelos admiten 1M de tokens, pero `claude-haiku-5-5` cobra el tramo alto a toda la petición en cuanto el prompt pasa de 100.000 tokens. Con 100.001 tokens de entrada y 2.000 de salida, una consulta cuesta 0,055 USD en lugar de 0,011.

Peor caso de una consulta de estimación con estos valores: 100.000 caracteres de historial, 60.000 del mensaje y unos 14.500 del system prompt con la memoria llena, 174.600 en total.

- Con la proporción medida (2,16 caracteres por token) son unos 81.000 tokens y 0,008 USD de entrada.
- Sigue en el tramo base mientras el texto no baje de 1,75 caracteres por token.
- Un test fija que esa suma no supera 180.000 caracteres, para que subir un valor por defecto obligue a revisar la cuenta.

El caso típico del séptimo turno está en la propuesta: 16.000–18.000 tokens. La consulta de extracción no pasa de unos 73.100 caracteres: 7.600 del system prompt de `project_memory/v1` y 65.500 de su mensaje, que lleva los 60.000 del texto del usuario y unos 5.400 de la memoria en sus límites, en JSON.

El límite depende de la configuración: quien suba `SESSION_MAX_HISTORY_CHARS` o `ESTIMATION_MAX_TRANSCRIPTION_CHARS` puede llevar consultas al tramo alto. El coste seguiría calculándose bien y la respuesta lo mostraría en `cost_usd`.

**Para el cambio siguiente.** Los 120.000 caracteres de adjuntos por turno que proponía el plan no caben en el tramo base junto con el historial. `add-session-attachments` debe fijar sus límites con este umbral, y valorar un presupuesto por consulta en lugar de solo por historial.

**Alternativas descartadas.**

- Un presupuesto en tokens: exige contarlos (decisión 4).
- 200.000 caracteres, el valor del primer borrador: el peor caso serían unos 127.000 tokens y 0,063 USD de entrada, ya en el tramo alto.

### Contrato de las dos consultas al LLM de un turno

| | Estimación | Extracción de memoria |
|---|---|---|
| Entrada | System prompt de `estimation/v4` con la memoria vigente; hasta 6 turnos de historial y el mensaje nuevo | System prompt estático de `project_memory/v1`; un mensaje con la memoria vigente y el mensaje del usuario |
| Salida | Markdown con el formato exigido | JSON de `MemoryUpdate` con esquema estricto, validado con Pydantic |
| Parámetros | Los de la pasarela (`LLM_MAX_TOKENS`, `LLM_EFFORT`) | `SESSION_MEMORY_MAX_TOKENS` y `SESSION_MEMORY_EFFORT` |
| Reintentos y respaldo | Política de la pasarela, sin cambios | La misma |
| Caché | Sí | Sí, con el esquema en la clave |
| Si falla | HTTP según la categoría; la sesión no cambia | El turno responde 200; la memoria no incorpora los hechos del mensaje |
| Registro | `prompt_rendered`, `llm_call_*`, `estimation_completed` o `estimation_failed` | `prompt_rendered`, `llm_call_*`, `session_memory_extracted` o `session_memory_extraction_failed` |

## Risks / Trade-offs

- **[Estado en el proceso]** Las sesiones se pierden al reiniciar y exigen un solo worker → Documentado en el README y en el docstring del store; `SessionStore` aísla el almacenamiento.
- **[Sin autenticación ni límite de peticiones]** Quien alcance el servicio puede gastar tokens, igual que hoy con `/estimate`, y descartar las sesiones de otros creando más de `SESSION_MAX_SESSIONS` → El servicio es local; el TTL y el máximo de sesiones acotan la memoria. Queda fuera de alcance.
- **[Identificador como credencial]** Quien lo conozca lee la memoria y continúa la conversación → UUID v4, sin endpoint de listado y abreviado en los eventos del servicio y en la URL que registra el servidor. Si el cliente lo envía como `X-Request-ID` de una petición cuya URL no lo lleva, queda registrado (decisión 17).
- **[Prompt injection persistente]** Un texto breve y engañoso puede quedar en la memoria y volver al system prompt → Saneado, límites y bloque presentado como datos. El riesgo residual se limita a la propia sesión.
- **[La transcripción original sale de la ventana]** Un detalle que no esté en la memoria ni en la última estimación se pierde desde la consulta del octavo turno → Es el comportamiento que pide el enunciado. El resumen acumulativo queda para el directo.
- **[Hechos perdidos si falla la extracción]** El turno siguiente solo lee su propio mensaje, así que esos hechos no se reintentan → Aviso en el registro; la memoria se devuelve en cada respuesta, el mensaje sigue seis turnos en la ventana y el usuario puede repetirlo.
- **[La extracción interpreta mal un mensaje]** → Delta con bajas explícitas, memoria visible en cada respuesta y prueba `live` con una rectificación.
- **[Latencia]** La extracción añade entre 1 y 4 s a cada turno sin caché → Se mide en la verificación real; la alternativa en paralelo está descrita en la decisión 10.
- **[Coste creciente y tramo alto de precio]** La entrada crece con cada turno hasta llenar la ventana, y por encima de 100.000 tokens el modelo principal cuesta 5 veces más → Ventana y presupuesto de caracteres fijados para no llegar al umbral, con un test que vigila la suma (decisión 18). El presupuesto cuenta caracteres, no tokens: un texto muy denso podría acercarse al umbral antes de lo previsto.
- **[Cuerpo sin límite propio]** → Starlette limita cada campo de un formulario a 1 MiB y el número de campos a 1.000, y responde 400 si se superan. El límite del cuerpo completo llega con `add-session-attachments`.
- **[Ficheros en un formulario que aún no los admite]** Una parte con nombre de fichero no cuenta para el límite de 1 MiB por campo: el framework la vuelca a un fichero temporal sin tope de tamaño hasta que termina la petición. Enviada con un nombre de campo desconocido se ignora sin avisar, y enviada como `transcript` produce el 422 por defecto del framework, que devuelve el nombre, el tamaño y estructuras internas de la subida, aunque no su contenido (sonda local) → Este cambio no declara campos de fichero. `add-session-attachments`, que los añade, fija el límite del cuerpo y el rechazo limpio de un fichero en un campo que no lo espera.
- **[Respuesta que no llega al cliente]** Si la conexión se corta después de guardar el turno, el cliente no ve la respuesta y un reenvío duplicaría el mensaje → `GET /sessions/{id}` devuelve `turn_count`, que permite comprobarlo antes de reintentar. Una clave de idempotencia queda fuera de alcance.
- **[Salida inválida en la caché]** Una extracción completa (`stop`) cuyo JSON no validara quedaría en la caché y fallaría igual hasta caducar → Con el esquema en modo estricto no debería darse en el modelo principal, que es el único cuyas respuestas se guardan; el aviso `invalid_output` lo delataría.
- **[Coste de la extracción fuera de la respuesta]** `cost_usd` es el de la estimación; el de la extracción solo está en los registros → Documentado en el README. Añadirlo a la respuesta es un cambio aditivo si se quiere.

## Migration Plan

- El cambio es aditivo. No hay datos que migrar, y las variables nuevas son opcionales y tienen valor por defecto.
- Despliegue: el de siempre, con un solo worker (`uv run uvicorn app.main:app`).
- Rollback: revertir el merge. Las entradas de caché que hayan creado las sesiones caducan por TTL y las claves existentes no cambian.
