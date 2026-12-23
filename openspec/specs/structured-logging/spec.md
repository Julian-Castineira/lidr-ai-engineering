# structured-logging Specification

## Purpose

Registro estructurado de la aplicación: eventos con nombre y campos en un formato legible en desarrollo y JSON en producción, correlacionados por petición, con el ciclo de vida de cada llamada al LLM y sin datos sensibles.

## Requirements

### Requirement: Formato según el entorno
El sistema SHALL emitir cada evento con su nombre, su nivel, una marca de tiempo ISO 8601 en UTC y sus campos. Con `LOG_FORMAT` `auto` (valor por defecto), usará un formato legible de consola cuando `APP_ENV` sea `development` y una línea JSON por evento en el resto de entornos. `LOG_FORMAT` `console` o `json` fuerza el formato.

#### Scenario: JSON en producción
- **GIVEN** `APP_ENV` `production` y `LOG_FORMAT` sin definir
- **WHEN** se emite el evento `estimation_completed` con `model` `claude-haiku-5-5`
- **THEN** la salida es una línea JSON válida con `event` `estimation_completed`, `level` `info`, `timestamp` en ISO 8601 UTC y `model` `claude-haiku-5-5`

#### Scenario: Consola en desarrollo
- **GIVEN** `APP_ENV` `development` y `LOG_FORMAT` sin definir
- **WHEN** se emite un evento
- **THEN** la salida no es JSON e incluye el nombre del evento y sus campos de forma legible

#### Scenario: Formato forzado
- **GIVEN** `APP_ENV` `development` y `LOG_FORMAT` `json`
- **WHEN** se emite un evento
- **THEN** la salida es una línea JSON

#### Scenario: Formato inválido
- **WHEN** `LOG_FORMAT` tiene un valor distinto de `auto`, `console` o `json`
- **THEN** la carga de la configuración falla con un error que nombra `LOG_FORMAT`

### Requirement: Registros de terceros unificados y acotados
Desde que arranca la aplicación, los registros de bibliotecas de terceros (servidor HTTP, LiteLLM, clientes HTTP y SDK) SHALL salir con el mismo formato y la misma marca de tiempo que los de la aplicación. Las líneas que el servidor HTTP emite antes de arrancarla quedan fuera de este requisito. Los de los SDK, los clientes HTTP y LiteLLM MUST NOT bajar de WARNING aunque `LOG_LEVEL` sea `DEBUG`.

#### Scenario: Registro de una biblioteca en JSON
- **GIVEN** el formato JSON
- **WHEN** una biblioteca de terceros registra un aviso con `logging` estándar
- **THEN** la salida es una línea JSON con su mensaje como `event`, su nivel y el nombre de su logger

#### Scenario: DEBUG sin cuerpos de petición
- **GIVEN** `LOG_LEVEL` `DEBUG`
- **WHEN** se arranca el servicio
- **THEN** los loggers de la aplicación quedan en DEBUG y los de los SDK, clientes HTTP y LiteLLM en WARNING o superior

### Requirement: Identificador de petición
El servicio SHALL asociar a cada petición HTTP un `request_id`: el de la cabecera `X-Request-ID` si tiene hasta 64 caracteres alfanuméricos, `-`, `_` o `.` y no repite un identificador con forma de UUID de la URL de la petición, y uno generado en otro caso. Lo incluirá en todos los eventos registrados durante la petición y lo devolverá en la cabecera `X-Request-ID` de la respuesta.

#### Scenario: Identificador generado
- **WHEN** se envía una petición sin `X-Request-ID`
- **THEN** la respuesta lleva una cabecera `X-Request-ID` no vacía y todos los eventos registrados durante la petición incluyen ese valor como `request_id`

#### Scenario: Identificador propagado
- **WHEN** se envía una petición con `X-Request-ID` `abc-123`
- **THEN** la respuesta devuelve `X-Request-ID` `abc-123` y los eventos de la petición incluyen `request_id` `abc-123`

#### Scenario: Identificador inválido
- **WHEN** se envía una petición con un `X-Request-ID` de 200 caracteres o con saltos de línea
- **THEN** se ignora, se genera uno nuevo y el valor recibido no aparece en los registros

#### Scenario: Peticiones aisladas
- **WHEN** se atienden dos peticiones consecutivas
- **THEN** los eventos de cada una llevan su propio `request_id` y ninguno de la segunda conserva el de la primera

#### Scenario: Identificador de petición que repite el de la sesión
- **WHEN** se envía a `/api/v1/sessions/3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c/estimate` un `X-Request-ID` que contiene ese identificador: tal cual, en mayúsculas, sin guiones, con otros separadores o con un prefijo
- **THEN** se ignora, se genera uno nuevo y el identificador completo no aparece en los registros ni en la cabecera de la respuesta

#### Scenario: Identificador repetido fuera de la ruta de la sesión
- **WHEN** la URL de la petición lleva el identificador en la query o en una ruta mal escrita y el `X-Request-ID` lo contiene
- **THEN** se ignora y se genera uno nuevo

#### Scenario: Identificador con forma de UUID que no está en la URL
- **WHEN** se envía a `POST /api/v1/estimate`, o a la ruta de otra sesión, un `X-Request-ID` con forma de UUID
- **THEN** se propaga como cualquier otro valor válido
- **AND** si es el identificador de una sesión, queda registrado como `request_id`: no enviarlo en esa cabecera es responsabilidad del cliente

### Requirement: Ciclo de vida de las llamadas al LLM
La pasarela SHALL registrar cada intento de llamada a un proveedor con tres eventos:
- `llm_call_started`, con proveedor, modelo e intento;
- `llm_call_completed`, con proveedor, modelo exacto, intento, latencia, tokens de entrada y salida, coste, `finish_reason`, `fallback_used` y si fue en streaming;
- `llm_call_failed`, con proveedor, modelo, intento, `error_type`, `status_code` y acción (`retry`, `rotate` o `propagate`), en nivel WARNING.

Un acierto de caché no emite eventos de llamada.

#### Scenario: Llamada correcta
- **GIVEN** un principal que responde con 4.000 tokens de entrada y 1.000 de salida
- **WHEN** se consulta a través de la pasarela
- **THEN** se registran `llm_call_started` y `llm_call_completed` para `anthropic` y el intento 1, con 4.000 y 1.000 tokens, coste 0,0009, `finish_reason` `stop` y `fallback_used` falso

#### Scenario: Fallback registrado
- **GIVEN** un principal que responde 529 y un respaldo que responde correctamente
- **WHEN** se consulta
- **THEN** se registran, en orden:
  - `llm_call_started` y `llm_call_failed` del principal, con `error_type` `server` y acción `rotate`;
  - `llm_call_started` y `llm_call_completed` del respaldo, con intento 2 y `fallback_used` verdadero.

#### Scenario: Acierto de caché sin llamada
- **WHEN** una consulta acierta en la caché
- **THEN** no se registra ningún evento `llm_call_*` y sí `llm_cache_hit`

### Requirement: Datos sensibles fuera de los registros
Los eventos MUST NOT contener el texto de transcripciones, mensajes, prompts ni respuestas, ni el nombre ni el texto de los ficheros adjuntos, ni los valores de la memoria del proyecto, ni API keys. Como segunda barrera, el sistema SHALL sustituir por `[REDACTED]` el valor de cualquier campo llamado `api_key`, `messages`, `content`, `transcription`, `transcript`, `prompt`, `system`, `estimation`, `history`, `project_metadata`, `session_id`, `attachments` o `filename`.

#### Scenario: Estimación completa sin contenido
- **GIVEN** una transcripción que contiene «Ana Pérez» y una API key de prueba
- **WHEN** se obtiene una estimación con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene «Ana Pérez», el texto de la estimación ni la API key

#### Scenario: Campo sensible redactado
- **WHEN** un evento se emite con un campo `api_key` o `messages`
- **THEN** la salida muestra `[REDACTED]` en ese campo y no su valor

#### Scenario: Turno de sesión sin contenido
- **GIVEN** un mensaje que contiene «Ana Pérez» y una extracción que guarda «Atlas» como nombre del proyecto
- **WHEN** se completa un turno de una sesión con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene «Ana Pérez», «Atlas», el texto de la estimación ni la API key

#### Scenario: Campos de sesión redactados
- **WHEN** un evento se emite con un campo `transcript`, `history`, `project_metadata` o `session_id`
- **THEN** la salida muestra `[REDACTED]` en ese campo y no su valor

#### Scenario: Formulario ilegible sin contenido
- **GIVEN** un turno con la cabecera `multipart/form-data` y un cuerpo mal formado que contiene «Ana Pérez»
- **WHEN** el servidor lo rechaza con 400, con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene «Ana Pérez» ni un aviso del analizador de formularios

#### Scenario: Turno con adjunto sin contenido
- **GIVEN** un PDF llamado `ana-perez-contrato.pdf` cuyo texto contiene «Ana Pérez»
- **WHEN** se completa un turno de una sesión con ese adjunto, con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene `ana-perez-contrato` ni «Ana Pérez»

#### Scenario: Adjunto rechazado sin contenido
- **GIVEN** un fichero llamado `ana-perez-contrato.pdf` con la firma de un PDF seguida de bytes que no forman un PDF válido
- **WHEN** el servicio rechaza el turno con 422, con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene `ana-perez-contrato` ni un aviso de la biblioteca de extracción de PDF

#### Scenario: Campos de adjuntos redactados
- **WHEN** un evento se emite con un campo `attachments` o `filename`
- **THEN** la salida muestra `[REDACTED]` en ese campo y no su valor

### Requirement: Identificador de petición en el formulario
La interfaz de formulario SHALL generar un `request_id` válido por cada envío, enviarlo en la cabecera `X-Request-ID` de la petición al servicio y mostrarlo junto a las métricas, de modo que todos los eventos que el servicio registra para esa estimación lleven ese mismo identificador.

#### Scenario: Envío correlacionado
- **WHEN** el usuario envía el formulario y el servicio atiende la estimación
- **THEN** la petición lleva un `X-Request-ID`, los eventos del servicio para esa petición llevan ese `request_id` y la interfaz muestra el mismo valor

#### Scenario: Envíos distintos
- **WHEN** el usuario envía el formulario dos veces
- **THEN** cada petición lleva un `X-Request-ID` distinto

### Requirement: Identificador de sesión abreviado
El identificador completo de una sesión es su única credencial. El servicio MUST NOT incluirlo en los eventos que registra, que en una petición sobre una sesión SHALL llevar un campo `session` con sus 8 primeros caracteres. En cualquier registro, incluida la línea de acceso del servidor HTTP, una ruta `/sessions/<identificador>` SHALL mostrar solo esos 8 caracteres. Queda fuera el `request_id` que elige el cliente, con el límite del requisito «Identificador de petición».

#### Scenario: Línea de acceso
- **GIVEN** el formato JSON
- **WHEN** el servidor HTTP registra el acceso a `POST /api/v1/sessions/3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c/estimate`
- **THEN** la salida contiene `/api/v1/sessions/3f2a9c1e` y no contiene `3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c`

#### Scenario: Eventos de un turno
- **WHEN** se completa un turno de una sesión
- **THEN** los eventos registrados durante la petición llevan `session` con 8 caracteres y ninguno contiene el identificador completo

#### Scenario: Sesión inexistente
- **WHEN** se consulta una sesión que no existe
- **THEN** ningún registro contiene el identificador completo recibido

#### Scenario: Peticiones aisladas
- **GIVEN** una petición sobre una sesión ya atendida
- **WHEN** se atiende después una petición a `POST /api/v1/estimate`
- **THEN** ninguno de sus eventos lleva el campo `session`

#### Scenario: Turno rechazado antes de resolver la sesión
- **WHEN** se rechaza con 400 un turno cuyo cuerpo no se puede leer como formulario
- **THEN** los registros de esa petición llevan `session` con 8 caracteres y ninguno contiene el identificador completo

#### Scenario: Ruta dentro de un valor anidado
- **WHEN** un evento lleva la ruta de una sesión dentro de una lista, de un diccionario o del texto de un objeto
- **THEN** la salida muestra solo los 8 primeros caracteres del identificador, en formato JSON y en consola
- **AND** la línea JSON sigue siendo un JSON válido aunque el valor contenga comillas o barras invertidas

### Requirement: Identificadores de la URL abreviados en los registros del servidor
En los registros del servidor HTTP, todo identificador con forma de UUID (32 dígitos hexadecimales, con sus guiones o sin ellos) SHALL mostrar solo sus 8 primeros caracteres, esté en la ruta o en la query de la URL: una ruta mal escrita o un parámetro de más no revelan el identificador de una sesión. El campo `request_id` de esos registros SHALL conservarse íntegro. La regla no se aplica a los registros de la aplicación ni a los de otras bibliotecas.

#### Scenario: Identificador fuera de la ruta de la sesión
- **GIVEN** el formato JSON y una petición cuyo `request_id` tiene forma de UUID
- **WHEN** el servidor HTTP registra el acceso a `GET /api/v1/sessions?session_id=3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c`, a `GET /api/v1/sessions//3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c` o a una URL con ese identificador escrito sin guiones
- **THEN** la línea muestra `3f2a9c1e` y no contiene el identificador completo
- **AND** conserva íntegro el `request_id`

#### Scenario: Intento de conexión WebSocket
- **WHEN** el servidor HTTP registra un intento de conexión WebSocket a `/api/v1/sessions?session_id=3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c`
- **THEN** la línea muestra `3f2a9c1e` y no contiene el identificador completo

#### Scenario: Registros que no son del servidor HTTP
- **WHEN** la aplicación o una biblioteca de terceros registra un identificador con forma de UUID que no va en una ruta `/sessions/<identificador>`
- **THEN** el identificador no se recorta
