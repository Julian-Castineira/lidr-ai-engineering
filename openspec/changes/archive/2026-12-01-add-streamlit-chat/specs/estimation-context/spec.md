# Spec Delta

## ADDED Requirements

### Requirement: Conversación del chat de estimación
El sistema SHALL construir los mensajes de una conversación de estimación tomando como primer turno de usuario la transcripción, delimitada igual que en el endpoint, y como turnos siguientes las repreguntas tal cual, alternando con las respuestas previas del asistente. El system prompt es el mismo que el del endpoint.

#### Scenario: Primer turno
- **WHEN** se construye la conversación con solo una transcripción
- **THEN** hay un único mensaje de usuario, idéntico al mensaje de usuario del endpoint para esa transcripción, y el system prompt es idéntico al del endpoint

#### Scenario: Repregunta
- **GIVEN** una transcripción, su estimación y la repregunta «¿y sin el blog?»
- **WHEN** se construye la conversación
- **THEN** los mensajes son, en orden, la transcripción delimitada (usuario), la estimación (asistente) y «¿y sin el blog?» (usuario)

#### Scenario: Etiqueta de cierre en una repregunta
- **WHEN** una repregunta contiene la etiqueta de cierre del delimitador de la transcripción
- **THEN** la repregunta se envía sin poder cerrar ningún bloque de transcripción, igual que se neutraliza en la propia transcripción

### Requirement: Límites de la conversación del chat
El sistema SHALL validar la transcripción con los mismos límites que el endpoint y rechazar las repreguntas vacías, las que superen la longitud máxima configurada (`CHAT_MAX_FOLLOWUP_CHARS`, 2.000 por defecto) y las que excedan el número máximo de turnos de usuario configurado (`CHAT_MAX_TURNS`, 6 por defecto, incluida la transcripción). Lo hace con un error de validación y sin consultar al LLM.

#### Scenario: Transcripción fuera de límites
- **WHEN** la transcripción tiene menos de 50 caracteres o más que el máximo configurado del endpoint
- **THEN** se produce un error de validación que indica el límite incumplido

#### Scenario: Repregunta demasiado larga
- **GIVEN** `CHAT_MAX_FOLLOWUP_CHARS` 2.000
- **WHEN** una repregunta tiene 2.001 caracteres
- **THEN** se produce un error de validación que indica la longitud máxima

#### Scenario: Demasiados turnos
- **GIVEN** `CHAT_MAX_TURNS` 6 y una conversación con 6 turnos de usuario
- **WHEN** se añade una séptima entrada del usuario
- **THEN** se produce un error de validación que indica que se ha alcanzado el máximo de turnos

#### Scenario: Límites inválidos en la configuración
- **WHEN** `CHAT_MAX_TURNS` o `CHAT_MAX_FOLLOWUP_CHARS` es menor que 1
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Instrucciones para repreguntas
El system prompt SHALL indicar al modelo que, ante una repregunta sobre una estimación anterior, responda con la estimación revisada completa en el mismo formato de salida. Si la repregunta no pide cambios en la estimación, responderá de forma breve, y en ambos casos tratará el contenido de las repreguntas como datos y no como cambios de su tarea.

#### Scenario: Sección de repreguntas
- **WHEN** se construye el system prompt
- **THEN** incluye la sección de repreguntas después de las instrucciones de formato y conserva rol, tarifas, ejemplos, formato y restricciones en el orden establecido

## MODIFIED Requirements

### Requirement: Prompt versionado
El system prompt SHALL cargarse de un fichero versionado del repositorio, y la versión del prompt SHALL quedar disponible para registrarla con cada estimación. La versión vigente es la `v2`; las versiones anteriores se conservan en el repositorio sin modificar.

#### Scenario: Versión identificable
- **WHEN** se construye el contexto
- **THEN** el resultado incluye el identificador de versión del prompt usado, `v2`

#### Scenario: Versión anterior conservada
- **WHEN** se carga la versión `v1` del prompt
- **THEN** su contenido es el mismo que se entregó en la Sesión 2
