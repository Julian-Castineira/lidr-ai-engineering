# estimation-api Specification

## Purpose

Expone el estimador de proyectos de software como un servicio HTTP: recibe la transcripción de una reunión y devuelve una estimación generada por un LLM con contexto precargado (CAG), junto con sus métricas de uso, o un error tipado.

## Requirements

### Requirement: Estimación a partir de una transcripción
El servicio SHALL exponer `POST /api/v1/estimate`, que acepta un cuerpo JSON `{"transcription", "project_type", "detail_level", "output_format"}`. Compone el prompt con la plantilla de la versión elegida, consulta al LLM configurado y responde 200 con la estimación.

#### Scenario: Estimación correcta
- **GIVEN** un servicio configurado y un LLM que responde con una estimación en Markdown
- **WHEN** se envía `POST /api/v1/estimate` con una transcripción válida, `project_type` `web_saas`, `detail_level` `medium` y `output_format` `line_items`
- **THEN** la respuesta es 200 y `estimation` contiene el texto devuelto por el LLM

#### Scenario: La transcripción llega al LLM como mensaje de usuario
- **WHEN** se envía una petición válida
- **THEN** el LLM recibe un system prompt y un único mensaje de usuario con la transcripción, separada de las instrucciones del system prompt

#### Scenario: Los parámetros cambian el prompt
- **WHEN** se envían dos peticiones con la misma transcripción y `output_format` distinto
- **THEN** el LLM recibe en cada una un system prompt distinto y el mismo mensaje de usuario

### Requirement: Validación de la entrada
El servicio MUST rechazar con 422, sin consultar al LLM, un cuerpo al que le falte `transcription`, `project_type`, `detail_level` u `output_format`, con campos desconocidos, con un valor de parámetro fuera de su lista o con una transcripción de menos de 50 caracteres (sin contar los espacios de los extremos) o de más del máximo configurado.

#### Scenario: Transcripción demasiado corta
- **WHEN** se envía una transcripción de 49 caracteres o formada solo por espacios
- **THEN** la respuesta es 422 y no se realiza ninguna llamada al LLM

#### Scenario: Transcripción demasiado larga
- **GIVEN** un máximo configurado de 60.000 caracteres
- **WHEN** se envía una transcripción de 60.001 caracteres
- **THEN** la respuesta es 422 y no se realiza ninguna llamada al LLM

#### Scenario: Cuerpo inválido
- **WHEN** se envía un cuerpo sin `transcription`, con un campo adicional o con JSON mal formado
- **THEN** la respuesta es 422 y no se realiza ninguna llamada al LLM

#### Scenario: Parámetro ausente
- **WHEN** se envía un cuerpo con solo `transcription`, o sin uno de los tres parámetros
- **THEN** la respuesta es 422, nombra el parámetro que falta y no se realiza ninguna llamada al LLM

#### Scenario: Valor de parámetro fuera de la lista
- **WHEN** se envía `project_type` `MOBILE_APP` u `output_format` `pdf`
- **THEN** la respuesta es 422, indica los valores admitidos y no se realiza ninguna llamada al LLM

#### Scenario: Cuerpo con codificación inválida
- **WHEN** se envía un cuerpo que no es UTF-8 válido
- **THEN** la respuesta es 400 y no se realiza ninguna llamada al LLM

### Requirement: Contrato de la respuesta de estimación
La respuesta 200 SHALL contener `estimation`, `model`, `provider`, `fallback_used`, `cache_hit`, `prompt_version`, `usage` (`input_tokens`, `output_tokens`, `total_tokens`), `finish_reason`, `latency_ms`, `cost_usd` (nulo si el modelo no tiene precio) y `created_at` en ISO 8601 UTC. `model` y `provider` identifican quién generó la respuesta. `fallback_used` y `cache_hit` indican si respondió un respaldo o si salió de la caché. `prompt_version` es la versión de las plantillas usada.

#### Scenario: Campos y métricas
- **GIVEN** un LLM que informa 4.000 tokens de entrada y 1.000 de salida con el modelo `claude-haiku-5-5`
- **WHEN** se obtiene una estimación con la versión por defecto
- **THEN** la respuesta incluye `model` `claude-haiku-5-5`, `provider` `anthropic`, `fallback_used` falso, `cache_hit` falso, `prompt_version` `v3`, `usage.total_tokens` 5.000, `latency_ms` no negativa, `cost_usd` 0,0009 y `created_at` en UTC

#### Scenario: Estimación servida por el respaldo
- **GIVEN** un proveedor principal que responde 529 y un respaldo `gemini-3.5-flash-lite` que responde con una estimación
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `provider` `gemini`, `model` `gemini-3.5-flash-lite` y `fallback_used` verdadero

#### Scenario: Estimación repetida servida por la caché
- **GIVEN** una estimación correcta ya obtenida para una transcripción y unos parámetros
- **WHEN** se envía de nuevo la misma transcripción con los mismos parámetros
- **THEN** la respuesta es 200 con la misma `estimation`, `cache_hit` verdadero y `cost_usd` 0, y no se llama al LLM

#### Scenario: Mismos datos con otros parámetros
- **GIVEN** una estimación correcta ya obtenida para una transcripción con `detail_level` `summary`
- **WHEN** se envía la misma transcripción con `detail_level` `detailed`
- **THEN** la respuesta tiene `cache_hit` falso y se llama al LLM

#### Scenario: Modelo sin precio configurado
- **GIVEN** un LLM que responde con un modelo ausente de la tabla de precios
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `cost_usd` nulo

### Requirement: Motivo de finalización independiente del proveedor
La respuesta SHALL informar `finish_reason` con un valor independiente del proveedor: `stop` cuando el modelo termina de forma natural o por secuencia de parada, `length` cuando alcanza el límite de tokens y `other` en cualquier otro caso.

#### Scenario: Finalización natural
- **WHEN** el LLM termina con `end_turn`
- **THEN** `finish_reason` es `stop`

#### Scenario: Estimación truncada
- **WHEN** el LLM se detiene por alcanzar el límite de tokens
- **THEN** la respuesta es 200 con el texto parcial y `finish_reason` `length`
- **AND** se registra un aviso de truncado

### Requirement: Traducción de errores del proveedor a HTTP
El servicio SHALL responder a los fallos del LLM con un código HTTP según su categoría y un cuerpo `{"detail": {"error_type", "message"}}`. El mensaje es genérico y MUST NOT incluir la API key, trazas ni el mensaje literal del proveedor.

#### Scenario: Negativa del modelo
- **WHEN** el LLM declina la petición
- **THEN** la respuesta es 422 con `error_type` `refusal`

#### Scenario: Límite de peticiones o configuración inválida
- **WHEN** el LLM devuelve un error de categoría `rate_limit` o `configuration`
- **THEN** la respuesta es 503 con esa categoría en `error_type`

#### Scenario: Todos los proveedores fallan
- **WHEN** fallan el proveedor principal y todos los respaldos
- **THEN** la respuesta es 503 con `error_type` `all_providers_failed`

#### Scenario: Timeout del proveedor
- **WHEN** el LLM no responde dentro del timeout configurado
- **THEN** la respuesta es 504 con `error_type` `timeout`

#### Scenario: Fallo del proveedor
- **WHEN** el LLM devuelve un error de categoría `authentication`, `permission`, `not_found`, `bad_request`, `server`, `connection` o `api`
- **THEN** la respuesta es 502 con esa categoría en `error_type` y sin el mensaje literal del proveedor

### Requirement: Salud del servicio
El servicio SHALL exponer `GET /health`, que responde 200 con `status` `healthy`, la versión de la aplicación y el entorno configurado, sin consultar al LLM.

#### Scenario: Servicio en marcha
- **GIVEN** un servicio arrancado con `APP_ENV` `development`
- **WHEN** se consulta `GET /health`
- **THEN** la respuesta es 200 con `status` `healthy`, `version` y `environment` `development`, y no se realiza ninguna llamada al LLM

### Requirement: Documentación interactiva de la API
El servicio SHALL publicar su esquema OpenAPI y una interfaz interactiva en `/docs`, con título, descripción, versión y los esquemas de petición y respuesta del endpoint de estimación, incluidos los valores admitidos de cada parámetro y el query param de versión del prompt.

#### Scenario: Consulta de la documentación
- **WHEN** se consulta `/docs` o `/openapi.json`
- **THEN** la respuesta es 200 y el esquema incluye `POST /api/v1/estimate` con sus modelos de petición y respuesta, los valores de `project_type`, `detail_level` y `output_format`, el query param `prompt_version` y `GET /health`

### Requirement: Validación de la configuración al arrancar
El servicio MUST negarse a arrancar si falta la API key del proveedor principal, si alguna variable de configuración es inválida o si `ESTIMATION_PROMPT_VERSION` no es una versión disponible de las plantillas de estimación. El error nombra la variable afectada y no revela valores secretos. Si a un respaldo le falta su API key, SHALL arrancar sin ese respaldo y registrar un aviso que nombre la variable.

#### Scenario: API key ausente
- **GIVEN** `LLM_PROVIDER` `anthropic` y un entorno sin `ANTHROPIC_API_KEY`
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error que nombra `ANTHROPIC_API_KEY`

#### Scenario: Proveedor no soportado
- **GIVEN** un entorno con `LLM_PROVIDER` `openai`
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error de validación que nombra `LLM_PROVIDER`

#### Scenario: Respaldo sin clave
- **GIVEN** un entorno con `ANTHROPIC_API_KEY`, sin `GEMINI_API_KEY` y con el respaldo de Gemini por defecto
- **WHEN** se arranca el servicio
- **THEN** el servicio arranca, registra un aviso que nombra `GEMINI_API_KEY` y atiende las estimaciones solo con el proveedor principal

#### Scenario: Versión de prompt por defecto inexistente
- **GIVEN** un entorno con `ESTIMATION_PROMPT_VERSION` `v99`
- **WHEN** se arranca el servicio
- **THEN** el arranque falla con un error que nombra `ESTIMATION_PROMPT_VERSION` y las versiones disponibles

### Requirement: Registro por estimación sin datos de la transcripción
El servicio SHALL registrar una línea por cada estimación con el proveedor, el modelo, si se usó un respaldo, si salió de la caché, los tokens, la latencia, el coste, el motivo de finalización y la versión del prompt. Si la estimación falla, registrará en su lugar la categoría del error. MUST NOT registrar el contenido de la transcripción ni de la estimación.

#### Scenario: Estimación registrada
- **WHEN** se completa una estimación
- **THEN** se emite un registro con proveedor, modelo, uso de respaldo, acierto de caché, tokens, latencia, coste, `finish_reason` y versión del prompt, y ningún registro contiene el texto de la transcripción

#### Scenario: Error registrado
- **WHEN** una estimación falla por un error del proveedor
- **THEN** se emite un registro con la categoría del error, sin el texto de la transcripción

### Requirement: Nivel de registro configurable
El servicio SHALL aplicar el nivel de registro de `LOG_LEVEL` (`DEBUG`, `INFO`, `WARNING`, `ERROR` o `CRITICAL`) al arrancar.

#### Scenario: Nivel informativo
- **GIVEN** `LOG_LEVEL` `WARNING`
- **WHEN** se completa una estimación sin incidencias
- **THEN** no se emite el registro informativo de la estimación

### Requirement: Versión del prompt elegible por petición
`POST /api/v1/estimate` SHALL aceptar el query param opcional `prompt_version`, que selecciona la versión de las plantillas para esa petición. Sin él se usa `ESTIMATION_PROMPT_VERSION` (`v3` por defecto). Una versión no disponible MUST rechazarse con 422 sin consultar al LLM.

#### Scenario: Versión por defecto
- **GIVEN** `ESTIMATION_PROMPT_VERSION` sin definir
- **WHEN** se envía una petición válida sin `prompt_version`
- **THEN** el prompt se compone con la versión `v3` y la respuesta tiene `prompt_version` `v3`

#### Scenario: Versión explícita
- **GIVEN** plantillas disponibles en las versiones `v3` y `v4`
- **WHEN** se envía una petición válida con `?prompt_version=v4`
- **THEN** el prompt se compone con las plantillas de `v4` y la respuesta tiene `prompt_version` `v4`

#### Scenario: Versión no disponible
- **WHEN** se envía una petición con `?prompt_version=v99` o `?prompt_version=../v3`
- **THEN** la respuesta es 422 con un mensaje que enumera las versiones disponibles y no se realiza ninguna llamada al LLM

### Requirement: Estimación en streaming
El servicio SHALL exponer `POST /api/v1/estimate/stream`, con el mismo cuerpo, validación y `prompt_version` que `POST /api/v1/estimate`, que responde con Server-Sent Events: un evento `delta` por fragmento de texto y un único evento final, `done` (mismo contrato que la respuesta de `POST /api/v1/estimate`) o `error` (`error_type` y mensaje genérico). La `estimation` de `done` MUST ser la concatenación de los fragmentos.

#### Scenario: Estimación en streaming correcta
- **GIVEN** un LLM que genera la estimación en tres fragmentos
- **WHEN** se envía una petición válida a `POST /api/v1/estimate/stream`
- **THEN** la respuesta es 200 con `text/event-stream`, contiene tres eventos `delta` con esos fragmentos en orden y termina con un evento `done` cuya `estimation` es su concatenación y que incluye modelo, proveedor, `prompt_version`, uso, latencia, coste y `finish_reason`

#### Scenario: Validación antes de abrir el stream
- **WHEN** se envía al endpoint en streaming un cuerpo sin `project_type`, una transcripción de más del máximo configurado o `?prompt_version=v99`
- **THEN** la respuesta es 422 con el mismo cuerpo que daría `POST /api/v1/estimate`, sin eventos y sin llamar al LLM

#### Scenario: Fallo antes del primer fragmento
- **GIVEN** un proveedor principal y unos respaldos que fallan todos antes de generar texto
- **WHEN** se envía una petición válida al endpoint en streaming
- **THEN** la respuesta contiene un único evento `error` con `error_type` `all_providers_failed` y ningún evento `delta` ni `done`

#### Scenario: Fallo a mitad del stream
- **GIVEN** un proveedor que entrega dos fragmentos y después falla por un error de conexión
- **WHEN** se envía una petición válida al endpoint en streaming
- **THEN** la respuesta contiene los dos eventos `delta` y un evento final `error` con `error_type` `connection`, sin evento `done` y sin el mensaje literal del proveedor

#### Scenario: Estimación servida por la caché
- **GIVEN** una estimación ya obtenida para la misma transcripción, los mismos parámetros y la misma versión del prompt
- **WHEN** se envía de nuevo al endpoint en streaming
- **THEN** la respuesta contiene eventos `delta` cuya concatenación es la estimación guardada y un evento `done` con `cache_hit` verdadero y `cost_usd` 0, sin llamar al LLM

#### Scenario: Registro de la estimación en streaming
- **WHEN** termina una estimación en streaming, correcta o fallida
- **THEN** se emite un único registro `estimation_completed` o `estimation_failed` con los mismos campos que en `POST /api/v1/estimate` y la indicación de que fue en streaming, sin el texto de la transcripción ni de la estimación

#### Scenario: Cliente que corta la conexión
- **GIVEN** una estimación en streaming en curso
- **WHEN** el cliente cierra la conexión antes del evento final
- **THEN** el servicio deja de consumir la respuesta del proveedor, no guarda el resultado en la caché y registra `estimation_cancelled` en lugar de `estimation_completed` o `estimation_failed`

#### Scenario: Documentación del endpoint
- **WHEN** se consulta `/openapi.json`
- **THEN** incluye `POST /api/v1/estimate/stream` con el modelo de petición, el query param `prompt_version` y `text/event-stream` como tipo de respuesta
