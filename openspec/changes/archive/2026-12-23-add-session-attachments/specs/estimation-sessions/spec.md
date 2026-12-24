# Spec Delta

## MODIFIED Requirements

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

### Requirement: Documentación de los endpoints de sesión
El esquema OpenAPI SHALL incluir los tres endpoints de sesión con sus modelos de respuesta, los campos del formulario del turno, con los valores admitidos de cada parámetro y `attachments` como lista opcional de ficheros, y las respuestas 400, 404, 409 y 413.

#### Scenario: Consulta de la documentación
- **WHEN** se consulta `/openapi.json`
- **THEN** incluye `POST /api/v1/sessions`, `GET /api/v1/sessions/{session_id}` y `POST /api/v1/sessions/{session_id}/estimate`
- **AND** el turno documenta un cuerpo `multipart/form-data` con `transcript`, `project_type`, `detail_level`, `output_format` y `attachments`, este como lista de ficheros no obligatoria, y las respuestas 400, 404, 409 y 413
- **AND** el modelo de respuesta del turno incluye `attachments`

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
