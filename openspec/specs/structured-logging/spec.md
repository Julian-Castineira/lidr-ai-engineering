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
El servicio SHALL asociar a cada petición HTTP un `request_id`: el de la cabecera `X-Request-ID` si tiene hasta 64 caracteres alfanuméricos, `-`, `_` o `.`, y uno generado en otro caso. Lo incluirá en todos los eventos registrados durante la petición y lo devolverá en la cabecera `X-Request-ID` de la respuesta.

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
Los eventos MUST NOT contener el texto de transcripciones, mensajes, prompts ni respuestas, ni API keys. Como segunda barrera, el sistema SHALL sustituir por `[REDACTED]` el valor de cualquier campo llamado `api_key`, `messages`, `content`, `transcription`, `prompt`, `system` o `estimation`.

#### Scenario: Estimación completa sin contenido
- **GIVEN** una transcripción que contiene «Ana Pérez» y una API key de prueba
- **WHEN** se obtiene una estimación con el registro en DEBUG y formato JSON
- **THEN** ninguna línea de la salida contiene «Ana Pérez», el texto de la estimación ni la API key

#### Scenario: Campo sensible redactado
- **WHEN** un evento se emite con un campo `api_key` o `messages`
- **THEN** la salida muestra `[REDACTED]` en ese campo y no su valor

### Requirement: Identificador de petición en el formulario
La interfaz de formulario SHALL generar un `request_id` válido por cada envío, enviarlo en la cabecera `X-Request-ID` de la petición al servicio y mostrarlo junto a las métricas, de modo que todos los eventos que el servicio registra para esa estimación lleven ese mismo identificador.

#### Scenario: Envío correlacionado
- **WHEN** el usuario envía el formulario y el servicio atiende la estimación
- **THEN** la petición lleva un `X-Request-ID`, los eventos del servicio para esa petición llevan ese `request_id` y la interfaz muestra el mismo valor

#### Scenario: Envíos distintos
- **WHEN** el usuario envía el formulario dos veces
- **THEN** cada petición lleva un `X-Request-ID` distinto
