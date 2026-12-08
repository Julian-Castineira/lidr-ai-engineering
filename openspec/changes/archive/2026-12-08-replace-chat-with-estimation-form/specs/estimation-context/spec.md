# Spec Delta

## MODIFIED Requirements

### Requirement: Prompt versionado
El prompt de la estimación SHALL cargarse de plantillas versionadas del repositorio, y la versión usada SHALL quedar disponible para registrarla con cada estimación y devolverla en la respuesta. La versión vigente del endpoint es la `v3`, y las plantillas son la única fuente del prompt de estimación del servicio.

#### Scenario: Versión identificable
- **WHEN** se compone el prompt de una estimación con la versión por defecto
- **THEN** el resultado incluye el identificador de versión `v3`

#### Scenario: Versión anterior conservada
- **GIVEN** las plantillas `v3` ya entregadas
- **WHEN** se publica una versión nueva de las plantillas de estimación
- **THEN** las plantillas `v3` siguen disponibles con el mismo contenido y se pueden pedir con `?prompt_version=v3`

#### Scenario: Sin prompts fuera de las plantillas
- **WHEN** se consultan los prompts de estimación disponibles en el servicio
- **THEN** solo existen las versiones de plantillas del caso de uso `estimation`, y no queda ningún prompt de estimación de versiones anteriores fuera de ellas

### Requirement: Construcción determinista del contexto
Para la misma transcripción, los mismos parámetros, la misma versión del prompt y la misma configuración, el sistema SHALL construir exactamente el mismo system prompt y el mismo mensaje de usuario.

#### Scenario: Dos construcciones idénticas
- **WHEN** se construye dos veces el contexto con las mismas entradas
- **THEN** los dos system prompts y los dos mensajes de usuario son idénticos

## REMOVED Requirements

### Requirement: Selección de ejemplos parametrizable
**Reason**: Solo la admitía el constructor del prompt `v2`, que se elimina. Las plantillas `v3` incluyen siempre los 5 ejemplos del catálogo, y ningún endpoint, interfaz ni experimento usa la selección.

**Migration**: Para probar otro conjunto de ejemplos se crea una versión nueva de las plantillas y se compara con `?prompt_version`.

### Requirement: Conversación del chat de estimación
**Reason**: El chat se sustituye por el formulario de `estimation-form`, que envía una única petición al endpoint.

**Migration**: Requisito «Transcripción delimitada en el mensaje de usuario» de esta capacidad, que cubre el único mensaje de usuario del endpoint.

### Requirement: Límites de la conversación del chat
**Reason**: Sin chat no hay repreguntas ni turnos. La transcripción la valida el endpoint con sus propios límites.

**Migration**: Requisito «Validación de la entrada» de `estimation-api`. Se eliminan `CHAT_MAX_TURNS` y `CHAT_MAX_FOLLOWUP_CHARS` de la configuración.

### Requirement: Instrucciones para repreguntas
**Reason**: Pertenecía al prompt `v2` del chat, que se elimina. Las plantillas `v3` no contemplan repreguntas.

**Migration**: Ninguna: para revisar una estimación se vuelve a enviar el formulario con otra transcripción o con otros parámetros.
