# Spec Delta

## ADDED Requirements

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
