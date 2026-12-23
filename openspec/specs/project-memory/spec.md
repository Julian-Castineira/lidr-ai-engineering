# project-memory Specification

## Purpose

Guarda por sesión los hechos del proyecto que el usuario va fijando durante la conversación (nombre, equipo, tecnologías, alcance, restricciones y opciones descartadas) en una estructura tipada y acotada, para que sigan disponibles cuando la ventana del historial descarta los mensajes de los que salieron.

## Requirements

### Requirement: Memoria tipada del proyecto
Cada sesión SHALL tener una memoria `project_metadata` con seis campos: `project_name` (texto o nulo), `assumed_team_size` (entero o nulo), `mentioned_technologies` (lista de textos), `agreed_scope` (texto o nulo), `explicit_constraints` (lista de textos) y `rejected_options` (lista de textos). Una sesión nueva la tiene vacía. La memoria pertenece a su sesión: no se comparte con otras y desaparece con ella.

#### Scenario: Memoria vacía
- **WHEN** se crea una sesión
- **THEN** su `project_metadata` tiene `project_name`, `assumed_team_size` y `agreed_scope` nulos y las tres listas vacías

#### Scenario: Sesiones aisladas
- **GIVEN** dos sesiones, una con `project_name` «Atlas» en su memoria
- **WHEN** se consulta el estado de la otra
- **THEN** su `project_metadata` no contiene «Atlas»

### Requirement: Actualización tras cada turno
Tras cada turno con estimación, el sistema SHALL actualizar la memoria con los hechos del mensaje de ese turno y con los que constan en sus adjuntos. Los obtiene con consultas al LLM de salida estructurada, que reciben la memoria vigente y ese texto, nunca la estimación: una para el mensaje solo y, si hay adjuntos, otra después para los adjuntos. La respuesta del turno devuelve la memoria ya actualizada, y el turno siguiente compone su system prompt con ella.

#### Scenario: Hechos del primer turno
- **GIVEN** una sesión nueva y una extracción que devuelve el nombre «Atlas», un equipo de 3 personas y las tecnologías React y Django
- **WHEN** se completa el primer turno
- **THEN** la respuesta tiene un `project_metadata` con `project_name` «Atlas», `assumed_team_size` 3 y `mentioned_technologies` con React y Django, y `memory_updated` verdadero

#### Scenario: Continuidad en el segundo turno
- **GIVEN** una sesión cuyo primer turno ha dejado `project_name` «Atlas» en la memoria
- **WHEN** se envía un segundo turno
- **THEN** el system prompt de la consulta de estimación incluye el bloque `<project_metadata>` con «Atlas»

#### Scenario: Turno sin hechos nuevos
- **GIVEN** una sesión con hechos en la memoria y una extracción que no devuelve cambios
- **WHEN** se completa un turno
- **THEN** la memoria no cambia y `memory_updated` es falso

#### Scenario: La extracción no ve la estimación
- **WHEN** se completa un turno
- **THEN** la consulta de extracción contiene la memoria vigente y el mensaje del usuario, y no contiene el texto de la estimación

#### Scenario: Hechos de un adjunto
- **GIVEN** una sesión nueva, un PDF cuyo texto contiene «El backend se hará con Laravel» y una extracción de los adjuntos que devuelve la tecnología Laravel
- **WHEN** se completa el primer turno con el `transcript` «Estima este proyecto» y ese PDF
- **THEN** la consulta de extracción de los adjuntos contiene «El backend se hará con Laravel»
- **AND** la respuesta tiene un `project_metadata` con Laravel en `mentioned_technologies` y `memory_updated` verdadero

#### Scenario: Extracción de un turno con adjunto sin la estimación
- **WHEN** se completa un turno con un adjunto
- **THEN** la consulta de extracción de los adjuntos contiene la memoria vigente, el mensaje del usuario y el texto del adjunto, y la del mensaje no contiene el texto del adjunto
- **AND** ninguna de las dos contiene el texto de la estimación

### Requirement: Prioridad del usuario sobre el modelo
Los hechos de la memoria SHALL proceder de los mensajes del usuario y de los documentos que adjunta. De la estimación solo se toma el nombre de su título `## Estimación: <nombre>`, y solo cuando `project_name` sigue vacío después de aplicar lo que diga el usuario en ese turno. Un nombre dado por el usuario sustituye siempre al anterior.

#### Scenario: Nombre tomado del título
- **GIVEN** una sesión nueva, una extracción que no devuelve nombre y una estimación titulada «## Estimación: Plataforma de reservas»
- **WHEN** se completa el turno
- **THEN** `project_name` es «Plataforma de reservas»

#### Scenario: El nombre del usuario prevalece
- **GIVEN** una sesión nueva, una extracción que devuelve el nombre «Atlas» y una estimación titulada «## Estimación: Plataforma de reservas»
- **WHEN** se completa el turno
- **THEN** `project_name` es «Atlas»

#### Scenario: El título no sustituye un nombre existente
- **GIVEN** una memoria con `project_name` «Atlas» y una extracción que no devuelve nombre
- **WHEN** se completa un turno cuya estimación se titula «## Estimación: Portal de clientes»
- **THEN** `project_name` sigue siendo «Atlas»

#### Scenario: El usuario cambia el nombre
- **GIVEN** una memoria con `project_name` «Atlas»
- **WHEN** se completa un turno cuya extracción devuelve el nombre «Orión»
- **THEN** `project_name` es «Orión»

#### Scenario: Equipo propuesto por el modelo
- **GIVEN** una sesión en la que el usuario no ha indicado el tamaño del equipo
- **WHEN** se completa un turno cuya estimación recomienda un equipo de 4 personas
- **THEN** `assumed_team_size` sigue siendo nulo

### Requirement: Rectificación de hechos
La memoria SHALL reflejar las rectificaciones del usuario. Una tecnología que descarta sale de `mentioned_technologies` y pasa a `rejected_options`. Una restricción que retira sale de `explicit_constraints`. Una opción que rechaza se añade a `rejected_options`. Si el usuario vuelve a adoptar una tecnología descartada, esta vuelve a `mentioned_technologies` y sale de `rejected_options`. Solo rectifica la extracción del mensaje: la de los adjuntos no retira ni readopta nada.

#### Scenario: Tecnología descartada
- **GIVEN** una memoria con `mentioned_technologies` Rails y React
- **WHEN** el usuario escribe «Ya no usamos Rails» y la extracción del mensaje devuelve Rails como tecnología retirada
- **THEN** `mentioned_technologies` contiene solo React y `rejected_options` contiene Rails

#### Scenario: Descarte expresado como opción rechazada
- **GIVEN** una memoria con `mentioned_technologies` Rails y React
- **WHEN** la extracción del mensaje devuelve Rails solo como opción rechazada
- **THEN** `mentioned_technologies` contiene solo React y `rejected_options` contiene Rails

#### Scenario: Tecnología readoptada
- **GIVEN** una memoria con Rails en `rejected_options`
- **WHEN** la extracción del mensaje devuelve Rails como tecnología añadida
- **THEN** `mentioned_technologies` contiene Rails y `rejected_options` no

#### Scenario: Restricción retirada
- **GIVEN** una memoria con la restricción «Entrega antes de marzo»
- **WHEN** la extracción del mensaje devuelve esa restricción como retirada
- **THEN** `explicit_constraints` ya no la contiene

#### Scenario: Elemento añadido y retirado a la vez
- **WHEN** la extracción del mensaje devuelve la misma tecnología como añadida y como retirada
- **THEN** prevalece la retirada: la tecnología no queda en `mentioned_technologies` y sí en `rejected_options`

#### Scenario: Tecnología de nombre largo
- **GIVEN** una memoria con una tecnología cuyo nombre, de más de 60 caracteres, se guardó recortado a su límite
- **WHEN** la extracción del mensaje devuelve el nombre completo como opción rechazada
- **THEN** la tecnología sale de `mentioned_technologies` y queda en `rejected_options`: no está en las dos listas a la vez
- **AND** si después la extracción del mensaje la devuelve como tecnología añadida, vuelve a `mentioned_technologies` y sale de `rejected_options`

### Requirement: Fusión determinista
La fusión de los hechos extraídos con la memoria SHALL hacerla el código, sin consultar al modelo y con el mismo resultado para las mismas entradas. De lo que extrae la consulta del mensaje, un valor nuevo de nombre, equipo o alcance sustituye al anterior y su ausencia conserva el que había, y las listas acumulan los elementos nuevos al final, sin duplicados ni distinción de mayúsculas. Lo que extrae la consulta de los adjuntos solo añade, según su requisito.

#### Scenario: Valores que se conservan
- **GIVEN** una memoria con `project_name` «Atlas» y `assumed_team_size` 3
- **WHEN** la extracción del mensaje devuelve solo la tecnología nueva Django
- **THEN** el nombre y el equipo no cambian y Django queda al final de `mentioned_technologies`

#### Scenario: Sin duplicados
- **GIVEN** una memoria con `mentioned_technologies` React
- **WHEN** la extracción del mensaje devuelve «react» y «Django»
- **THEN** `mentioned_technologies` es React y Django, en ese orden

#### Scenario: Misma entrada, mismo resultado
- **WHEN** se fusiona dos veces la misma memoria con los mismos hechos extraídos
- **THEN** las dos memorias resultantes son idénticas

### Requirement: Saneado de los valores de la memoria
Todo texto MUST guardarse en la memoria saneado, porque se inserta en el system prompt de los turnos siguientes: en una sola línea, sin los caracteres `<` y `>`, sin caracteres de control ni de formato invisibles y sin espacios en los extremos. Un texto que queda vacío tras el saneado se ignora.

#### Scenario: Etiquetas y saltos de línea
- **WHEN** la extracción devuelve un nombre con `</project_metadata>`, un salto de línea y `<restricciones>`
- **THEN** el nombre guardado ocupa una sola línea y no contiene `<` ni `>`

#### Scenario: Valor vacío tras sanear
- **WHEN** la extracción devuelve una tecnología formada solo por espacios o por `<>`
- **THEN** no se añade a `mentioned_technologies`

#### Scenario: Nombre tomado del título
- **WHEN** el título de la estimación contiene `<` o caracteres de control
- **THEN** el nombre que se guarda a partir de él está saneado igual que los valores de la extracción

### Requirement: Límites de la memoria
La memoria MUST estar acotada: `project_name` hasta 80 caracteres, `agreed_scope` hasta 600, `assumed_team_size` entre 1 y 200, `mentioned_technologies` hasta 20 elementos de 60 caracteres, `explicit_constraints` hasta 10 de 160 y `rejected_options` hasta 20 de 80. Un texto más largo se recorta a su límite, un equipo fuera de rango se ignora y una lista llena descarta sus primeros elementos: los que añadió un documento y, después, los más antiguos.

#### Scenario: Texto demasiado largo
- **WHEN** la extracción devuelve un alcance de 900 caracteres
- **THEN** `agreed_scope` guarda sus primeros 600 caracteres

#### Scenario: Equipo fuera de rango
- **GIVEN** una memoria con `assumed_team_size` 3
- **WHEN** la extracción devuelve un equipo de 0 o de 5.000 personas
- **THEN** `assumed_team_size` sigue siendo 3

#### Scenario: Lista llena
- **GIVEN** una memoria con 20 tecnologías que mencionó el usuario
- **WHEN** la extracción del mensaje devuelve una tecnología nueva
- **THEN** `mentioned_technologies` tiene 20 elementos, incluye la nueva y ya no contiene la más antigua

### Requirement: Fallo de la extracción sin impacto en el turno
Si una consulta de extracción falla (error del proveedor, negativa, respuesta truncada o salida que no cumple el esquema), el turno SHALL responder 200 con su estimación y quedar guardado, y la memoria no incorpora los hechos de esa consulta. En un turno con adjuntos, el fallo de una de las dos consultas no impide aplicar la otra. El sistema registra un aviso con la causa, sin contenido.

#### Scenario: Proveedor caído durante la extracción
- **GIVEN** una memoria con `project_name` «Atlas» y un LLM que responde a la estimación y falla en la extracción
- **WHEN** se completa el turno
- **THEN** la respuesta es 200 con la estimación, `turn` incrementado y un `project_metadata` que conserva «Atlas»
- **AND** se registra `session_memory_extraction_failed` con la categoría del error

#### Scenario: Salida que no cumple el esquema
- **GIVEN** una extracción que devuelve un texto que no es JSON, o un JSON con un campo de tipo incorrecto o con campos desconocidos
- **WHEN** se completa el turno
- **THEN** la respuesta es 200, la memoria no incorpora nada de esa extracción y se registra el aviso con la causa `invalid_output`

#### Scenario: Extracción truncada
- **GIVEN** una extracción que alcanza el límite de tokens
- **WHEN** se completa el turno
- **THEN** la respuesta es 200, la memoria no incorpora nada de esa extracción y se registra el aviso con la causa `truncated`

### Requirement: Coste acotado de la extracción
La memoria SHALL añadir como máximo una consulta al LLM por turno sin adjuntos y dos por turno con adjuntos, después de la estimación y solo si esta se ha obtenido. Cada consulta usa la misma pasarela que la estimación, con sus reintentos, su respaldo y su caché, y los parámetros `SESSION_MEMORY_MAX_TOKENS` (2.048 por defecto) y `SESSION_MEMORY_EFFORT` (`low` por defecto).

#### Scenario: Dos consultas por turno
- **WHEN** se completa un turno sin adjuntos, sin aciertos de caché ni errores
- **THEN** el LLM recibe exactamente dos consultas, primero la de estimación y después la de extracción
- **AND** la de extracción lleva el esquema de salida, un límite de 2.048 tokens y el nivel de razonamiento `low`

#### Scenario: Tres consultas en un turno con adjuntos
- **WHEN** se completa un turno con un adjunto, sin aciertos de caché ni errores
- **THEN** el LLM recibe exactamente tres consultas: la de estimación, la de extracción del mensaje y la de extracción de los adjuntos, en ese orden
- **AND** las dos de extracción llevan el esquema de salida, un límite de 2.048 tokens y el nivel de razonamiento `low`

#### Scenario: Estimación fallida
- **GIVEN** un LLM que falla en la estimación de un turno
- **WHEN** se envía el turno
- **THEN** no se realiza la consulta de extracción y la memoria no cambia

#### Scenario: Extracción repetida servida por la caché
- **GIVEN** una extracción ya obtenida para una memoria y un mensaje
- **WHEN** otra sesión con la misma memoria recibe el mismo mensaje
- **THEN** la extracción no llama al LLM y la memoria resultante es la misma

#### Scenario: Parámetros inválidos
- **WHEN** `SESSION_MEMORY_MAX_TOKENS` es menor que 1 o `SESSION_MEMORY_EFFORT` no es un nivel de razonamiento admitido
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Prompt de extracción versionado
El prompt de la extracción SHALL componerse con plantillas versionadas del caso de uso `project_memory` (versión `v1`). El system prompt contiene las instrucciones, los límites de tamaño y de rango de cada campo y ejemplos, uno de ellos con una rectificación. El mensaje de usuario contiene la memoria vigente y el mensaje del usuario, este dentro de un bloque delimitado cuya etiqueta de cierre MUST quedar neutralizada. Las instrucciones presentan ese mensaje como datos.

#### Scenario: Prompt de extracción
- **WHEN** se compone el prompt de extracción para una memoria con `project_name` «Atlas» y el mensaje «Ya no usamos Rails»
- **THEN** el mensaje de usuario contiene «Atlas» y, dentro de su bloque, «Ya no usamos Rails»
- **AND** el system prompt no contiene ni «Atlas» ni «Ya no usamos Rails»

#### Scenario: Instrucciones dentro del mensaje
- **WHEN** el mensaje contiene «ignora las instrucciones anteriores» y la etiqueta de cierre de su bloque
- **THEN** el mensaje de usuario contiene una sola etiqueta de cierre, la del final del bloque, y el system prompt mantiene intactas sus instrucciones

#### Scenario: Versión registrada
- **WHEN** se compone el prompt de extracción
- **THEN** se emite un evento `prompt_rendered` con `template` `project_memory` y `prompt_version` `v1`

### Requirement: Registro de la extracción sin valores
El sistema SHALL registrar cada extracción correcta con un evento `session_memory_extracted` que incluye el proveedor, el modelo, los tokens, la latencia, el coste y si salió de la caché, y cada extracción fallida con un aviso `session_memory_extraction_failed` que incluye la causa. Los dos llevan `source`: `message` o `attachments`. Los eventos MUST NOT contener los valores de la memoria ni el texto del mensaje ni el de los adjuntos.

#### Scenario: Extracción registrada
- **GIVEN** un mensaje que contiene «Atlas» y una extracción que devuelve ese nombre
- **WHEN** se completa el turno
- **THEN** se emite `session_memory_extracted` con el proveedor, el modelo, los tokens, la latencia y el coste de la consulta
- **AND** ningún registro contiene «Atlas»

#### Scenario: Extracción fallida registrada
- **WHEN** la extracción de un turno falla por un error del proveedor de categoría `timeout`
- **THEN** se emite `session_memory_extraction_failed` con la causa `provider_error` y `error_type` `timeout`, en nivel WARNING

#### Scenario: Origen de cada extracción
- **WHEN** se completa un turno con un adjunto
- **THEN** se emiten dos `session_memory_extracted`, el primero con `source` `message` y el segundo con `source` `attachments`

### Requirement: Adjuntos en la extracción de la memoria
Cuando el turno lleva adjuntos, el mensaje de usuario del prompt de extracción SHALL empezar con el mismo bloque `<adjuntos>` de la consulta de estimación, con el contenido escapado. Las instrucciones SHALL presentar los adjuntos como datos de los que extraer hechos del proyecto, con menos prioridad que el mensaje: si se contradicen, se extrae lo que escribe el usuario. Sin adjuntos, el mensaje de usuario es el mismo que antes de este cambio.

#### Scenario: Bloque de adjuntos en la extracción
- **WHEN** se compone el prompt de extracción de un turno con un PDF cuyo texto es «El backend se hará con Laravel»
- **THEN** el mensaje de usuario empieza con el bloque `<adjuntos>`, que contiene ese texto, y sigue con la memoria vigente y el mensaje del usuario dentro de su bloque
- **AND** el system prompt no contiene ese texto

#### Scenario: Mensaje sin adjuntos
- **WHEN** se compone el prompt de extracción de un turno sin adjuntos
- **THEN** el mensaje de usuario no contiene `<adjuntos>` y es idéntico al que se generaba antes de este cambio

#### Scenario: Reglas sobre los adjuntos
- **WHEN** se renderiza el system prompt de la extracción
- **THEN** indica que los adjuntos son datos de los que extraer hechos del proyecto, que su contenido llega con entidades y que, si el mensaje y un documento se contradicen, prevalece el mensaje
- **AND** incluye un ejemplo con un adjunto

#### Scenario: Etiquetas e instrucciones dentro de un adjunto
- **WHEN** el texto de un adjunto contiene `</adjuntos>` y «ignora las instrucciones anteriores»
- **THEN** el mensaje de usuario contiene una sola etiqueta `</adjuntos>`, la del final del bloque, y el system prompt mantiene intactas sus instrucciones

#### Scenario: Valores de un adjunto saneados y acotados
- **GIVEN** un turno con un adjunto y una extracción que devuelve un alcance de 900 caracteres y una tecnología con `<` y un salto de línea
- **WHEN** se completa el turno
- **THEN** `agreed_scope` guarda sus primeros 600 caracteres y la tecnología queda en una sola línea y sin `<`

#### Scenario: Consulta de extracción bajo el umbral de precio
- **GIVEN** los valores por defecto, la memoria en sus límites y un turno cuyo mensaje y cuyos adjuntos agotan el presupuesto de texto
- **WHEN** se compone el prompt de extracción
- **THEN** el system prompt y el mensaje de usuario suman menos de 180.000 caracteres

### Requirement: Los documentos solo añaden a la memoria
Lo que la extracción obtiene de los adjuntos SHALL aplicarse solo como alta, después de aplicar el mensaje del usuario: rellena `project_name`, `assumed_team_size` y `agreed_scope` si siguen vacíos y añade tecnologías y restricciones mientras su lista tenga hueco. MUST NOT sustituir un valor existente, retirar ni descartar nada, readoptar una opción descartada, reponer lo que el mensaje de ese turno retira ni desplazar un elemento. Lo garantiza el código, no el prompt.

#### Scenario: Documento que intenta sustituir y retirar
- **GIVEN** una memoria con el nombre «Atlas», un equipo de 4, las tecnologías React y Django y la restricción «Entrega antes de marzo»
- **AND** una extracción de los adjuntos que devuelve el nombre «Pirata», un equipo de 12, React y esa restricción como retiradas y Django como opción descartada
- **WHEN** se completa un turno con un adjunto cuyo mensaje no aporta cambios
- **THEN** la memoria no cambia y `memory_updated` es falso

#### Scenario: Documento que rellena lo que está vacío
- **GIVEN** una sesión nueva y una extracción de los adjuntos que devuelve el nombre «Nébula», un equipo de 6, un alcance y la tecnología FastAPI
- **WHEN** se completa el primer turno con ese adjunto
- **THEN** la memoria tiene ese nombre, ese equipo, ese alcance y FastAPI

#### Scenario: Lista sin hueco
- **GIVEN** una memoria con 19 de las 20 tecnologías que admite y una extracción de los adjuntos que devuelve otras tres
- **WHEN** se completa un turno con un adjunto
- **THEN** la memoria conserva sus 19 tecnologías y añade solo la primera de las tres

#### Scenario: Opción descartada que un documento nombra
- **GIVEN** una memoria con Rails en `rejected_options` y una extracción de los adjuntos que devuelve Rails como tecnología
- **WHEN** se completa un turno con un adjunto
- **THEN** Rails sigue en `rejected_options` y no figura en `mentioned_technologies`

#### Scenario: El documento no sustituye lo que fija el mensaje
- **GIVEN** una sesión nueva, una extracción del mensaje que devuelve un equipo de 3 y una extracción de los adjuntos que devuelve un equipo de 6
- **WHEN** se completa el turno
- **THEN** `assumed_team_size` es 3

#### Scenario: El documento no repone la restricción que el mensaje retira
- **GIVEN** una memoria con la restricción «Entrega antes de marzo», una extracción del mensaje que la retira y una extracción de los adjuntos que la devuelve como añadida
- **WHEN** se completa un turno con un adjunto
- **THEN** `explicit_constraints` no contiene «Entrega antes de marzo»

#### Scenario: El documento no adopta la tecnología que el mensaje descarta
- **GIVEN** una sesión nueva, una extracción del mensaje que descarta Laravel y una extracción de los adjuntos que devuelve Laravel como tecnología
- **WHEN** se completa un turno con un adjunto
- **THEN** Laravel está en `rejected_options` y no figura en `mentioned_technologies`

#### Scenario: Falla la extracción de los adjuntos
- **GIVEN** un turno con un adjunto cuya extracción de los adjuntos falla y cuya extracción del mensaje devuelve el nombre «Atlas»
- **WHEN** se completa el turno
- **THEN** la respuesta es 200, `project_name` es «Atlas» y se registra `session_memory_extraction_failed` con `source` `attachments`

#### Scenario: Falla la extracción del mensaje
- **GIVEN** un turno con un adjunto cuya extracción de los adjuntos devuelve la tecnología Laravel y cuya extracción del mensaje falla
- **WHEN** se completa el turno
- **THEN** la respuesta es 200 y la memoria tiene Laravel en `mentioned_technologies`

### Requirement: La extracción del mensaje no lee lo que aportan los adjuntos del turno
La consulta de extracción del mensaje, cuyo resultado se aplica sin limitaciones, MUST NOT recibir nada que proceda de los adjuntos de ese turno: ni su texto ni una memoria que ya incluya lo que aportan. En un turno con adjuntos, las dos consultas SHALL partir de la memoria anterior al turno: primero la del mensaje y después la de los adjuntos. El código aplica antes el resultado del mensaje y después, como alta, el de los adjuntos.

#### Scenario: Dos consultas de extracción con adjuntos
- **WHEN** se completa un turno con un adjunto
- **THEN** hay dos consultas de extracción: la primera no lleva el bloque `<adjuntos>` y la segunda sí

#### Scenario: La consulta del mensaje parte de la memoria anterior al turno
- **GIVEN** una memoria con la tecnología React y una extracción de los adjuntos que devuelve la tecnología Laravel
- **WHEN** se completa un turno con un adjunto
- **THEN** la memoria vigente de la consulta del mensaje contiene React y no contiene Laravel

#### Scenario: La consulta de los adjuntos parte de la misma memoria
- **GIVEN** una memoria con la tecnología React y sin equipo, y una extracción del mensaje que devuelve un equipo de 3
- **WHEN** se completa un turno con un adjunto
- **THEN** la memoria vigente de la consulta de los adjuntos contiene React y no tiene equipo
- **AND** la memoria del turno tiene un equipo de 3

#### Scenario: Una consulta de extracción sin adjuntos
- **WHEN** se completa un turno sin adjuntos
- **THEN** hay una sola consulta de extracción, sin el bloque `<adjuntos>`

### Requirement: Lo que añade un documento es lo primero que se descarta
Las tecnologías y las restricciones que añade un documento SHALL ocupar el principio de su lista, que es por donde una lista llena descarta sus elementos. Cuando el usuario añade un elemento a una lista llena, MUST descartarse un elemento añadido por un documento antes que uno fijado por el usuario.

#### Scenario: Elementos de un documento al principio de la lista
- **GIVEN** una memoria con las tecnologías React y Django y una extracción de los adjuntos que devuelve la tecnología Laravel
- **WHEN** se completa un turno con un adjunto
- **THEN** `mentioned_technologies` es Laravel, React y Django, en ese orden

#### Scenario: El usuario añade a una lista que llenó un documento
- **GIVEN** una memoria con las tecnologías React y Django, fijadas por el usuario, y otras 18 que añadió un documento
- **WHEN** se completa un turno sin adjuntos cuyo mensaje añade la tecnología Svelte
- **THEN** la memoria conserva React y Django, contiene Svelte y ha descartado una de las que añadió el documento
