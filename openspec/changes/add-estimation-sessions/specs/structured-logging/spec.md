# Spec Delta

## ADDED Requirements

### Requirement: Identificador de sesión abreviado
El identificador completo de una sesión MUST NOT aparecer en los registros, porque es la única credencial de la sesión. Los eventos registrados durante una petición sobre una sesión SHALL llevar un campo `session` con los 8 primeros caracteres del identificador. En cualquier registro, incluida la línea de acceso del servidor HTTP, una ruta `/sessions/<identificador>` SHALL mostrar solo esos 8 caracteres.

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

## MODIFIED Requirements

### Requirement: Datos sensibles fuera de los registros
Los eventos MUST NOT contener el texto de transcripciones, mensajes, prompts ni respuestas, ni los valores de la memoria del proyecto, ni API keys. Como segunda barrera, el sistema SHALL sustituir por `[REDACTED]` el valor de cualquier campo llamado `api_key`, `messages`, `content`, `transcription`, `transcript`, `prompt`, `system`, `estimation`, `history`, `project_metadata` o `session_id`.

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
