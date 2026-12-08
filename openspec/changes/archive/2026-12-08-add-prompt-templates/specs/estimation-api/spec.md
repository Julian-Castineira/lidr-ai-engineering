# Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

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
