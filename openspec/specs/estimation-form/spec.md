# estimation-form Specification

## Purpose

Interfaz web del estimador: una conversación por turnos sobre un mismo proyecto. Permite pegar la transcripción de una reunión, adjuntar documentos, elegir el tipo de proyecto, el nivel de detalle y el formato de salida, afinar la estimación en turnos sucesivos y ver la memoria del proyecto y las métricas de cada turno, a través del servicio HTTP y sin herramientas HTTP ni API keys en el navegador.

## Requirements

### Requirement: Formulario de estimación
El sistema SHALL ofrecer una interfaz web, lanzable con un único comando desde la raíz del proyecto, con un área de texto para la transcripción, un selector para cada parámetro de la estimación (`project_type`, `detail_level`, `output_format`) con etiquetas legibles en español y un botón para enviar. Cada selector SHALL ofrecer exactamente los valores admitidos por el servicio y tener un valor seleccionado por defecto.

#### Scenario: Controles del formulario
- **WHEN** se abre la interfaz
- **THEN** se muestran el área de texto, los tres selectores con sus cuatro, tres y tres opciones y el botón de envío, y no se ha llamado al servicio

#### Scenario: Etiquetas legibles
- **WHEN** se despliega el selector de tipo de proyecto
- **THEN** las opciones se muestran en español (por ejemplo, «Aplicación móvil») y se envía el valor del contrato (`mobile_app`)

### Requirement: Estimación a través del servicio HTTP
Al enviar el formulario, la interfaz SHALL llamar al endpoint de estimación en streaming del servicio configurado con la transcripción y los tres parámetros elegidos, y mostrar la estimación como Markdown a medida que llegan los fragmentos. Al terminar, la estimación mostrada SHALL ser la del evento final del servicio. La interfaz MUST NOT llamar directamente a ningún proveedor de LLM ni necesitar sus API keys.

#### Scenario: Estimación correcta
- **GIVEN** un servicio que responde con una estimación en varios fragmentos y un evento final
- **WHEN** el usuario pega una transcripción, elige `data_pipeline`, `detailed` y `phases_table` y envía el formulario
- **THEN** el servicio recibe un cuerpo con esa transcripción y esos tres valores, y la interfaz muestra la estimación completa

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
- **THEN** se muestra un aviso que pide la transcripción y no se llama al servicio

### Requirement: Métricas de la última estimación
Tras una estimación correcta, la interfaz SHALL mostrar en un panel lateral los datos del evento final de esa respuesta: proveedor y modelo, si respondió el respaldo, si salió de la caché, la versión del prompt, los tokens de entrada y de salida, la latencia, el coste en USD (o «n/d» si es nulo), el motivo de finalización y el identificador de la petición. Sin estimaciones todavía, el panel SHALL indicarlo en lugar de mostrar métricas.

#### Scenario: Métricas de la respuesta
- **GIVEN** un servicio que responde con `provider` `anthropic`, `model` `claude-haiku-5-5`, `prompt_version` `v3`, 4.000 tokens de entrada, 1.500 de salida y un coste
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
Cuando la estimación falla, la interfaz SHALL mostrar un aviso sin detalles internos del servicio ni del proveedor: el mensaje que devuelve el servicio en sus errores 422 y en sus eventos `error`, y un aviso propio cuando el servicio no responde, tarda más que el timeout de la interfaz o devuelve una respuesta inesperada. Tras un fallo, la interfaz MUST NOT seguir mostrando la estimación ni las métricas de un envío anterior.

#### Scenario: Servicio caído
- **GIVEN** que no hay ningún servicio escuchando en la URL configurada
- **WHEN** el usuario envía el formulario
- **THEN** se muestra un aviso que indica que el servicio no responde y el comando para levantarlo

#### Scenario: Validación del servicio
- **GIVEN** un servicio que responde 422 porque la transcripción tiene menos de 50 caracteres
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

### Requirement: Configuración del cliente del servicio
La URL base del servicio y el timeout de la interfaz SHALL leerse de la configuración (`ESTIMATION_API_URL`, por defecto `http://127.0.0.1:8000`, y `ESTIMATION_API_TIMEOUT_S`, por defecto 180 s). Una URL que no sea `http` o `https` o un timeout no positivo MUST hacer fallar la carga de la configuración con un error que nombre la variable.

#### Scenario: Valores por defecto
- **WHEN** se carga la configuración sin esas variables
- **THEN** la URL es `http://127.0.0.1:8000` y el timeout 180 s

#### Scenario: Valor inválido
- **WHEN** `ESTIMATION_API_URL` es `ftp://ejemplo` o `ESTIMATION_API_TIMEOUT_S` es 0
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Privacidad y presentación segura
La interfaz MUST NOT registrar en logs el texto de las transcripciones ni de las estimaciones, y MUST NOT interpretar como HTML el contenido de la estimación, que se muestra como Markdown sin HTML.

#### Scenario: HTML en la estimación
- **GIVEN** una estimación del servicio que contiene la etiqueta `<script>`
- **WHEN** se muestra en la interfaz
- **THEN** la etiqueta no se ejecuta ni se interpreta como HTML
