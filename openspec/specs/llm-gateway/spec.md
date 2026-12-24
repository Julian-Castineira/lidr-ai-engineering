# llm-gateway Specification

## Purpose

Acceso multiproveedor al LLM para la aplicación: una interfaz única sobre una cadena configurada de modelos (proveedor principal y respaldos), con reintentos y fallback según el tipo de error, que devuelve siempre el mismo contrato de resultado o de error tipado.

## Requirements

### Requirement: Cadena de modelos configurada
El sistema SHALL formar la cadena de modelos con el modelo principal (`LLM_PROVIDER` y `LLM_MODEL`) seguido de los respaldos de `LLM_FALLBACK_MODELS`, en ese orden. El valor `none` desactiva los respaldos. Cada respaldo se indica como `proveedor/modelo` y los proveedores admitidos son `anthropic` y `gemini`.

#### Scenario: Cadena por defecto
- **GIVEN** un entorno con `ANTHROPIC_API_KEY` y `GEMINI_API_KEY` y sin `LLM_PROVIDER`, `LLM_MODEL` ni `LLM_FALLBACK_MODELS`
- **WHEN** se carga la configuración
- **THEN** la cadena es `anthropic/claude-haiku-5-5` seguido de `gemini/gemini-3.5-flash-lite`

#### Scenario: Sin respaldos
- **GIVEN** `LLM_FALLBACK_MODELS` con el valor `none`
- **WHEN** se carga la configuración
- **THEN** la cadena contiene solo el modelo principal

#### Scenario: Variable vacía
- **GIVEN** `LLM_FALLBACK_MODELS` definida sin valor, como en `.env.example`
- **WHEN** se carga la configuración
- **THEN** se usa la cadena por defecto, igual que con el resto de variables vacías

#### Scenario: Respaldo con formato o proveedor inválido
- **WHEN** `LLM_FALLBACK_MODELS` contiene `gpt-4o` (sin proveedor) u `openai/gpt-4o`
- **THEN** la carga de la configuración falla con un error que nombra `LLM_FALLBACK_MODELS`

#### Scenario: Respaldo sin clave
- **GIVEN** un respaldo de Gemini y un entorno sin `GEMINI_API_KEY`
- **WHEN** se construye la cadena
- **THEN** ese respaldo se omite y se registra un aviso que nombra `GEMINI_API_KEY`, sin revelar ninguna clave

#### Scenario: Principal sin clave
- **GIVEN** `LLM_PROVIDER` `anthropic` y un entorno sin `ANTHROPIC_API_KEY`
- **WHEN** se solicita una consulta
- **THEN** el resultado es un error tipado `configuration` que nombra `ANTHROPIC_API_KEY`, sin llamar a ningún proveedor

### Requirement: Consulta a través de la cadena
El sistema SHALL ofrecer una consulta asíncrona que acepte mensajes multiturno, un system prompt, `max_tokens` y `effort` opcionales, y devuelva el mismo contrato de resultado que el cliente nativo. El resultado incluye el texto, el modelo exacto, el proveedor que respondió, los tokens, la latencia, el coste, el motivo de parada, si se usó un respaldo y el número de intentos.

#### Scenario: Responde el principal
- **GIVEN** un principal que responde con 4.000 tokens de entrada y 1.000 de salida con `claude-haiku-5-5`
- **WHEN** se consulta
- **THEN** el resultado contiene el texto, `model` `claude-haiku-5-5`, `provider` `anthropic`, los tokens, `latency_ms` no negativa, `cost_usd` 0,0009, ningún respaldo usado y 1 intento

#### Scenario: Parámetros enviados
- **WHEN** se consulta con un system prompt, `max_tokens` 512 y `effort` `low`
- **THEN** el proveedor recibe el system prompt separado de los mensajes del usuario, el límite de 512 tokens y el nivel de razonamiento `low`, y no recibe parámetros de muestreo

### Requirement: Reintento de errores transitorios
Ante un error `rate_limit`, `timeout` o `connection`, el sistema SHALL reintentar el mismo modelo hasta `LLM_MAX_RETRIES` veces, con espera exponencial entre intentos. Agotados los reintentos, SHALL rotar al siguiente modelo de la cadena. No se añaden reintentos propios del proveedor a estos.

#### Scenario: Recuperación tras un 429
- **GIVEN** `LLM_MAX_RETRIES` 2 y un principal que responde 429 y después 200
- **WHEN** se consulta
- **THEN** el resultado procede del principal con 2 intentos y sin respaldo usado, y entre ambos intentos hubo una espera

#### Scenario: Reintentos agotados
- **GIVEN** `LLM_MAX_RETRIES` 2 y un principal que no responde dentro del timeout en ningún intento
- **WHEN** se consulta
- **THEN** el principal se intenta 3 veces y la respuesta procede del primer respaldo, con respaldo usado y 4 intentos

### Requirement: Rotación ante fallos del proveedor
Ante un error `server`, `not_found` o `api` del modelo en curso, el sistema SHALL rotar de inmediato al siguiente modelo de la cadena, sin reintentar el que ha fallado.

#### Scenario: Proveedor caído
- **GIVEN** un principal que responde 529 y un respaldo que responde correctamente
- **WHEN** se consulta
- **THEN** el principal se intenta una sola vez y el resultado procede del respaldo, con `provider` del respaldo y respaldo usado

### Requirement: Errores que no se esquivan con un respaldo
Ante un error `authentication`, `permission` o `bad_request`, el sistema SHALL devolver ese error tipado sin reintentar ni rotar, para no enmascarar un problema de configuración o de la petición.

#### Scenario: Clave inválida en el principal
- **GIVEN** un principal que responde 401 y un respaldo disponible
- **WHEN** se consulta
- **THEN** el resultado es un error tipado `authentication` y el respaldo no se consulta

### Requirement: Negativa del modelo
Cuando el modelo declina generar la respuesta, también si el proveedor la informa como filtro de contenido, el sistema SHALL devolver un error tipado `refusal`. No SHALL consultar ningún respaldo.

#### Scenario: Negativa del principal
- **GIVEN** un principal que declina la petición y un respaldo disponible
- **WHEN** se consulta
- **THEN** el resultado es un error tipado `refusal` y el respaldo no se consulta

### Requirement: Cadena agotada
Si todos los modelos de una cadena con al menos un respaldo fallan con errores que permiten rotar, el sistema SHALL devolver un error tipado `all_providers_failed`. Con un único modelo en la cadena, SHALL devolver el error tipado de ese modelo.

#### Scenario: Todos los proveedores fallan
- **GIVEN** un principal que responde 500 y un respaldo que responde 503
- **WHEN** se consulta
- **THEN** el resultado es un error tipado `all_providers_failed`

#### Scenario: Cadena de un solo modelo
- **GIVEN** una cadena sin respaldos y un principal que responde 500
- **WHEN** se consulta
- **THEN** el resultado es un error tipado `server`

### Requirement: Consulta en streaming con fallback
El sistema SHALL ofrecer una consulta en streaming que entregue el texto por fragmentos y, al agotarse, el mismo resultado o error tipado que la consulta normal. La política de reintentos y rotación SHALL aplicarse solo hasta recibir el primer fragmento. Un fallo posterior termina el stream con un error tipado, sin rotar.

#### Scenario: Fallback antes del primer fragmento
- **GIVEN** un principal que responde 529 al abrir el stream y un respaldo que genera «Hola» y « mundo»
- **WHEN** se consume la consulta en streaming
- **THEN** se entregan «Hola» y « mundo» y el resultado final procede del respaldo, con respaldo usado y los tokens del respaldo

#### Scenario: Fallo a mitad del stream
- **GIVEN** un principal que entrega un fragmento y después pierde la conexión
- **WHEN** se consume la consulta en streaming
- **THEN** se entrega ese fragmento, la iteración termina sin propagar la excepción, el resultado es un error tipado `connection` y el respaldo no se consulta

### Requirement: Motivo de parada normalizado
El resultado SHALL informar como motivo de parada `stop` cuando el modelo termina de forma natural y `length` cuando alcanza el límite de tokens, con independencia del proveedor. Ante una respuesta truncada, SHALL registrar un aviso.

#### Scenario: Respuesta truncada del respaldo
- **GIVEN** un respaldo de Gemini que alcanza el límite de tokens de salida
- **WHEN** se consulta tras un fallo del principal
- **THEN** el resultado informa motivo `length` y se registra un aviso de respuesta truncada

### Requirement: Coste con la tabla de precios propia
El sistema SHALL calcular el coste de cada resultado con la tabla de precios de la aplicación según el modelo que respondió, y lo dejará nulo si el modelo no tiene precio. No SHALL depender de datos de precios descargados de terceros al cargarse.

#### Scenario: Coste del respaldo
- **GIVEN** un respaldo `gemini-3.5-flash-lite` que responde con 4.000 tokens de entrada y 2.000 de salida
- **WHEN** se consulta tras un fallo del principal
- **THEN** `cost_usd` es 0,0062 (4.000 × 0,30 + 2.000 × 2,50 por millón de tokens)

### Requirement: Registro de intentos sin contenido
El sistema SHALL registrar un aviso por cada intento fallido con el proveedor, el modelo, la categoría del error, el número de intento y la acción tomada (reintentar, rotar o propagar). MUST NOT registrar mensajes, respuestas ni claves.

#### Scenario: Fallback registrado
- **GIVEN** un principal que responde 529 y un respaldo que responde correctamente
- **WHEN** se consulta
- **THEN** se registra un aviso con `anthropic`, el modelo principal, `server`, el intento 1 y la acción de rotar, y ningún registro contiene el texto de los mensajes

### Requirement: Salida estructurada opcional
La consulta asíncrona SHALL aceptar un esquema de salida opcional, formado por un nombre y un JSON Schema. Con él, pide al proveedor una respuesta JSON conforme al esquema en modo estricto y devuelve ese JSON como texto del resultado, con el mismo contrato, los mismos reintentos y el mismo fallback que una consulta sin esquema. Validar el contenido del JSON corresponde a quien consulta. Sin esquema, la petición al proveedor no cambia.

#### Scenario: Consulta con esquema
- **WHEN** se consulta con un esquema de salida llamado `memory_update`
- **THEN** el proveedor recibe la petición de una respuesta JSON con ese nombre y ese esquema en modo estricto
- **AND** el resultado contiene como texto el JSON devuelto, con sus tokens, su latencia y su coste

#### Scenario: Consulta sin esquema
- **WHEN** se consulta sin esquema de salida
- **THEN** el proveedor no recibe ninguna petición de formato de respuesta

#### Scenario: Fallback con esquema
- **GIVEN** un principal que responde 529 y un respaldo que responde con un JSON
- **WHEN** se consulta con un esquema de salida
- **THEN** el respaldo recibe el mismo esquema y el resultado procede de él, con respaldo usado

#### Scenario: Esquema rechazado por el proveedor
- **GIVEN** un principal que rechaza la petición con un 400 y un respaldo disponible
- **WHEN** se consulta con un esquema de salida
- **THEN** el resultado es un error tipado `bad_request` y el respaldo no se consulta

#### Scenario: Respuesta JSON truncada
- **GIVEN** un proveedor que alcanza el límite de tokens antes de cerrar el JSON
- **WHEN** se consulta con un esquema de salida
- **THEN** el resultado informa el motivo de parada `length`, para que quien consulta no lo trate como un JSON completo
