# Spec Delta

## REMOVED Requirements

### Requirement: Chat con historial de sesión
**Reason**: La interfaz deja de ser conversacional: cada estimación es un envío independiente del formulario.

**Migration**: Requisito «Formulario de estimación» de `estimation-form`. Para revisar una estimación, se ajustan la transcripción o los parámetros y se vuelve a enviar.

### Requirement: Respuesta en streaming
**Reason**: La interfaz llama al endpoint HTTP, que no responde en streaming.

**Migration**: Indicador de progreso del requisito «Estimación a través del servicio HTTP» de `estimation-form`. El streaming de la pasarela se conserva en `llm-gateway` para un futuro endpoint en streaming.

### Requirement: Validación de la entrada del chat
**Reason**: La validación de la transcripción la hace el servicio y ya no hay repreguntas ni turnos.

**Migration**: Requisitos «Validación de la entrada» de `estimation-api` y «Presentación de errores del servicio» de `estimation-form`; la interfaz solo comprueba que la transcripción no esté vacía.

### Requirement: Presentación de errores del proveedor
**Reason**: Los errores llegan ahora como respuestas HTTP del servicio.

**Migration**: Requisito «Presentación de errores del servicio» de `estimation-form`.

### Requirement: Nueva estimación
**Reason**: Sin historial no hay conversación que vaciar.

**Migration**: Cada envío del formulario sustituye a la estimación y a las métricas anteriores.

### Requirement: Panel de contexto y métricas
**Reason**: La interfaz ya no compone el prompt: el system prompt y los ejemplos viven en el servicio.

**Migration**: Requisito «Métricas de la última estimación» de `estimation-form`, que muestra además `prompt_version`.

### Requirement: API key fuera del código
**Reason**: La interfaz ya no llama a ningún proveedor y no necesita API keys.

**Migration**: Las API keys las valida el servicio al arrancar (requisito «Validación de la configuración al arrancar» de `estimation-api`); la interfaz avisa si el servicio no responde.

### Requirement: Privacidad y presentación segura
**Reason**: La capacidad desaparece; el requisito se traslada a la nueva interfaz.

**Migration**: Requisito «Privacidad y presentación segura» de `estimation-form`.
