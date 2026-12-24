# Spec Delta

## ADDED Requirements

### Requirement: Turno de estimación en streaming
El servicio SHALL exponer `POST /api/v1/sessions/{session_id}/estimate/stream`, con el mismo formulario y el mismo prompt que el turno sin streaming, que responde con Server-Sent Events: un evento `delta` por fragmento de texto y un único evento final, `done` o `error`. El evento `done` lleva el mismo cuerpo que la respuesta 200 del turno sin streaming, y su `estimation` MUST ser la concatenación de los `delta`.

#### Scenario: Turno en streaming correcto
- **GIVEN** una sesión recién creada y un LLM que genera la estimación en tres fragmentos
- **WHEN** se envía un turno válido a `POST /api/v1/sessions/{session_id}/estimate/stream`
- **THEN** la respuesta es 200 con `text/event-stream`, contiene tres eventos `delta` con esos fragmentos en orden y termina con un evento `done`
- **AND** `done` lleva una `estimation` que es su concatenación, el `session_id`, `turn` 1, `prompt_version` `v4`, modelo, proveedor, uso, latencia, coste, `finish_reason`, `project_metadata`, `memory_updated` y `attachments`

#### Scenario: Mismo prompt que el turno sin streaming
- **GIVEN** dos sesiones nuevas y un primer turno completado en la primera con `POST /api/v1/sessions/{session_id}/estimate`
- **WHEN** se envía a la segunda, en streaming, el mismo mensaje con los mismos parámetros
- **THEN** el stream contiene eventos `delta` cuya concatenación es la estimación de la primera y un `done` con `cache_hit` verdadero y `cost_usd` 0
- **AND** no se realiza ninguna llamada al LLM

#### Scenario: Segundo turno con historial
- **GIVEN** una sesión con un turno completado en streaming
- **WHEN** se envía en streaming un segundo turno con el mensaje «Seremos tres personas»
- **THEN** la consulta de estimación lleva, en este orden, el system prompt, el mensaje de usuario del primer turno tal como se envió, la estimación del primer turno y el mensaje nuevo
- **AND** `done` tiene `turn` 2

#### Scenario: Turno en streaming con un adjunto
- **GIVEN** una sesión recién creada
- **WHEN** se envía en streaming un turno válido con un PDF en `attachments`
- **THEN** la consulta de estimación lleva el texto del PDF en el mensaje de usuario
- **AND** `done` incluye en `attachments` el resumen de ese fichero, sin su texto

#### Scenario: Estimación truncada en streaming
- **WHEN** el LLM alcanza el límite de tokens en un turno en streaming
- **THEN** el stream termina con `done`, con el texto parcial y `finish_reason` `length`, y el turno queda guardado en la sesión

#### Scenario: Registro del turno en streaming
- **GIVEN** un `transcript` que contiene «Ana Pérez»
- **WHEN** se completa un turno en streaming
- **THEN** se emiten `estimation_completed`, con la indicación de que fue en streaming, y `session_turn_completed`, los dos con el `request_id` de la petición y el identificador abreviado de la sesión
- **AND** ningún registro contiene «Ana Pérez» ni el texto de la estimación

### Requirement: Memoria actualizada antes del evento final
En un turno en streaming, el servicio SHALL actualizar la memoria del proyecto y guardar el turno después del último `delta` y antes de emitir `done`: el `project_metadata` de `done` es la memoria ya guardada. La sesión MUST quedar libre para otro turno antes de que se emita `done`.

#### Scenario: Memoria en el evento final
- **GIVEN** un LLM que genera la estimación y cuya extracción devuelve el nombre «Atlas»
- **WHEN** se completa un turno en streaming
- **THEN** `done` lleva `project_metadata.project_name` «Atlas» y `memory_updated` verdadero
- **AND** `GET /api/v1/sessions/{session_id}` devuelve esa misma memoria y `turn_count` 1

#### Scenario: Fallo de la extracción en un turno en streaming
- **GIVEN** una memoria con `project_name` «Atlas» y un LLM que genera la estimación y falla en la extracción
- **WHEN** se completa un turno en streaming
- **THEN** el stream termina con `done`, no con `error`, el turno queda guardado y `project_metadata` conserva «Atlas»

#### Scenario: Turno inmediato tras el evento final
- **GIVEN** un turno en streaming que acaba de emitir `done`
- **WHEN** el cliente envía otro turno a la misma sesión nada más recibirlo
- **THEN** se procesa con normalidad y no responde 409

### Requirement: Errores de un turno en streaming
Las comprobaciones previas a la consulta al LLM (tamaño del cuerpo, formulario, existencia de la sesión, validación del turno y de sus adjuntos y sesión ocupada) SHALL responder con los mismos códigos y cuerpos que en el turno sin streaming, en el mismo orden y sin abrir el stream. Un fallo o una negativa del LLM SHALL terminar el stream con un único evento `error` (`error_type` y mensaje genérico), sin `done`, y MUST dejar la sesión como estaba.

#### Scenario: Validación antes de abrir el stream
- **WHEN** se envía al endpoint en streaming un turno sin `project_type`, un primer mensaje de 10 caracteres sin adjuntos o un turno con un PDF cifrado
- **THEN** la respuesta es 422 con el mismo cuerpo que daría el turno sin streaming, sin eventos y sin llamar al LLM

#### Scenario: Sesión inexistente en streaming
- **WHEN** se envía un turno válido al endpoint en streaming de una sesión que no existe o ha caducado
- **THEN** la respuesta es 404 con `error_type` `session_not_found`, sin eventos

#### Scenario: Cuerpo que no es un formulario o es demasiado grande
- **WHEN** se envía al endpoint en streaming un cuerpo JSON, o un cuerpo que declara más de 32 MiB
- **THEN** la respuesta es 400 en el primer caso y 413 en el segundo, sin eventos y sin llamar al LLM

#### Scenario: Fallo antes del primer fragmento
- **GIVEN** una sesión con un turno completado y un LLM cuyos proveedores fallan todos antes de generar texto
- **WHEN** se envía un segundo turno en streaming
- **THEN** el stream contiene un único evento `error` con `error_type` `all_providers_failed` y ningún `delta` ni `done`
- **AND** la sesión conserva `turn_count` 1, el mismo historial y la misma memoria

#### Scenario: Fallo a mitad del stream
- **GIVEN** una sesión con un turno completado y un proveedor que entrega dos fragmentos y después falla por un error de conexión
- **WHEN** se envía un segundo turno en streaming
- **THEN** el stream contiene los dos `delta` y un evento final `error` con `error_type` `connection`, sin `done` y sin el mensaje literal del proveedor
- **AND** la sesión conserva `turn_count` 1, el mismo historial y la misma memoria

#### Scenario: Negativa del modelo en streaming
- **WHEN** el LLM declina la petición de un turno en streaming
- **THEN** el stream termina con un evento `error` con `error_type` `refusal` y la sesión no cambia

#### Scenario: Reintento tras un fallo en streaming
- **GIVEN** una sesión con un turno completado y un segundo turno en streaming que ha terminado con `error`
- **WHEN** se reenvía ese turno y el LLM responde
- **THEN** el stream termina con `done` con `turn` 2 y el historial contiene ese mensaje una sola vez

### Requirement: Corte del cliente en un turno en streaming
Si el cliente cierra la conexión antes de que termine la estimación, el servicio SHALL dejar de consumir la respuesta del proveedor, no guardar el turno ni la estimación en la caché, registrar `estimation_cancelled` y dejar libre la sesión. El corte se atiende cuando el proveedor entrega el fragmento que se esperaba o vence su plazo; hasta entonces la sesión sigue ocupada. Si llega con la estimación ya completa, el turno SHALL guardarse igualmente, con su memoria.

#### Scenario: Corte durante los fragmentos
- **GIVEN** una sesión con un turno completado y un segundo turno en streaming en curso
- **WHEN** el cliente cierra la conexión tras el primer `delta`
- **THEN** el servicio deja de consumir la respuesta del proveedor y registra `estimation_cancelled`, con el `request_id` y el identificador abreviado de la sesión
- **AND** no se emite `session_turn_completed`, no se realiza ninguna consulta de extracción y la sesión conserva `turn_count` 1 y la misma memoria

#### Scenario: Sesión libre tras el corte
- **GIVEN** una sesión cuyo último turno en streaming se cortó
- **WHEN** se le envía otro turno
- **THEN** se procesa con normalidad y no responde 409

#### Scenario: Corte a la espera del proveedor
- **GIVEN** un turno en streaming cortado mientras el proveedor no entrega el siguiente fragmento
- **WHEN** llega otro turno para la misma sesión antes de que el proveedor lo entregue
- **THEN** la respuesta es 409 con `error_type` `session_busy`
- **AND** en cuanto el proveedor entrega ese fragmento, la sesión queda libre y admite otro turno

#### Scenario: Corte con la estimación ya completa
- **GIVEN** un turno en streaming cuya estimación ha terminado y cuya extracción de memoria está en curso
- **WHEN** el cliente cierra la conexión
- **THEN** el turno se guarda: `turn_count` aumenta en 1, la memoria se actualiza y se emite `session_turn_completed`
- **AND** la sesión queda libre

## MODIFIED Requirements

### Requirement: Un turno a la vez por sesión
El servicio MUST NOT procesar dos turnos de la misma sesión a la vez, lleguen por el endpoint en streaming o por el otro. Mientras un turno está en curso, otro turno sobre la misma sesión SHALL responder 409 con `error_type` `session_busy`, sin esperar, sin consultar al LLM y sin modificar la sesión. Un turno en streaming ocupa la sesión hasta que se guarda, falla o el cliente corta. Las sesiones distintas no se bloquean entre sí.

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

#### Scenario: Turno simultáneo durante un stream
- **GIVEN** una sesión con un turno en streaming que ya ha emitido su primer `delta`
- **WHEN** llega otro turno válido para la misma sesión, por cualquiera de los dos endpoints
- **THEN** la respuesta es 409 con `error_type` `session_busy`, sin eventos, y el LLM solo recibe las consultas del primero

### Requirement: Documentación de los endpoints de sesión
El esquema OpenAPI SHALL incluir los cuatro endpoints de sesión con sus modelos de respuesta, los campos del formulario del turno, con los valores admitidos de cada parámetro y `attachments` como lista opcional de ficheros, y las respuestas 400, 404, 409 y 413. El turno en streaming SHALL documentar el mismo formulario y `text/event-stream` como tipo de respuesta.

#### Scenario: Consulta de la documentación
- **WHEN** se consulta `/openapi.json`
- **THEN** incluye `POST /api/v1/sessions`, `GET /api/v1/sessions/{session_id}` y `POST /api/v1/sessions/{session_id}/estimate`
- **AND** el turno documenta un cuerpo `multipart/form-data` con `transcript`, `project_type`, `detail_level`, `output_format` y `attachments`, este como lista de ficheros no obligatoria, y las respuestas 400, 404, 409 y 413
- **AND** el modelo de respuesta del turno incluye `attachments`

#### Scenario: Documentación del turno en streaming
- **WHEN** se consulta `/openapi.json`
- **THEN** incluye `POST /api/v1/sessions/{session_id}/estimate/stream` con el mismo cuerpo `multipart/form-data` que el turno sin streaming, `text/event-stream` como tipo de la respuesta 200 y las respuestas 400, 404, 409, 413 y 422
