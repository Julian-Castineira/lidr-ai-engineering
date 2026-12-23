# Spec Delta

## ADDED Requirements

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
