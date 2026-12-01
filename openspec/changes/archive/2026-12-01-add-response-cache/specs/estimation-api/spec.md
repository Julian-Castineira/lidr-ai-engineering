# Spec Delta

## MODIFIED Requirements

### Requirement: Contrato de la respuesta de estimación
La respuesta 200 SHALL contener `estimation`, `model`, `provider`, `fallback_used`, `cache_hit`, `usage` (`input_tokens`, `output_tokens`, `total_tokens`), `finish_reason`, `latency_ms`, `cost_usd` (nulo si el modelo no tiene precio) y `created_at` en ISO 8601 UTC. `model` y `provider` identifican quién generó la respuesta. `fallback_used` y `cache_hit` indican si respondió un respaldo o si salió de la caché.

#### Scenario: Campos y métricas
- **GIVEN** un LLM que informa 4.000 tokens de entrada y 1.000 de salida con el modelo `claude-haiku-5-5`
- **WHEN** se obtiene una estimación
- **THEN** la respuesta incluye `model` `claude-haiku-5-5`, `provider` `anthropic`, `fallback_used` falso, `cache_hit` falso, `usage.total_tokens` 5.000, `latency_ms` no negativa, `cost_usd` 0,0009 y `created_at` en UTC

#### Scenario: Estimación servida por el respaldo
- **GIVEN** un proveedor principal que responde 529 y un respaldo `gemini-3.5-flash-lite` que responde con una estimación
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `provider` `gemini`, `model` `gemini-3.5-flash-lite` y `fallback_used` verdadero

#### Scenario: Estimación repetida servida por la caché
- **GIVEN** una estimación correcta ya obtenida para una transcripción
- **WHEN** se envía de nuevo la misma transcripción
- **THEN** la respuesta es 200 con la misma `estimation`, `cache_hit` verdadero y `cost_usd` 0, y no se llama al LLM

#### Scenario: Modelo sin precio configurado
- **GIVEN** un LLM que responde con un modelo ausente de la tabla de precios
- **WHEN** se obtiene una estimación
- **THEN** la respuesta es 200 con `cost_usd` nulo

### Requirement: Registro por estimación sin datos de la transcripción
El servicio SHALL registrar una línea por cada estimación con el proveedor, el modelo, si se usó un respaldo, si salió de la caché, los tokens, la latencia, el coste, el motivo de finalización y la versión del prompt. Si la estimación falla, registrará en su lugar la categoría del error. MUST NOT registrar el contenido de la transcripción ni de la estimación.

#### Scenario: Estimación registrada
- **WHEN** se completa una estimación
- **THEN** se emite un registro con proveedor, modelo, uso de respaldo, acierto de caché, tokens, latencia, coste, `finish_reason` y versión del prompt, y ningún registro contiene el texto de la transcripción

#### Scenario: Error registrado
- **WHEN** una estimación falla por un error del proveedor
- **THEN** se emite un registro con la categoría del error, sin el texto de la transcripción
