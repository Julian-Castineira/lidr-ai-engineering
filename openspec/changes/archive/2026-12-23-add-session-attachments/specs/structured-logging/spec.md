# Spec Delta

## MODIFIED Requirements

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
