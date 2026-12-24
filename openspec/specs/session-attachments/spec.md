# session-attachments Specification

## Purpose

Permite adjuntar documentos PDF y Word a un turno de una sesión de estimación: el servicio extrae su texto, lo valida con límites configurables y lo entrega al modelo como datos del proyecto, sin conservar los ficheros.

## Requirements

### Requirement: Adjuntos opcionales en el turno
El turno de una sesión SHALL aceptar un campo `attachments` opcional con uno o varios ficheros PDF o Word (`.docx`). El servicio extrae el texto de cada uno antes de consultar al LLM y lo incluye en el mensaje de usuario de la consulta de estimación, en el orden en que se enviaron. Un turno sin adjuntos se comporta como antes de este cambio.

#### Scenario: Texto de un PDF en la consulta
- **GIVEN** una sesión y un PDF cuyo texto contiene «Integración con el ERP Hermes»
- **WHEN** se envía un turno con ese PDF en `attachments`
- **THEN** la respuesta es 200 y el mensaje de usuario de la consulta de estimación contiene «Integración con el ERP Hermes» dentro del bloque de adjuntos

#### Scenario: Turno sin adjuntos
- **WHEN** se envía un turno sin el campo `attachments`
- **THEN** el mensaje de usuario de la consulta de estimación no contiene ningún bloque de adjuntos

#### Scenario: Varios adjuntos en orden
- **WHEN** se envía un turno con un PDF y un documento Word, en ese orden
- **THEN** el bloque de adjuntos contiene el texto del PDF antes que el del documento Word

#### Scenario: Campo vacío
- **WHEN** se envía un turno cuyo campo `attachments` lleva un valor de texto vacío o de solo espacios, o una parte de fichero sin nombre y sin contenido
- **THEN** la respuesta es 200 y el turno se procesa como un turno sin adjuntos

#### Scenario: Adjunto disponible en el turno siguiente
- **GIVEN** una sesión cuyo primer turno llevaba un PDF
- **WHEN** se envía un segundo turno sin adjuntos
- **THEN** la consulta de estimación lleva el mensaje de usuario del primer turno tal como se envió, con su bloque de adjuntos

### Requirement: Texto de un PDF
De un PDF, el servicio SHALL extraer el texto de todas sus páginas, en orden. El resumen del adjunto informa de cuántas páginas tiene y de cuántas no han dado texto. No hay reconocimiento óptico: no se extrae el texto que solo existe como imagen, ni los valores de los formularios, ni las anotaciones.

#### Scenario: PDF de varias páginas
- **GIVEN** un PDF de 3 páginas, cada una con un texto distinto
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos contiene los tres textos en el orden de las páginas
- **AND** el resumen del adjunto tiene `pages` 3 y `pages_without_text` 0

#### Scenario: PDF con una página sin texto
- **GIVEN** un PDF de 3 páginas cuya segunda página está en blanco
- **WHEN** se envía en un turno
- **THEN** la respuesta es 200 y el resumen del adjunto tiene `pages` 3 y `pages_without_text` 1

### Requirement: Texto de un documento Word
De un `.docx`, el servicio SHALL extraer los párrafos y las tablas del cuerpo, en el orden del documento. Cada fila de una tabla ocupa una línea, con las celdas separadas por ` | `. Se incluye el texto de los controles de contenido, de los hipervínculos y de las inserciones con seguimiento de cambios, y no el texto borrado con seguimiento. No se extraen cabeceras, pies, notas, comentarios ni cuadros de texto.

#### Scenario: Párrafos y tablas en orden
- **GIVEN** un documento Word con el párrafo «Alcance», una tabla con la fila «Módulo» y «Horas», y el párrafo «Fin»
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos contiene, en este orden, «Alcance», una línea `Módulo | Horas` y «Fin»

#### Scenario: Celdas combinadas
- **GIVEN** un documento Word con una fila en la que dos celdas combinadas contienen «Total»
- **WHEN** se envía en un turno
- **THEN** la línea de esa fila contiene «Total» una sola vez

#### Scenario: Controles de contenido y cambios con seguimiento
- **GIVEN** un documento Word con un texto dentro de un control de contenido, un texto insertado con seguimiento de cambios y un texto borrado con seguimiento
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos contiene el texto del control y el texto insertado, y no contiene el texto borrado

#### Scenario: Tabla anidada
- **GIVEN** un documento Word con una tabla en la que una celda contiene otra tabla
- **WHEN** se envía en un turno
- **THEN** el texto de la tabla interior aparece a continuación de la fila que la contiene

#### Scenario: Cabecera no extraída
- **GIVEN** un documento Word con el texto «Confidencial» solo en la cabecera
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos no contiene «Confidencial»

### Requirement: Texto normalizado
El texto extraído SHALL normalizarse con código antes de usarlo: saltos de línea uniformes, sin caracteres de control ni de formato invisibles (se conservan el salto de línea y el tabulador), sin espacios al final de cada línea, con las líneas en blanco consecutivas reducidas a una y sin espacios en los extremos. El resto del texto no se recorta ni se resume.

#### Scenario: Caracteres invisibles
- **GIVEN** un documento cuyo texto contiene un carácter nulo, un espacio de anchura cero y una marca de cambio de dirección de escritura
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos no contiene ninguno de los tres y conserva el resto del texto

#### Scenario: Líneas en blanco repetidas
- **GIVEN** un documento con cinco líneas en blanco seguidas entre dos párrafos
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos separa los dos párrafos con una sola línea en blanco

#### Scenario: Texto íntegro
- **GIVEN** un PDF cuyo texto ocupa 20.000 caracteres
- **WHEN** se envía en un turno
- **THEN** el bloque de adjuntos contiene los 20.000 caracteres

### Requirement: Tipo por extensión y firma
El servicio SHALL admitir solo ficheros cuyo nombre termina en `.pdf` o `.docx`, sin distinguir mayúsculas de minúsculas, y cuyo contenido tiene la firma de ese formato. El `Content-Type` que declara el cliente no se tiene en cuenta. Cualquier otro fichero se rechaza con 422 y el tipo de error `attachment_unsupported_type`.

#### Scenario: PDF con otro Content-Type
- **WHEN** se envía un PDF válido llamado `propuesta.PDF` con el `Content-Type` `text/plain`
- **THEN** la respuesta es 200 y el resumen del adjunto tiene `type` `pdf`

#### Scenario: Extensión no admitida
- **WHEN** se envía un fichero llamado `notas.txt` o `informe.doc`
- **THEN** la respuesta es 422 con el tipo `attachment_unsupported_type` y no se realiza ninguna llamada al LLM

#### Scenario: Contenido que no corresponde a la extensión
- **WHEN** se envía un fichero de texto llamado `propuesta.pdf`, o un PDF llamado `propuesta.docx`
- **THEN** la respuesta es 422 con el tipo `attachment_unsupported_type`

#### Scenario: Fichero sin nombre
- **WHEN** se envía en `attachments` un fichero con contenido y sin nombre
- **THEN** la respuesta es 422 con el tipo `attachment_unsupported_type`

### Requirement: Número y tamaño de los adjuntos
Un turno SHALL llevar como máximo `ATTACHMENTS_MAX_FILES` adjuntos (3 por defecto), cada uno de `ATTACHMENTS_MAX_FILE_BYTES` bytes como máximo (5 MiB por defecto) y ninguno vacío. Lo que no lo cumple se rechaza con 422 y el tipo `too_many_attachments`, `attachment_too_large` o `attachment_empty`. El máximo de 1 MiB por campo del formulario no se aplica a los ficheros.

#### Scenario: Demasiados adjuntos
- **GIVEN** un máximo de 3 adjuntos
- **WHEN** se envía un turno con 4 PDF válidos
- **THEN** la respuesta es 422 con el tipo `too_many_attachments` y el máximo admitido, y no se realiza ninguna llamada al LLM

#### Scenario: Adjunto demasiado grande
- **GIVEN** un máximo de 5 MiB por fichero
- **WHEN** se envía un adjunto de 5 MiB y 1 byte
- **THEN** la respuesta es 422 con el tipo `attachment_too_large` y el máximo admitido

#### Scenario: Adjunto de más de 1 MiB
- **WHEN** se envía un PDF válido de 2 MiB cuyo texto cabe en el presupuesto del turno
- **THEN** la respuesta es 200, no 400

#### Scenario: Adjunto vacío
- **WHEN** se envía un fichero llamado `vacio.pdf` de 0 bytes
- **THEN** la respuesta es 422 con el tipo `attachment_empty`

#### Scenario: Adjuntos desactivados
- **GIVEN** `ATTACHMENTS_MAX_FILES` 0
- **WHEN** se envía un turno con un PDF
- **THEN** la respuesta es 422 con el tipo `too_many_attachments` y un mensaje que indica que el servicio no admite adjuntos
- **AND** un turno sin adjuntos sobre la misma sesión responde 200

### Requirement: PDF que no se puede usar
El servicio SHALL rechazar con 422 un PDF cifrado o protegido, aunque se abra sin contraseña (`attachment_encrypted`); uno con más de `ATTACHMENTS_MAX_PAGES` páginas, 100 por defecto (`attachment_too_many_pages`); y uno que no se puede leer o cuyo análisis supera los límites del servicio: un flujo que ocupa, descomprimido, más de `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` bytes, o un flujo de contenido con más de 300.000 elementos (`attachment_unreadable`).

#### Scenario: PDF cifrado
- **WHEN** se envía un PDF cifrado con contraseña de apertura
- **THEN** la respuesta es 422 con el tipo `attachment_encrypted`

#### Scenario: PDF protegido que se abre sin contraseña
- **WHEN** se envía un PDF protegido solo con contraseña de permisos
- **THEN** la respuesta es 422 con el tipo `attachment_encrypted`

#### Scenario: Demasiadas páginas
- **GIVEN** un máximo de 100 páginas
- **WHEN** se envía un PDF de 101 páginas
- **THEN** la respuesta es 422 con el tipo `attachment_too_many_pages` y el máximo admitido

#### Scenario: PDF dañado
- **WHEN** se envía un fichero llamado `propuesta.pdf` con la firma de un PDF seguida de bytes aleatorios
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`
- **AND** el cuerpo no contiene mensajes de la biblioteca de extracción

#### Scenario: Flujo que se expande demasiado
- **GIVEN** un máximo de 10 MiB de contenido descomprimido
- **WHEN** se envía un PDF de menos de 100 KiB con una página cuyo contenido ocupa 12 MiB descomprimido
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`

#### Scenario: Página con demasiados elementos
- **WHEN** se envía un PDF con una página cuyo contenido tiene 200.000 operaciones de texto, que suman 400.000 elementos
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`

### Requirement: Documento Word que no se puede usar
El servicio SHALL rechazar con 422 un `.docx` que no es un documento Word válido (`attachment_unreadable`) y uno cuyo contenido declara, descomprimido, más de `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` bytes, 10 MiB por defecto (`attachment_package_too_large`). El tamaño se comprueba antes de descomprimir nada, y de ninguna entrada del paquete se descomprime más de lo que declara.

#### Scenario: ZIP que no es un documento Word
- **WHEN** se envía un fichero ZIP con un fichero de texto dentro, llamado `informe.docx`
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`

#### Scenario: Paquete dañado
- **WHEN** se envía un fichero llamado `informe.docx` con la firma de un ZIP seguida de bytes aleatorios
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`

#### Scenario: Contenido descomprimido demasiado grande
- **GIVEN** un máximo de 10 MiB de contenido descomprimido
- **WHEN** se envía un `.docx` de 100 KiB cuyo contenido declara 20 MiB descomprimido
- **THEN** la respuesta es 422 con el tipo `attachment_package_too_large` y el máximo admitido

#### Scenario: Paquete que declara menos de lo que ocupa
- **GIVEN** un máximo de 10 MiB de contenido descomprimido
- **WHEN** se envía un `.docx` de menos de 200 KiB cuyo `word/document.xml` declara 1.000 bytes y se expande a 64 MiB
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`, y el servicio no llega a descomprimir esos 64 MiB

#### Scenario: Paquete con otro método de compresión
- **WHEN** se envía un documento Word válido cuyas entradas están comprimidas con bzip2 o con LZMA
- **THEN** la respuesta es 422 con el tipo `attachment_unreadable`

### Requirement: Adjunto sin texto extraíble
Un adjunto del que no se obtiene ningún texto SHALL rechazarse con 422 y el tipo `attachment_no_text`, con un mensaje que indica que el documento puede estar escaneado. El turno no se procesa con un adjunto vacío.

#### Scenario: PDF escaneado
- **WHEN** se envía un PDF cuyas páginas no tienen texto
- **THEN** la respuesta es 422 con el tipo `attachment_no_text` y no se realiza ninguna llamada al LLM

#### Scenario: Documento Word sin texto
- **WHEN** se envía un documento Word sin texto en el cuerpo
- **THEN** la respuesta es 422 con el tipo `attachment_no_text`

### Requirement: Presupuesto de texto del turno
El texto de `transcript` más el de los adjuntos de un turno MUST NOT superar `ESTIMATION_MAX_TRANSCRIPTION_CHARS` caracteres. El texto de cada adjunto cuenta tal como se inserta en el prompt, ya escapado. Si la suma supera el máximo, el turno se rechaza con 422 y el tipo `attachments_too_long`: el servicio nunca recorta un adjunto para que quepa.

#### Scenario: Adjunto que no cabe
- **GIVEN** un máximo de 60.000 caracteres y un `transcript` de 20.000
- **WHEN** se envía con un PDF cuyo texto ocupa 45.000 caracteres
- **THEN** la respuesta es 422 con el tipo `attachments_too_long` y el máximo admitido
- **AND** no se realiza ninguna llamada al LLM y la sesión no cambia

#### Scenario: Adjunto que cabe justo
- **GIVEN** un máximo de 60.000 caracteres y un `transcript` de 20.000
- **WHEN** se envía con un adjunto cuyo texto ocupa 40.000 caracteres
- **THEN** la respuesta es 200 y el bloque de adjuntos contiene el texto completo

#### Scenario: Varios adjuntos que suman demasiado
- **GIVEN** un máximo de 60.000 caracteres y un `transcript` de 20 caracteres
- **WHEN** se envían dos adjuntos cuyo texto ocupa 35.000 caracteres cada uno
- **THEN** la respuesta es 422 con el tipo `attachments_too_long` y `loc` señala el segundo adjunto

#### Scenario: Texto que crece al escaparse
- **GIVEN** un máximo de 60.000 caracteres
- **WHEN** se envía un adjunto cuyo texto son 20.000 caracteres `<`, que escapados ocupan 80.000
- **THEN** la respuesta es 422 con el tipo `attachments_too_long`

### Requirement: Plazo de extracción
La extracción del texto de todos los adjuntos de un turno SHALL completarse en `ATTACHMENTS_TIMEOUT_S` segundos (10 por defecto). Si no, el turno se rechaza con 422 y el tipo `attachment_timeout`, sin consultar al LLM y sin modificar la sesión. El plazo se comprueba entre adjuntos, páginas y bloques, dentro de cada página de un PDF y mientras la biblioteca de extracción trabaja: ni una página ni la preparación de sus fuentes pueden agotarlo sin límite.

#### Scenario: Documento demasiado lento
- **GIVEN** un plazo de 10 segundos y un PDF cuya segunda página tarda 11 segundos en extraerse, según un reloj controlado
- **WHEN** se envía en un turno
- **THEN** la respuesta es 422 con el tipo `attachment_timeout` y no se realiza ninguna llamada al LLM

#### Scenario: Plazo compartido por los adjuntos
- **GIVEN** un plazo de 10 segundos y dos adjuntos que tardan 6 segundos cada uno, según un reloj controlado
- **WHEN** se envían en un turno
- **THEN** la respuesta es 422 con el tipo `attachment_timeout` y `loc` señala el segundo adjunto

#### Scenario: Una sola página que no termina
- **GIVEN** un plazo de 0,5 segundos y un PDF de una página que repite 2.000 veces un formulario interno de 100.000 operaciones de texto
- **WHEN** se envía en un turno
- **THEN** la respuesta es 422 con el tipo `attachment_timeout` y llega en menos de 10 segundos

#### Scenario: Trabajo de la biblioteca sin puntos de comprobación
- **GIVEN** un plazo de 0,5 segundos y un PDF de una página que declara 40 fuentes, todas con una tabla de 60.000 correspondencias de caracteres, que la biblioteca prepara antes de leer el primer operador de la página
- **WHEN** se envía en un turno
- **THEN** la respuesta es 422 con el tipo `attachment_timeout` y llega en menos de 10 segundos

#### Scenario: Tramos de la biblioteca que no se pueden interrumpir
- **GIVEN** un plazo de 0,5 segundos y un PDF de una página con 12 fuentes, cada una con su propia tabla de caracteres de 4 MiB, que la biblioteca recorre byte a byte sin que ese recorrido se pueda interrumpir
- **WHEN** se envía en un turno
- **THEN** la respuesta es 422 con el tipo `attachment_timeout`
- **AND** la extracción se corta al terminar la tabla en curso cuando vence el plazo, sin recorrer las demás

### Requirement: Extracción sin bloquear el servicio
La extracción SHALL ejecutarse sin detener la atención del resto de peticiones, y el servicio SHALL extraer los adjuntos de 2 turnos a la vez como máximo: los demás turnos con adjuntos esperan a que termine una extracción. Los turnos sin adjuntos no esperan.

#### Scenario: Otras peticiones durante una extracción
- **GIVEN** un turno cuya extracción está en curso
- **WHEN** llega una petición a `GET /health`
- **THEN** responde sin esperar a que termine la extracción

#### Scenario: Tercera extracción en espera
- **GIVEN** dos turnos de sesiones distintas cuya extracción está en curso
- **WHEN** llega un tercer turno con adjuntos para otra sesión
- **THEN** su extracción empieza cuando termina una de las dos anteriores

#### Scenario: Turno sin adjuntos durante las extracciones
- **GIVEN** dos turnos cuya extracción está en curso
- **WHEN** llega un turno sin adjuntos para otra sesión
- **THEN** se procesa sin esperar a las extracciones

### Requirement: Errores de adjuntos sin contenido
Todo rechazo de un adjunto SHALL responder 422 con el formato de los errores de validación del servicio: una lista `detail` con un único error, el primero que se encuentra, con `type`, `msg` en español y `loc`, que señala el campo y, cuando aplica, la posición del adjunto desde 0. El cuerpo MUST NOT contener el nombre ni el contenido de ningún fichero. Un turno rechazado no consulta al LLM ni modifica la sesión.

#### Scenario: Formato del error
- **WHEN** se envían dos adjuntos y el segundo supera el tamaño máximo
- **THEN** la respuesta es 422 y `detail` tiene un único error con `type` `attachment_too_large` y `loc` `["body", "attachments", 1]`

#### Scenario: Sin nombre ni contenido
- **GIVEN** un fichero llamado `ana-perez-contrato.pdf` cuyo contenido incluye «Ana Pérez»
- **WHEN** el turno se rechaza por ese adjunto
- **THEN** el cuerpo del 422 no contiene `ana-perez-contrato` ni «Ana Pérez»

#### Scenario: Sesión intacta
- **GIVEN** una sesión con un turno completado
- **WHEN** se rechaza un turno por un adjunto no válido
- **THEN** no se realiza ninguna llamada al LLM y la sesión conserva `turn_count` 1 y el mismo historial

#### Scenario: Un error por respuesta
- **WHEN** se envían dos adjuntos no válidos
- **THEN** `detail` tiene un único error

### Requirement: Ficheros fuera de su campo
Un fichero enviado en un campo distinto de `attachments` SHALL rechazarse con 422 y el tipo `attachment_misplaced`, y un valor de texto enviado en `attachments`, salvo que esté vacío o solo tenga espacios, con 422 y el tipo `attachment_not_a_file`. El cuerpo del error no devuelve el nombre del fichero, el nombre de un campo desconocido ni el texto enviado.

#### Scenario: Fichero en transcript
- **WHEN** se envía un fichero llamado `acta.pdf` en el campo `transcript`
- **THEN** la respuesta es 422 con el tipo `attachment_misplaced` y el cuerpo no contiene `acta.pdf`

#### Scenario: Fichero en un campo desconocido
- **WHEN** se envía un turno válido con un PDF en un campo llamado `file`
- **THEN** la respuesta es 422 con el tipo `attachment_misplaced`, en lugar de ignorar el fichero

#### Scenario: Texto en attachments
- **WHEN** se envía un turno cuyo campo `attachments` lleva el texto «hola»
- **THEN** la respuesta es 422 con el tipo `attachment_not_a_file` y el cuerpo no contiene «hola»

### Requirement: Tamaño máximo del cuerpo de un turno
El servicio SHALL rechazar con 413 un turno cuyo cuerpo declara más de 32 MiB, o cuyo formulario los supera al leerlo. Si el cuerpo declara su tamaño, el 413 se adelanta a cualquier otra comprobación, incluidas la del formulario ilegible y la de existencia de la sesión; si no lo declara, un cuerpo que no se puede leer como formulario es antes un 400. El 413 no consulta al LLM ni modifica ninguna sesión, y el formato de su cuerpo no forma parte del contrato.

#### Scenario: Cuerpo declarado demasiado grande
- **WHEN** se envía un turno cuya cabecera `Content-Length` declara más de 32 MiB
- **THEN** la respuesta es 413 y no se realiza ninguna llamada al LLM

#### Scenario: Antes que la sesión inexistente
- **WHEN** se envía a un UUID desconocido un formulario de más de 32 MiB
- **THEN** la respuesta es 413, no 404

#### Scenario: Formulario sin tamaño declarado
- **WHEN** se envía un formulario multipart de más de 32 MiB sin cabecera `Content-Length`
- **THEN** la respuesta es 413

#### Scenario: Cuerpo que no es un formulario
- **WHEN** se envía un cuerpo JSON cuya cabecera `Content-Length` declara más de 32 MiB
- **THEN** la respuesta es 413, no 400

#### Scenario: Turno dentro del tamaño máximo
- **GIVEN** los límites por defecto
- **WHEN** se envía un turno con 3 adjuntos de 5 MiB cada uno
- **THEN** la respuesta no es 413

### Requirement: Resumen de los adjuntos en la respuesta
La respuesta 200 de un turno SHALL incluir `attachments`: una lista, en el orden de envío, con un elemento por adjunto usado. Cada uno lleva `filename` (el nombre saneado), `type` (`pdf` o `docx`), `pages` y `pages_without_text` (nulos en un documento Word) y `chars` (los caracteres que su texto ocupa en el prompt, ya escapado). Sin adjuntos, la lista está vacía.

#### Scenario: Resumen de un PDF y un documento Word
- **WHEN** se completa un turno con un PDF de 2 páginas llamado `propuesta.pdf` y un documento Word llamado `anexo.docx`
- **THEN** `attachments` tiene dos elementos en ese orden: el primero con `filename` `propuesta.pdf`, `type` `pdf`, `pages` 2 y `pages_without_text` 0, y el segundo con `filename` `anexo.docx`, `type` `docx` y `pages` y `pages_without_text` nulos
- **AND** el `chars` de cada uno es la longitud de su texto en el bloque de adjuntos

#### Scenario: Sin adjuntos
- **WHEN** se completa un turno sin adjuntos
- **THEN** `attachments` es una lista vacía

#### Scenario: Turno con adjunto servido por la caché
- **GIVEN** dos sesiones nuevas y un primer turno con un PDF ya completado en la primera
- **WHEN** se envía a la segunda el mismo mensaje con el mismo PDF y los mismos parámetros
- **THEN** la respuesta tiene `cache_hit` verdadero y `attachments` describe el PDF

### Requirement: Nombre de fichero saneado
El nombre de un adjunto MUST sanearse antes de usarlo en el prompt o en la respuesta: solo el último componente de la ruta, en una línea, sin `<`, `>`, `&`, comillas ni caracteres de control o invisibles, sin espacios repetidos y con 100 caracteres como máximo, conservando la extensión. Si no queda nada antes de la extensión, se usa `adjunto`.

#### Scenario: Ruta y símbolos
- **WHEN** se envía un PDF válido con el nombre `..\..\informes/Plan <v2> & "anexos".pdf`
- **THEN** su `filename` es `Plan v2 anexos.pdf` en la respuesta y en el bloque de adjuntos

#### Scenario: Nombre largo
- **WHEN** se envía un documento Word válido cuyo nombre tiene 300 caracteres y termina en `.docx`
- **THEN** su `filename` tiene 100 caracteres y termina en `.docx`

#### Scenario: Letras acentuadas
- **WHEN** se envía un PDF válido llamado `propuesta año 2027.pdf`
- **THEN** su `filename` es `propuesta año 2027.pdf`

#### Scenario: Nombre que queda vacío
- **WHEN** se envía un PDF válido llamado `<>.pdf`
- **THEN** su `filename` es `adjunto.pdf`

### Requirement: Configuración de los adjuntos
Los límites SHALL leerse de la configuración: `ATTACHMENTS_MAX_FILES` (entre 0 y 5), `ATTACHMENTS_MAX_FILE_BYTES`, `ATTACHMENTS_MAX_PAGES`, `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` y `ATTACHMENTS_TIMEOUT_S` (los cuatro, mayores que 0). El producto de los dos primeros MUST NOT superar 31 MiB, para que un turno válido quepa en el tamaño máximo del cuerpo. Un valor no válido impide cargar la configuración.

#### Scenario: Valores por defecto
- **GIVEN** un entorno sin variables de adjuntos
- **WHEN** se carga la configuración
- **THEN** los límites son 3 ficheros, 5.242.880 bytes por fichero, 100 páginas, 10.485.760 bytes descomprimidos y 10 segundos

#### Scenario: Valor fuera de rango
- **WHEN** `ATTACHMENTS_MAX_FILES` es 6 o -1, o `ATTACHMENTS_MAX_PAGES`, `ATTACHMENTS_MAX_FILE_BYTES`, `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` o `ATTACHMENTS_TIMEOUT_S` es 0
- **THEN** la carga de la configuración falla con un error que nombra la variable

#### Scenario: Límites que no caben en el cuerpo
- **WHEN** `ATTACHMENTS_MAX_FILES` es 5 y `ATTACHMENTS_MAX_FILE_BYTES` es 10.485.760
- **THEN** la carga de la configuración falla con un error que nombra las dos variables

### Requirement: Registro de los adjuntos sin nombre ni contenido
El servicio SHALL registrar `session_attachments_extracted` al extraer los adjuntos de un turno, con el número de ficheros, sus tipos, bytes, páginas, caracteres y duración, y `session_attachments_rejected`, en nivel WARNING, al rechazar un adjunto, con el motivo, su posición y, si no se puede leer, la clase del error, nunca su mensaje. Los eventos MUST NOT contener nombres de fichero ni texto de los documentos. Los avisos de las bibliotecas de extracción no se registran.

#### Scenario: Extracción registrada
- **GIVEN** un PDF llamado `ana-perez-contrato.pdf` cuyo texto contiene «Ana Pérez»
- **WHEN** se completa un turno con ese adjunto
- **THEN** se emite `session_attachments_extracted` con `files` 1, `types` con `pdf`, `bytes`, `pages`, `chars` y `duration_ms`
- **AND** ningún registro contiene `ana-perez-contrato` ni «Ana Pérez»

#### Scenario: Rechazo registrado
- **WHEN** se rechaza un turno cuyo único adjunto es un PDF cifrado
- **THEN** se emite `session_attachments_rejected` en nivel WARNING con `reason` `attachment_encrypted` e `index` 0

#### Scenario: Adjunto ilegible registrado con la clase del error
- **WHEN** se rechaza un turno por un PDF dañado
- **THEN** se emite `session_attachments_rejected` con `reason` `attachment_unreadable` y un campo `error` con el nombre de la clase de la excepción
- **AND** el evento no contiene el mensaje de la excepción

#### Scenario: Avisos de la biblioteca de PDF
- **GIVEN** el registro en DEBUG y un PDF dañado que hace que la biblioteca de extracción emita avisos
- **WHEN** se envía en un turno
- **THEN** ninguna línea de la salida procede de la biblioteca de extracción

#### Scenario: Turno sin adjuntos
- **WHEN** se completa un turno sin adjuntos
- **THEN** no se emite ninguno de los dos eventos

### Requirement: Ficheros no conservados
El servicio MUST NOT guardar los ficheros recibidos: los lee durante la petición y los descarta al terminarla. De un adjunto solo se conservan su texto, dentro del mensaje del turno en el historial de la sesión, con la misma caducidad y los mismos límites que el resto del historial, y los hechos que la memoria del proyecto extraiga de él. El estado de la sesión devuelve esa memoria, nunca el texto del adjunto.

#### Scenario: Estado de la sesión sin el texto del adjunto
- **GIVEN** una sesión con un turno completado que llevaba un PDF con el texto «Integración con el ERP Hermes», y una extracción de la memoria que no devuelve cambios
- **WHEN** se consulta `GET /api/v1/sessions/{session_id}`
- **THEN** el cuerpo no contiene «Integración con el ERP Hermes» ni el nombre del fichero

#### Scenario: Turno rechazado
- **GIVEN** una sesión con un turno completado
- **WHEN** se rechaza un turno con adjuntos
- **THEN** el historial de la sesión no cambia: `history_turns` sigue siendo 1

#### Scenario: Turno descartado por la ventana
- **GIVEN** `SESSION_MAX_TURNS` 2 y una sesión cuyo primer turno llevaba un PDF con el texto «Integración con el ERP Hermes»
- **WHEN** se completan dos turnos más sin adjuntos y se envía un cuarto
- **THEN** la consulta de estimación del cuarto turno no contiene el bloque de adjuntos del primero
