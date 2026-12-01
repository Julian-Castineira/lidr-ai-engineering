# Spec Delta

## MODIFIED Requirements

### Requirement: Contrato de la respuesta de estimación
La respuesta 200 SHALL contener `estimation`, `model` (el modelo exacto que sirvió la respuesta), `provider` (el proveedor que la sirvió), `fallback_used` (si respondió un proveedor de respaldo), `usage` con `input_tokens`, `output_tokens` y `total_tokens`, `finish_reason`, `latency_ms`, `cost_usd` (nulo si el modelo no tiene precio configurado) y `created_at` en ISO 8601 con zona horaria UTC.

#### Scenario: Campos y métricas
- **GIVEN** un LLM que informa 4.000 tokens de entrada y 1.000 de salida con el modelo `claude-haiku-5-5`
- **WHEN** se obtiene una estimación
- **THEN** la respuesta incluye `model` `claude-haiku-5-5`, `provider` `anthropic`, `fallback_used` falso, `usage.total_tokens` 5.000, `latency_ms` no negativa, `cost_usd` 0,0009 y `created_at` en UTC

#### Scenario: Estimación servida por el respaldo
- **GIVEN** un proveedor principal que responde 529 y un respaldo `gemini-3.5-flash-lite` que responde con una estimación
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `provider` `gemini`, `model` `gemini-3.5-flash-lite` y `fallback_used` verdadero

#### Scenario: Modelo sin precio configurado
- **GIVEN** un LLM que responde con un modelo ausente de la tabla de precios
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `cost_usd` nulo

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

### Requirement: Validación de la configuración al arrancar
El servicio MUST negarse a arrancar si falta la API key del proveedor principal o si alguna variable de configuración es inválida, con un error que nombre la variable afectada y sin revelar valores secretos. Si a un respaldo le falta su API key, SHALL arrancar sin ese respaldo y registrar un aviso que nombre la variable.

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

### Requirement: Registro por estimación sin datos de la transcripción
El servicio SHALL registrar una línea por cada estimación con el proveedor, el modelo, si se usó un respaldo, los tokens, la latencia, el coste, el motivo de finalización y la versión del prompt (o la categoría del error si falla). MUST NOT registrar el contenido de la transcripción ni de la estimación.

#### Scenario: Estimación registrada
- **WHEN** se completa una estimación
- **THEN** se emite un registro con proveedor, modelo, uso de respaldo, tokens, latencia, coste, `finish_reason` y versión del prompt, y ningún registro contiene el texto de la transcripción

#### Scenario: Error registrado
- **WHEN** una estimación falla por un error del proveedor
- **THEN** se emite un registro con la categoría del error, sin el texto de la transcripción
