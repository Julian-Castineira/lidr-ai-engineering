# Spec Delta

## MODIFIED Requirements

### Requirement: Panel de contexto y métricas
La interfaz SHALL mostrar un panel lateral con el system prompt activo (solo lectura) y las estimaciones de ejemplo que forman el contexto precargado. Tras la última llamada correcta, mostrará además:
- su proveedor y su modelo exacto;
- si se usó un proveedor de respaldo;
- si la respuesta salió de la caché;
- los tokens de entrada y de salida;
- la latencia, el coste en USD y el motivo de finalización.

#### Scenario: Métricas actualizadas
- **GIVEN** una llamada correcta con 4.000 tokens de entrada, 1.500 de salida y un coste calculado
- **WHEN** termina el pintado de la respuesta
- **THEN** el panel muestra el proveedor, el modelo, 4.000 tokens de entrada, 1.500 de salida, la latencia, el coste y el motivo de finalización de esa misma llamada, no de la anterior

#### Scenario: Respuesta servida por el respaldo
- **GIVEN** una llamada que el proveedor principal no pudo atender y que respondió el respaldo de Gemini
- **WHEN** termina el pintado de la respuesta
- **THEN** el panel muestra `gemini` como proveedor, el modelo de Gemini y una indicación de que se usó el respaldo

#### Scenario: Respuesta servida por la caché
- **GIVEN** una transcripción ya estimada en una conversación anterior
- **WHEN** se envía de nuevo en una conversación nueva
- **THEN** la estimación se muestra sin llamar al proveedor y el panel indica que salió de la caché, con coste 0

#### Scenario: Sin llamadas todavía
- **GIVEN** la interfaz recién abierta
- **WHEN** se muestra el panel
- **THEN** aparecen el system prompt y los ejemplos, y en lugar de métricas un texto que indica que aún no hay llamadas

#### Scenario: Respuesta truncada
- **GIVEN** una respuesta cortada por el límite de tokens de salida
- **WHEN** termina el pintado
- **THEN** el motivo de finalización mostrado es `length` y se muestra un aviso de respuesta incompleta
