# estimation-form Specification

## Purpose

Interfaz web del estimador: una conversación por turnos sobre un mismo proyecto. Permite pegar la transcripción de una reunión, adjuntar documentos, elegir el tipo de proyecto, el nivel de detalle y el formato de salida, afinar la estimación en turnos sucesivos y ver la memoria del proyecto y las métricas de cada turno, a través del servicio HTTP y sin herramientas HTTP ni API keys en el navegador.

## Requirements

### Requirement: Formulario de estimación
El sistema SHALL ofrecer una interfaz web, lanzable con un único comando desde la raíz del proyecto, con un área de texto para el mensaje, un control para adjuntar varios documentos PDF o Word, un selector para cada parámetro de la estimación (`project_type`, `detail_level`, `output_format`) con etiquetas legibles en español y un botón para enviar. Cada selector SHALL ofrecer exactamente los valores admitidos por el servicio y tener un valor seleccionado por defecto.

#### Scenario: Controles del formulario
- **WHEN** se abre la interfaz
- **THEN** se muestran el área de texto, el control de adjuntos, los tres selectores con sus cuatro, tres y tres opciones y el botón de envío, y no se ha enviado ningún turno al servicio

#### Scenario: Etiquetas legibles
- **WHEN** se despliega el selector de tipo de proyecto
- **THEN** las opciones se muestran en español (por ejemplo, «Aplicación móvil») y se envía el valor del contrato (`mobile_app`)

#### Scenario: Tipos de adjunto
- **WHEN** el usuario abre el control de adjuntos
- **THEN** admite varios ficheros y solo ofrece los de extensión `.pdf` y `.docx`

### Requirement: Estimación a través del servicio HTTP
Al enviar el formulario, la interfaz SHALL llamar al endpoint de turno en streaming de la sesión de la conversación, con el mensaje, los adjuntos y los tres parámetros elegidos, y mostrar la estimación como Markdown a medida que llegan los fragmentos. Al terminar, la estimación mostrada SHALL ser la del evento final del servicio. La interfaz MUST NOT llamar directamente a ningún proveedor de LLM ni necesitar sus API keys.

#### Scenario: Estimación correcta
- **GIVEN** un servicio que responde con una estimación en varios fragmentos y un evento final
- **WHEN** el usuario pega una transcripción, elige `data_pipeline`, `detailed` y `phases_table` y envía el formulario
- **THEN** el servicio recibe, en el turno en streaming de la sesión, un formulario con esa transcripción y esos tres valores, y la interfaz muestra la estimación completa

#### Scenario: Pintado progresivo
- **GIVEN** un servicio que envía la estimación en varios fragmentos
- **WHEN** el usuario envía el formulario
- **THEN** los fragmentos se muestran a medida que llegan, sin esperar al evento final

#### Scenario: Fallo a mitad de la estimación
- **GIVEN** un servicio que envía fragmentos y después un evento `error`
- **WHEN** el usuario envía el formulario
- **THEN** se muestra el mensaje del error, el texto parcial no queda como estimación y el panel no muestra métricas de ese envío

#### Scenario: Interfaz sin API keys
- **GIVEN** un entorno sin `ANTHROPIC_API_KEY` ni `GEMINI_API_KEY` en el proceso de la interfaz y un servicio que responde 200
- **WHEN** el usuario envía el formulario
- **THEN** la estimación se muestra sin avisos de configuración

#### Scenario: Transcripción vacía
- **WHEN** el usuario envía el formulario con el área de texto vacía o solo con espacios
- **THEN** se muestra un aviso que pide el mensaje y no se envía ningún turno al servicio

#### Scenario: Envío con adjuntos
- **WHEN** el usuario escribe un mensaje, adjunta `propuesta.pdf` y `requisitos.docx` y envía el formulario
- **THEN** el servicio recibe en el campo `attachments` del formulario los dos ficheros, con su nombre y su contenido

### Requirement: Métricas de la última estimación
Tras un turno correcto, la interfaz SHALL mostrar en un panel lateral los datos del evento final de esa respuesta: número de turno, proveedor y modelo, si respondió el respaldo, si salió de la caché, la versión del prompt, los tokens de entrada y de salida, la latencia, el coste en USD (o «n/d» si es nulo), el motivo de finalización y el identificador de la petición. Sin estimaciones todavía, el panel SHALL indicarlo en lugar de mostrar métricas.

#### Scenario: Métricas de la respuesta
- **GIVEN** un servicio que responde con `turn` 1, `provider` `anthropic`, `model` `claude-haiku-5-5`, `prompt_version` `v4`, 4.000 tokens de entrada, 1.500 de salida y un coste
- **WHEN** termina la estimación
- **THEN** el panel muestra esos valores, la latencia, el motivo de finalización y el identificador de la petición

#### Scenario: Respuesta del respaldo o de la caché
- **GIVEN** una respuesta con `fallback_used` verdadero o con `cache_hit` verdadero
- **WHEN** termina la estimación
- **THEN** el panel indica que respondió el proveedor de respaldo o que la respuesta salió de la caché, según el caso

#### Scenario: Sin estimaciones
- **WHEN** se abre la interfaz
- **THEN** el panel indica que aún no hay estimaciones

#### Scenario: Respuesta truncada
- **GIVEN** una respuesta con `finish_reason` `length`
- **WHEN** termina la estimación
- **THEN** se muestra la estimación con un aviso de que puede estar incompleta

### Requirement: Presentación de errores del servicio
Cuando un turno falla, la interfaz SHALL mostrar un aviso sin detalles internos del servicio ni del proveedor: el mensaje del servicio en sus errores 404, 409 y 422 y en sus eventos `error`, y un aviso propio cuando el servicio no responde, tarda más que el timeout de la interfaz, rechaza el envío por su tamaño o devuelve una respuesta inesperada. Tras un fallo, la interfaz MUST NOT mostrar como estimación el texto parcial ni las métricas de un turno anterior, y conserva los turnos completados.

#### Scenario: Servicio caído
- **GIVEN** una sesión creada y un servicio que deja de escuchar en la URL configurada
- **WHEN** el usuario envía el formulario
- **THEN** se muestra un aviso que indica que el servicio no responde y el comando para levantarlo

#### Scenario: Validación del servicio
- **GIVEN** un servicio que responde 422 porque el primer mensaje tiene menos de 50 caracteres
- **WHEN** el usuario envía el formulario
- **THEN** se muestra el mensaje de validación del servicio y no se muestra ninguna estimación

#### Scenario: Proveedor no disponible
- **GIVEN** un servicio que envía un evento `error` con `error_type` `all_providers_failed` y el mensaje «Ningún proveedor de IA está disponible. Inténtalo más tarde.»
- **WHEN** el usuario envía el formulario
- **THEN** se muestra ese mensaje y el panel no muestra métricas de esa petición

#### Scenario: Respuesta inesperada
- **GIVEN** un servicio que responde 500 con un cuerpo que no es JSON
- **WHEN** el usuario envía el formulario
- **THEN** se muestra un aviso genérico de error del servicio

#### Scenario: Timeout de la interfaz
- **GIVEN** un servicio que no termina la estimación dentro del timeout configurado de la interfaz
- **WHEN** el usuario envía el formulario
- **THEN** se muestra un aviso de que el servicio ha tardado demasiado

#### Scenario: Sesión caducada
- **GIVEN** un servicio que responde 404 con `error_type` `session_not_found`, porque la sesión ha caducado o el servicio se ha reiniciado
- **WHEN** el usuario envía el formulario
- **THEN** se muestra el mensaje del servicio y la indicación de empezar una conversación nueva, y la conversación mostrada se conserva

#### Scenario: Sesión ocupada
- **GIVEN** un servicio que responde 409 con `error_type` `session_busy`
- **WHEN** el usuario envía el formulario
- **THEN** se muestra el mensaje del servicio, que pide esperar a la respuesta en curso

#### Scenario: Envío demasiado grande
- **GIVEN** un servicio que responde 413
- **WHEN** el usuario envía el formulario con adjuntos
- **THEN** se muestra un aviso de que el envío supera el tamaño máximo que admite el servicio

#### Scenario: Adjunto rechazado
- **GIVEN** un servicio que responde 422 con un error de tipo `attachment_encrypted` que señala el segundo fichero por su posición
- **WHEN** el usuario envía el formulario con `propuesta.pdf` y `requisitos.pdf`
- **THEN** se muestra el mensaje del servicio precedido del nombre `requisitos.pdf`

### Requirement: Configuración del cliente del servicio
La URL base del servicio y el timeout de la interfaz SHALL leerse de la configuración (`ESTIMATION_API_URL`, por defecto `http://127.0.0.1:8000`, y `ESTIMATION_API_TIMEOUT_S`, por defecto 180 s). Una URL que no sea `http` o `https` o un timeout no positivo MUST hacer fallar la carga de la configuración con un error que nombre la variable.

#### Scenario: Valores por defecto
- **WHEN** se carga la configuración sin esas variables
- **THEN** la URL es `http://127.0.0.1:8000` y el timeout 180 s

#### Scenario: Valor inválido
- **WHEN** `ESTIMATION_API_URL` es `ftp://ejemplo` o `ESTIMATION_API_TIMEOUT_S` es 0
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Privacidad y presentación segura
La interfaz MUST NOT registrar en logs el texto de los mensajes, de los adjuntos ni de las estimaciones, ni conservar el contenido de un adjunto después de enviarlo. MUST NOT interpretar como HTML el contenido de la estimación, que se muestra como Markdown sin HTML, ni cargar las imágenes que ese Markdown referencie, que se muestran como texto, ni dibujar sus bloques de diagrama, que se muestran como código. El mensaje del usuario se muestra como texto.

#### Scenario: HTML en la estimación
- **GIVEN** una estimación del servicio que contiene la etiqueta `<script>`
- **WHEN** se muestra en la interfaz
- **THEN** la etiqueta no se ejecuta ni se interpreta como HTML

#### Scenario: Imagen en la estimación
- **GIVEN** una estimación del servicio que contiene `![plano](https://ejemplo.test/p.png?d=atlas)`
- **WHEN** se muestra en la interfaz, durante el pintado progresivo y al terminar
- **THEN** no se carga ninguna imagen y esa referencia aparece como texto

#### Scenario: Diagrama en la estimación
- **GIVEN** una estimación del servicio con un bloque de código de lenguaje `mermaid` cuyo diagrama referencia una imagen remota
- **WHEN** se muestra en la interfaz, durante el pintado progresivo y al terminar
- **THEN** el bloque se muestra como código sin lenguaje, y no se dibuja ningún diagrama ni se carga ninguna imagen

#### Scenario: Formato en el mensaje del usuario
- **GIVEN** un mensaje del usuario que contiene `<script>` y `![x](https://ejemplo.test/p.png)`
- **WHEN** se muestra en la conversación
- **THEN** aparece tal cual, sin interpretarse como HTML ni como Markdown

#### Scenario: Contenido de los adjuntos no conservado
- **GIVEN** un turno enviado con `propuesta.pdf`
- **WHEN** el servicio lo completa
- **THEN** el estado de la interfaz conserva el nombre del fichero y no su contenido

### Requirement: Sesión de la conversación
La interfaz SHALL crear una sesión en el servicio al abrirse y usarla en todos los turnos de la conversación, sin crear otra al interactuar. Un control «Nueva conversación» SHALL crear una sesión nueva y vaciar la conversación, la memoria y las métricas mostradas. El identificador de la sesión MUST NOT mostrarse completo: solo sus 8 primeros caracteres.

#### Scenario: Sesión creada al abrir
- **GIVEN** un servicio que responde
- **WHEN** se abre la interfaz
- **THEN** el servicio recibe una petición de creación de sesión y ningún turno

#### Scenario: Una sola sesión por conversación
- **GIVEN** una interfaz abierta
- **WHEN** el usuario envía dos turnos
- **THEN** el servicio ha recibido una única creación de sesión y los dos turnos llevan su identificador

#### Scenario: Nueva conversación
- **GIVEN** una conversación con un turno completado
- **WHEN** el usuario pulsa «Nueva conversación»
- **THEN** el servicio recibe otra creación de sesión, y la conversación, la memoria y las métricas mostradas quedan vacías
- **AND** el turno siguiente lleva el identificador de la sesión nueva

#### Scenario: Servicio caído al abrir
- **GIVEN** que no hay ningún servicio escuchando en la URL configurada
- **WHEN** se abre la interfaz
- **THEN** se muestra un aviso que indica que el servicio no responde y el comando para levantarlo, y no se envía ningún turno
- **AND** cuando el servicio vuelve a responder, la siguiente interacción crea la sesión

#### Scenario: Identificador abreviado
- **GIVEN** una sesión creada
- **WHEN** se muestra el panel lateral
- **THEN** aparecen los 8 primeros caracteres del identificador y no el identificador completo

### Requirement: Conversación por turnos
La interfaz SHALL mostrar la conversación en orden: cada mensaje del usuario, con los nombres de sus adjuntos, seguido de la estimación del servicio. Un turno SHALL añadirse a la conversación solo cuando el servicio lo completa. Tras un turno completado, el mensaje y los adjuntos del formulario quedan vacíos y los selectores conservan su valor; tras un fallo, el formulario conserva lo escrito.

#### Scenario: Dos turnos en orden
- **GIVEN** una conversación con un turno completado
- **WHEN** el usuario envía «Seremos tres personas» y el servicio responde
- **THEN** se muestran, en este orden, el primer mensaje, su estimación, «Seremos tres personas» y la estimación nueva

#### Scenario: Adjuntos del mensaje
- **WHEN** el usuario envía un mensaje con `propuesta.pdf` y el servicio responde
- **THEN** el mensaje mostrado nombra `propuesta.pdf` y no muestra su contenido

#### Scenario: Formulario tras un turno completado
- **GIVEN** un formulario con un mensaje, un adjunto y `detail_level` `detailed`
- **WHEN** el servicio completa el turno
- **THEN** el área de texto y el control de adjuntos quedan vacíos y el selector sigue en `detailed`

#### Scenario: Turno fallido
- **GIVEN** una conversación con un turno completado
- **WHEN** el usuario envía otro mensaje y el servicio responde con un error
- **THEN** la conversación sigue mostrando solo el primer turno y el área de texto conserva el mensaje enviado

### Requirement: Memoria del proyecto visible
La interfaz SHALL mostrar en el panel lateral la memoria del proyecto que devuelve el servicio tras cada turno: nombre, equipo, tecnologías, alcance, restricciones y opciones descartadas, indicando los campos que están vacíos. Los valores MUST mostrarse como texto, sin interpretarlos como Markdown ni como HTML.

#### Scenario: Memoria tras un turno
- **GIVEN** un servicio cuyo evento final lleva una memoria con nombre «Atlas», equipo de 3 personas y tecnologías React y Django
- **WHEN** termina el turno
- **THEN** el panel muestra «Atlas», 3 personas, React y Django

#### Scenario: Memoria vacía
- **WHEN** se abre la interfaz
- **THEN** el panel indica que la memoria del proyecto aún no tiene hechos

#### Scenario: Memoria rectificada
- **GIVEN** un panel que muestra Rails entre las tecnologías
- **WHEN** termina un turno cuya memoria lleva Rails solo entre las opciones descartadas
- **THEN** el panel muestra Rails entre las opciones descartadas y no entre las tecnologías

#### Scenario: Valor con formato
- **GIVEN** una memoria cuyo alcance contiene `**urgente**` y `![x](https://ejemplo.test/p.png)`
- **WHEN** se muestra en el panel
- **THEN** el texto aparece tal cual, sin negrita y sin cargar ninguna imagen

### Requirement: Conversación coherente con el servicio
Cuando un envío no termina con el evento final del servicio, la interfaz SHALL consultar el estado de la sesión antes de aceptar otro. Si el servicio ha guardado un turno que la interfaz no ha recibido entero, SHALL avisar de que la conversación mostrada ya no coincide con la del servicio, recomendar una conversación nueva y mostrar la memoria que devuelve el servicio.

#### Scenario: Turno guardado sin respuesta completa
- **GIVEN** una conversación sin turnos, un servicio que corta la respuesta después de varios fragmentos y cuyo estado de la sesión indica `turn_count` 1
- **WHEN** el usuario envía un mensaje
- **THEN** se muestra el error del envío y un aviso de que el servicio ha registrado un turno que no se ha recibido entero
- **AND** el panel muestra la memoria del estado de la sesión

#### Scenario: Fallo sin turno guardado
- **GIVEN** una conversación sin turnos, un servicio que termina el stream con un evento `error` y cuyo estado de la sesión indica `turn_count` 0
- **WHEN** el usuario envía un mensaje
- **THEN** se muestra el error del envío y ningún aviso de desfase

#### Scenario: Envío interrumpido por otra interacción
- **GIVEN** un envío en curso que se interrumpe porque el usuario interactúa con la interfaz, y un servicio cuyo estado de la sesión indica un turno más que los mostrados
- **WHEN** la interfaz vuelve a pintarse
- **THEN** se muestra el aviso de que el servicio ha registrado un turno que no se ha recibido entero

#### Scenario: Turno que se salta un número
- **GIVEN** una conversación sin turnos mostrados
- **WHEN** el servicio completa un turno cuyo evento final lleva `turn` 2
- **THEN** el turno se añade a la conversación y se muestra el aviso de que el servicio ha registrado un turno que no se ha recibido entero
