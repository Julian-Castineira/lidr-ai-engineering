# estimation-sessions Specification

## Purpose

Mantiene conversaciones de estimación sobre un mismo proyecto: crea sesiones en la memoria del proceso, encadena los turnos de cada una con un historial acotado por una ventana deslizante y expone el estado de la sesión sin el contenido de los mensajes.

## Requirements

### Requirement: Creación de sesiones
El servicio SHALL exponer `POST /api/v1/sessions`, sin cuerpo, que crea una sesión vacía y responde 201 con su estado: `session_id` (UUID versión 4 generado por el servidor), `turn_count` 0, `history_turns` 0, `max_turns` y un `project_metadata` vacío. No consulta al LLM.

#### Scenario: Sesión nueva
- **WHEN** se envía `POST /api/v1/sessions`
- **THEN** la respuesta es 201 con un `session_id` que es un UUID versión 4, `turn_count` 0, `history_turns` 0, `max_turns` igual a `SESSION_MAX_TURNS` y un `project_metadata` sin datos
- **AND** no se realiza ninguna llamada al LLM

#### Scenario: Identificadores distintos
- **WHEN** se crean dos sesiones seguidas
- **THEN** sus `session_id` son distintos

### Requirement: Estado de una sesión
El servicio SHALL exponer `GET /api/v1/sessions/{session_id}`, que responde 200 con `session_id`, `turn_count` (turnos completados desde que se creó), `history_turns` (turnos que conserva el historial), `max_turns` y `project_metadata`. La respuesta MUST NOT incluir el texto de los mensajes ni de las estimaciones.

#### Scenario: Estado tras dos turnos
- **GIVEN** una sesión con dos turnos completados
- **WHEN** se consulta `GET /api/v1/sessions/{session_id}`
- **THEN** la respuesta es 200 con `turn_count` 2, `history_turns` 2 y la memoria del proyecto vigente
- **AND** el cuerpo no contiene el texto de los mensajes ni de las estimaciones

#### Scenario: Identificador mal formado
- **WHEN** se consulta `GET /api/v1/sessions/no-es-un-uuid`
- **THEN** la respuesta es 422

### Requirement: Sesión inexistente o caducada
Toda petición sobre una sesión que no existe o que ha caducado SHALL responder 404 con el cuerpo `{"detail": {"error_type": "session_not_found", "message"}}`, idéntico en los dos casos, sin consultar al LLM. El 404 tiene prioridad sobre la validación de los campos del formulario y de los adjuntos, que no se analizan; solo se le adelantan el 413 de un cuerpo demasiado grande y el 400 de un formulario que el servidor no puede leer.

#### Scenario: Estado de una sesión inexistente
- **WHEN** se consulta el estado con un UUID que no corresponde a ninguna sesión
- **THEN** la respuesta es 404 con `error_type` `session_not_found`

#### Scenario: Turno sobre una sesión inexistente
- **WHEN** se envía un turno válido a un UUID que no corresponde a ninguna sesión
- **THEN** la respuesta es 404 con `error_type` `session_not_found` y no se realiza ninguna llamada al LLM

#### Scenario: Sesión inexistente con formulario inválido
- **WHEN** se envía a un UUID desconocido un turno sin `transcript`
- **THEN** la respuesta es 404, no 422

#### Scenario: Misma respuesta para caducada e inexistente
- **GIVEN** una sesión caducada y un UUID que nunca ha existido
- **WHEN** se consulta el estado de cada una
- **THEN** las dos respuestas tienen el mismo código y el mismo cuerpo

#### Scenario: Sesión inexistente con un adjunto no válido
- **WHEN** se envía a un UUID desconocido un turno con un fichero llamado `notas.txt` en `attachments`, o con un fichero en el campo `transcript`
- **THEN** la respuesta es 404, no 422

### Requirement: Caducidad y máximo de sesiones
Una sesión SHALL caducar a los `SESSION_TTL_S` segundos (3.600 por defecto) de su última actividad. Crearla, consultar su estado y enviarle un turno cuentan como actividad. El servicio SHALL conservar como máximo `SESSION_MAX_SESSIONS` sesiones (100 por defecto): al crear una más, descarta la de actividad más antigua.

#### Scenario: Sesión caducada
- **GIVEN** una sesión sin actividad durante más de `SESSION_TTL_S` segundos
- **WHEN** se le envía un turno
- **THEN** la respuesta es 404 con `error_type` `session_not_found`

#### Scenario: La actividad renueva la caducidad
- **GIVEN** `SESSION_TTL_S` 3.600 y una sesión cuyo estado se consultó 3.000 segundos después de crearla
- **WHEN** se consulta de nuevo 6.000 segundos después de crearla
- **THEN** la respuesta es 200

#### Scenario: Máximo de sesiones
- **GIVEN** `SESSION_MAX_SESSIONS` 2 y dos sesiones, A creada antes que B y sin actividad posterior
- **WHEN** se crea una tercera sesión
- **THEN** A responde 404 y B y la nueva siguen disponibles

#### Scenario: Valores inválidos
- **WHEN** `SESSION_TTL_S`, `SESSION_MAX_SESSIONS`, `SESSION_MAX_TURNS` o `SESSION_MAX_HISTORY_CHARS` es menor que 1
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Turno de estimación en una sesión
El servicio SHALL exponer `POST /api/v1/sessions/{session_id}/estimate`, que acepta un formulario `multipart/form-data` con `transcript`, `project_type`, `detail_level`, `output_format` y, de forma opcional, ficheros en `attachments`. Compone el prompt con la versión de plantillas de las sesiones y la memoria vigente, consulta al LLM con el historial de la sesión seguido del mensaje nuevo, que incluye el texto de los adjuntos, y responde 200 con la estimación.

#### Scenario: Primer turno
- **GIVEN** una sesión recién creada y un LLM que responde con una estimación en Markdown
- **WHEN** se envía un turno con una transcripción válida, `project_type` `web_saas`, `detail_level` `medium` y `output_format` `line_items`
- **THEN** la respuesta es 200, `estimation` contiene el texto devuelto por el LLM y `turn` es 1
- **AND** la consulta de estimación lleva un system prompt y un único mensaje de usuario con la transcripción

#### Scenario: Segundo turno con historial
- **GIVEN** una sesión con un turno completado
- **WHEN** se envía un segundo turno con el mensaje «Seremos tres personas»
- **THEN** la consulta de estimación lleva, en este orden, el system prompt, el mensaje de usuario del primer turno tal como se envió, la estimación del primer turno y el mensaje nuevo
- **AND** la respuesta tiene `turn` 2

#### Scenario: Parámetros por turno
- **GIVEN** una sesión con un turno completado con `output_format` `line_items`
- **WHEN** se envía otro turno con `output_format` `narrative`
- **THEN** el system prompt de ese turno exige el formato narrativo

#### Scenario: Turno con un adjunto
- **GIVEN** una sesión recién creada y un LLM que responde con una estimación en Markdown
- **WHEN** se envía un turno con una transcripción válida, los tres parámetros y un PDF en `attachments`
- **THEN** la respuesta es 200 y `turn` es 1
- **AND** la consulta de estimación lleva un system prompt y un único mensaje de usuario con el texto del PDF y la transcripción

### Requirement: Contrato de la respuesta de un turno
La respuesta 200 de un turno SHALL contener los campos de la respuesta de `POST /api/v1/estimate` (`estimation`, `model`, `provider`, `fallback_used`, `cache_hit`, `prompt_version`, `usage`, `finish_reason`, `latency_ms`, `cost_usd` y `created_at`), referidos a la consulta de estimación, más `session_id`, `turn` (número del turno, desde 1), `project_metadata` (la memoria tras el turno) y `memory_updated` (si la memoria ha cambiado en este turno).

#### Scenario: Campos del turno
- **GIVEN** un LLM que informa 4.000 tokens de entrada y 1.000 de salida con el modelo `claude-haiku-5-5` en la estimación
- **WHEN** se completa el primer turno de una sesión
- **THEN** la respuesta incluye el `session_id` de la sesión, `turn` 1, `prompt_version` `v4`, `usage.total_tokens` 5.000, `cost_usd` 0,0009, `project_metadata` y `memory_updated`

#### Scenario: Turno repetido servido por la caché
- **GIVEN** dos sesiones nuevas y un primer turno ya completado en la primera
- **WHEN** se envía a la segunda el mismo mensaje con los mismos parámetros
- **THEN** la respuesta tiene la misma `estimation`, `cache_hit` verdadero y `cost_usd` 0, y no se realiza ninguna llamada al LLM

#### Scenario: Estimación servida por el respaldo
- **GIVEN** un proveedor principal que responde 529 y un respaldo que responde con una estimación
- **WHEN** se completa un turno
- **THEN** la respuesta es 200 con `provider` `gemini` y `fallback_used` verdadero

### Requirement: Validación del turno
El servicio MUST rechazar con 422, sin consultar al LLM y sin modificar la sesión, un formulario al que le falte un campo obligatorio, con un valor de parámetro fuera de su lista o con un `transcript` fuera de límites. Sin contar los espacios de los extremos, `transcript` necesita al menos 50 caracteres en el primer turno, salvo que lleve adjuntos, y al menos 1 en cualquier otro caso, y en ningún turno puede superar `ESTIMATION_MAX_TRANSCRIPTION_CHARS`.

#### Scenario: Primer mensaje demasiado corto
- **GIVEN** una sesión sin turnos completados
- **WHEN** se envía un `transcript` de 49 caracteres
- **THEN** la respuesta es 422, nombra `transcript` y el mínimo de 50 caracteres, y no se realiza ninguna llamada al LLM
- **AND** la sesión sigue con `turn_count` 0

#### Scenario: Mensaje corto en un turno posterior
- **GIVEN** una sesión con un turno completado
- **WHEN** se envía el `transcript` «Ya no usamos Rails»
- **THEN** la respuesta es 200

#### Scenario: Mensaje vacío
- **GIVEN** una sesión con un turno completado
- **WHEN** se envía un `transcript` vacío o formado solo por espacios
- **THEN** la respuesta es 422 y no se realiza ninguna llamada al LLM

#### Scenario: Mensaje demasiado largo
- **GIVEN** un máximo configurado de 60.000 caracteres
- **WHEN** se envía en cualquier turno un `transcript` de 60.001 caracteres
- **THEN** la respuesta es 422 y no se realiza ninguna llamada al LLM

#### Scenario: Campo ausente o valor fuera de la lista
- **WHEN** se envía un turno sin `detail_level`, o con `output_format` `pdf`
- **THEN** la respuesta es 422, nombra el campo y, en el segundo caso, los valores admitidos, y no se realiza ninguna llamada al LLM

#### Scenario: Entrada no devuelta
- **WHEN** se rechaza un turno por la longitud de `transcript`
- **THEN** el cuerpo del 422 no contiene el texto enviado

#### Scenario: Primer mensaje corto con un adjunto
- **GIVEN** una sesión sin turnos completados
- **WHEN** se envía el `transcript` «Estima este proyecto» con un PDF válido en `attachments`
- **THEN** la respuesta es 200

#### Scenario: Mensaje vacío con un adjunto
- **GIVEN** una sesión sin turnos completados
- **WHEN** se envía un `transcript` vacío con un PDF válido en `attachments`
- **THEN** la respuesta es 422, nombra `transcript` y no se realiza ninguna llamada al LLM

#### Scenario: Primer mensaje corto con el campo de adjuntos vacío
- **GIVEN** una sesión sin turnos completados
- **WHEN** se envía un `transcript` de 49 caracteres y el campo `attachments` con un valor de texto vacío
- **THEN** la respuesta es 422 y nombra `transcript` y el mínimo de 50 caracteres

### Requirement: Formulario ilegible o campo demasiado grande
Un turno cuyo cuerpo no se puede leer como formulario, o que lleva un campo de texto de más de 1 MiB (el máximo por campo del servidor HTTP, que no se aplica a los ficheros), SHALL responder 400 antes de cualquier otra comprobación salvo la del tamaño máximo del cuerpo, incluida la de existencia de la sesión, sin consultar al LLM y sin modificar ninguna sesión. El cuerpo del 400 MUST NOT contener el texto enviado.

#### Scenario: Campo de más de 1 MiB
- **GIVEN** una sesión con un turno completado
- **WHEN** se le envía un `transcript` de más de 1 MiB
- **THEN** la respuesta es 400 y su cuerpo no contiene el texto enviado
- **AND** no se realiza ninguna llamada al LLM y la sesión conserva `turn_count` 1

#### Scenario: Cuerpo mal formado
- **WHEN** se envía un turno con la cabecera `multipart/form-data` y un cuerpo que no es un formulario multipart
- **THEN** la respuesta es 400 y no se realiza ninguna llamada al LLM

#### Scenario: Antes que la sesión inexistente
- **WHEN** se envía a un UUID desconocido un `transcript` de más de 1 MiB
- **THEN** la respuesta es 400, no 404

#### Scenario: Cuerpo que no es un formulario
- **GIVEN** una sesión con un turno completado
- **WHEN** se le envía un turno con un cuerpo JSON, con un cuerpo de texto o sin cuerpo
- **THEN** la respuesta es 400 y su cuerpo no contiene el texto enviado
- **AND** no se realiza ninguna llamada al LLM y la sesión conserva `turn_count` 1

#### Scenario: Cuerpo que no es un formulario antes que cualquier otra comprobación
- **WHEN** se envía un turno con un cuerpo JSON a un UUID desconocido o a un identificador mal formado
- **THEN** la respuesta es 400, no 404 ni 422

#### Scenario: Cuerpo que no es un formulario y no declara su tamaño
- **WHEN** se envía un cuerpo JSON de más de 32 MiB sin cabecera `Content-Length`
- **THEN** la respuesta es 400, no 413

### Requirement: Ventana deslizante del historial
El historial de una sesión SHALL conservar como máximo los `SESSION_MAX_TURNS` turnos completados más recientes (6 por defecto), cada uno con su mensaje de usuario y su estimación. Cada consulta de estimación lleva el system prompt, esos turnos en orden y el mensaje nuevo, de modo que nunca lleva más de `SESSION_MAX_TURNS` turnos anteriores. El system prompt no forma parte del historial: se genera en cada turno y la ventana no puede descartarlo.

#### Scenario: Ventana llena
- **GIVEN** `SESSION_MAX_TURNS` 6 y una sesión con 8 turnos completados
- **WHEN** se envía el noveno turno
- **THEN** la consulta de estimación lleva el system prompt, los 12 mensajes de los turnos 3 a 8 y el mensaje nuevo
- **AND** no lleva los mensajes de los turnos 1 y 2

#### Scenario: Contadores tras superar la ventana
- **GIVEN** `SESSION_MAX_TURNS` 6
- **WHEN** se completan 8 turnos en una sesión
- **THEN** su estado informa `turn_count` 8, `history_turns` 6 y `max_turns` 6

#### Scenario: El system prompt siempre se envía
- **GIVEN** una sesión que ya ha descartado turnos de su historial
- **WHEN** se envía un turno
- **THEN** el primer mensaje de la consulta de estimación es el system prompt de ese turno

### Requirement: Presupuesto de tamaño del historial
El historial SHALL ocupar como máximo `SESSION_MAX_HISTORY_CHARS` caracteres (100.000 por defecto), sumando los mensajes de usuario y las estimaciones que conserva. Al superarlo, se descartan primero los turnos más antiguos. El turno más reciente se conserva siempre, aunque él solo supere el presupuesto.

#### Scenario: Turnos largos
- **GIVEN** `SESSION_MAX_HISTORY_CHARS` 1.000 y una sesión con dos turnos completados de 400 caracteres cada uno
- **WHEN** se completa un tercer turno de 400 caracteres
- **THEN** el historial conserva los dos turnos más recientes y `history_turns` es 2

#### Scenario: Un turno mayor que el presupuesto
- **GIVEN** `SESSION_MAX_HISTORY_CHARS` 1.000 y una sesión con un turno completado
- **WHEN** se completa un turno de 1.500 caracteres
- **THEN** el historial conserva solo ese turno

### Requirement: Turno atómico
Un turno SHALL modificar la sesión solo si se obtiene la estimación: entonces guarda el mensaje y la estimación en el historial, actualiza la memoria e incrementa `turn_count`. Si el LLM falla o declina la petición, la sesión MUST quedar exactamente como estaba, y el error se traduce a HTTP con los mismos códigos y el mismo cuerpo que en `POST /api/v1/estimate`.

#### Scenario: Fallo del proveedor
- **GIVEN** una sesión con un turno completado y un LLM cuyos proveedores fallan todos
- **WHEN** se envía un segundo turno
- **THEN** la respuesta es 503 con `error_type` `all_providers_failed`
- **AND** la sesión conserva `turn_count` 1, el mismo historial y la misma memoria

#### Scenario: Negativa del modelo
- **WHEN** el LLM declina la petición de un turno
- **THEN** la respuesta es 422 con `error_type` `refusal` y la sesión no cambia

#### Scenario: Timeout del proveedor
- **WHEN** el LLM no responde a un turno dentro del timeout configurado
- **THEN** la respuesta es 504 con `error_type` `timeout`, sin el mensaje literal del proveedor, y la sesión no cambia

#### Scenario: Reintento tras un fallo
- **GIVEN** una sesión con un turno completado y un segundo turno que ha fallado por un error del proveedor
- **WHEN** se reenvía ese turno y el LLM responde
- **THEN** la respuesta es 200 con `turn` 2 y el historial contiene ese mensaje una sola vez

#### Scenario: Estimación truncada
- **WHEN** el LLM alcanza el límite de tokens en un turno
- **THEN** la respuesta es 200 con el texto parcial y `finish_reason` `length`, y el turno queda guardado en la sesión

### Requirement: Un turno a la vez por sesión
El servicio MUST NOT procesar dos turnos de la misma sesión a la vez. Mientras un turno está en curso, otro turno sobre la misma sesión SHALL responder 409 con `error_type` `session_busy`, sin esperar, sin consultar al LLM y sin modificar la sesión. Las sesiones distintas no se bloquean entre sí.

#### Scenario: Turno simultáneo
- **GIVEN** una sesión con un turno en curso
- **WHEN** llega otro turno válido para la misma sesión
- **THEN** la respuesta es 409 con `error_type` `session_busy` y el LLM solo recibe las consultas del primero

#### Scenario: Sesión libre tras terminar
- **GIVEN** una sesión cuyo último turno ha terminado, con una estimación o con un error
- **WHEN** se le envía otro turno
- **THEN** se procesa con normalidad

#### Scenario: Sesiones independientes
- **GIVEN** una sesión con un turno en curso
- **WHEN** llega un turno para otra sesión
- **THEN** se procesa sin esperar al primero

### Requirement: Versión del prompt de las sesiones
Los turnos SHALL componer el prompt con la versión `SESSION_PROMPT_VERSION` (`v4` por defecto), sin posibilidad de elegirla por petición. El servicio MUST negarse a arrancar si esa versión no existe, si sus plantillas no incluyen la memoria del proyecto o si, con los adjuntos activados (`ATTACHMENTS_MAX_FILES` mayor que 0), su mensaje de usuario no incluye los adjuntos, con un error que nombre `SESSION_PROMPT_VERSION`.

#### Scenario: Versión por defecto
- **GIVEN** `SESSION_PROMPT_VERSION` sin definir
- **WHEN** se completa un turno
- **THEN** el prompt se compone con la versión `v4` y la respuesta tiene `prompt_version` `v4`

#### Scenario: Versión sin memoria
- **GIVEN** un entorno con `SESSION_PROMPT_VERSION` `v3`
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error que nombra `SESSION_PROMPT_VERSION`

#### Scenario: Versión inexistente
- **GIVEN** un entorno con `SESSION_PROMPT_VERSION` `v99`
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error que nombra `SESSION_PROMPT_VERSION` y las versiones disponibles

#### Scenario: Versión pedida en la query
- **WHEN** se envía un turno con `?prompt_version=v3`
- **THEN** el prompt se compone con la versión de las sesiones y la respuesta tiene `prompt_version` `v4`

#### Scenario: Versión sin adjuntos con los adjuntos activados
- **GIVEN** `SESSION_PROMPT_VERSION` con una versión cuyas plantillas incluyen la memoria y cuyo mensaje de usuario no incluye los adjuntos, y `ATTACHMENTS_MAX_FILES` 3
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error que nombra `SESSION_PROMPT_VERSION` y `ATTACHMENTS_MAX_FILES`

#### Scenario: Versión sin adjuntos con los adjuntos desactivados
- **GIVEN** esa misma versión en `SESSION_PROMPT_VERSION` y `ATTACHMENTS_MAX_FILES` 0
- **WHEN** se arranca el servicio
- **THEN** el servicio arranca

### Requirement: Registro de las sesiones sin contenido
El servicio SHALL registrar `session_created` al crear una sesión y `session_turn_completed` al guardar un turno, con el número de turno, los turnos que conserva el historial, si la memoria ha cambiado y los nombres de los campos que han cambiado. Cada turno registra además el mismo evento de estimación que `POST /api/v1/estimate`. Los eventos MUST NOT contener mensajes, estimaciones ni valores de la memoria.

#### Scenario: Turno registrado
- **GIVEN** un `transcript` que contiene «Ana Pérez»
- **WHEN** se completa un turno
- **THEN** se emiten `estimation_completed` y `session_turn_completed`, este con `turn`, `history_turns`, `memory_updated` y `changed_fields`
- **AND** ningún registro contiene «Ana Pérez» ni el texto de la estimación

#### Scenario: Turno fallido registrado
- **WHEN** un turno falla por un error del proveedor
- **THEN** se emite `estimation_failed` con la categoría del error y no se emite `session_turn_completed`

#### Scenario: Sesión creada
- **WHEN** se crea una sesión
- **THEN** se emite `session_created` con el número de sesiones activas

### Requirement: Documentación de los endpoints de sesión
El esquema OpenAPI SHALL incluir los tres endpoints de sesión con sus modelos de respuesta, los campos del formulario del turno, con los valores admitidos de cada parámetro y `attachments` como lista opcional de ficheros, y las respuestas 400, 404, 409 y 413.

#### Scenario: Consulta de la documentación
- **WHEN** se consulta `/openapi.json`
- **THEN** incluye `POST /api/v1/sessions`, `GET /api/v1/sessions/{session_id}` y `POST /api/v1/sessions/{session_id}/estimate`
- **AND** el turno documenta un cuerpo `multipart/form-data` con `transcript`, `project_type`, `detail_level`, `output_format` y `attachments`, este como lista de ficheros no obligatoria, y las respuestas 400, 404, 409 y 413
- **AND** el modelo de respuesta del turno incluye `attachments`
