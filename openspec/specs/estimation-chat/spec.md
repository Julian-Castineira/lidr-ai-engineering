# estimation-chat Specification

## Purpose

Interfaz conversacional web del estimador: permite pegar la transcripción de una reunión, ver la estimación generándose en streaming, hacer repreguntas sobre ella y consultar el contexto y las métricas que usa el modelo, sin herramientas HTTP.

## Requirements

### Requirement: Chat con historial de sesión
El sistema SHALL ofrecer una interfaz de chat web, lanzable con un único comando desde la raíz del proyecto. Muestra los mensajes del usuario y del asistente en orden y conserva el historial visible mientras dure la sesión del navegador, también cuando la interfaz se vuelve a pintar tras cada interacción.

#### Scenario: Primera estimación
- **GIVEN** la interfaz abierta sin mensajes
- **WHEN** el usuario pega una transcripción válida y la envía
- **THEN** la transcripción aparece como mensaje del usuario y la estimación generada aparece como mensaje del asistente

#### Scenario: Persistencia entre interacciones
- **GIVEN** una conversación con una transcripción y su estimación
- **WHEN** el usuario envía una repregunta
- **THEN** la transcripción, la estimación anterior, la repregunta y la nueva respuesta se muestran en ese orden

### Requirement: Respuesta en streaming
La interfaz SHALL mostrar la respuesta del asistente de forma progresiva, a medida que el modelo genera fragmentos de texto, y al terminar SHALL guardar en el historial el texto completo de la respuesta.

#### Scenario: Pintado progresivo
- **GIVEN** un modelo que genera la respuesta en varios fragmentos
- **WHEN** el usuario envía una transcripción
- **THEN** los fragmentos se muestran a medida que llegan, sin esperar al final de la generación
- **AND** el mensaje del asistente que queda en el historial es la concatenación de todos los fragmentos

### Requirement: Validación de la entrada del chat
La interfaz SHALL validar cada mensaje antes de llamar al modelo y, si no es válido, mostrar un aviso sin llamar al proveedor y sin añadir el mensaje al historial enviado al modelo. Las reglas concretas (longitud de la transcripción, de las repreguntas y número de turnos) las define la capacidad de contexto del estimador.

#### Scenario: Transcripción demasiado corta
- **WHEN** el primer mensaje tiene menos de 50 caracteres
- **THEN** se muestra un aviso que indica la longitud mínima y no se consulta al modelo

#### Scenario: Límite de turnos alcanzado
- **GIVEN** una conversación que ya alcanzó el número máximo de turnos configurado
- **WHEN** el usuario envía otra repregunta
- **THEN** se muestra un aviso que invita a empezar una nueva estimación y no se consulta al modelo

### Requirement: Presentación de errores del proveedor
Cuando la consulta al modelo falla, también a mitad de la generación, la interfaz SHALL mostrar un mensaje genérico según la categoría del error, sin detalles internos del proveedor, y MUST NOT añadir una respuesta del asistente al historial.

#### Scenario: Proveedor saturado
- **GIVEN** un proveedor que responde con un error de límite de peticiones
- **WHEN** el usuario envía una transcripción válida
- **THEN** se muestra un aviso genérico de servicio no disponible y el historial no contiene ninguna respuesta del asistente para ese turno

#### Scenario: Corte a mitad del stream
- **GIVEN** un stream que entrega fragmentos y después falla por un error de conexión
- **WHEN** el usuario envía una transcripción válida
- **THEN** se muestra un aviso genérico de error y el texto parcial no queda guardado como respuesta del asistente

### Requirement: Nueva estimación
La interfaz SHALL permitir vaciar la conversación para empezar una estimación nueva. Tras vaciarla, el siguiente mensaje se trata como una transcripción.

#### Scenario: Reinicio de la conversación
- **GIVEN** una conversación con varios turnos
- **WHEN** el usuario pulsa «Nueva estimación»
- **THEN** el historial queda vacío y las métricas de la última llamada desaparecen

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

### Requirement: API key fuera del código
La interfaz SHALL obtener las API keys de la configuración existente del proyecto (variables de entorno o `.env`) y MUST NOT incluirlas en el código, en la interfaz ni en los mensajes mostrados. Si falta la clave del proveedor principal, SHALL mostrar un aviso de configuración que nombre la variable y no SHALL consultar a ningún modelo.

#### Scenario: API key ausente
- **GIVEN** `LLM_PROVIDER` `anthropic` y un entorno sin `ANTHROPIC_API_KEY`
- **WHEN** se abre la interfaz
- **THEN** se muestra un aviso que indica que falta la variable `ANTHROPIC_API_KEY` y el envío de mensajes no consulta a ningún modelo

### Requirement: Privacidad y presentación segura
La interfaz MUST NOT registrar en logs el texto de las transcripciones, de las repreguntas ni de las respuestas, y MUST NOT interpretar como HTML el contenido de los mensajes, que se muestra como Markdown sin HTML.

#### Scenario: HTML en la respuesta
- **GIVEN** una respuesta del modelo que contiene la etiqueta `<script>`
- **WHEN** se muestra en el chat
- **THEN** la etiqueta no se ejecuta ni se interpreta como HTML
