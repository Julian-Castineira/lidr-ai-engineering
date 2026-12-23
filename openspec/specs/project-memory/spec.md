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
Tras cada turno con estimación, el sistema SHALL actualizar la memoria con los hechos que el usuario afirma en el mensaje de ese turno. Los obtiene con una consulta al LLM de salida estructurada que recibe solo la memoria vigente y ese mensaje, nunca la estimación. La respuesta del turno devuelve la memoria ya actualizada, y el turno siguiente compone su system prompt con ella.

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

### Requirement: Prioridad del usuario sobre el modelo
Los hechos de la memoria SHALL proceder de los mensajes del usuario. De la estimación solo se toma el nombre de su título `## Estimación: <nombre>`, y solo cuando `project_name` sigue vacío después de aplicar lo que diga el usuario en ese turno. Un nombre dado por el usuario sustituye siempre al anterior.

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
La memoria SHALL reflejar las rectificaciones del usuario. Una tecnología que descarta sale de `mentioned_technologies` y pasa a `rejected_options`. Una restricción que retira sale de `explicit_constraints`. Una opción que rechaza se añade a `rejected_options`. Si el usuario vuelve a adoptar una tecnología descartada, esta vuelve a `mentioned_technologies` y sale de `rejected_options`.

#### Scenario: Tecnología descartada
- **GIVEN** una memoria con `mentioned_technologies` Rails y React
- **WHEN** el usuario escribe «Ya no usamos Rails» y la extracción devuelve Rails como tecnología retirada
- **THEN** `mentioned_technologies` contiene solo React y `rejected_options` contiene Rails

#### Scenario: Descarte expresado como opción rechazada
- **GIVEN** una memoria con `mentioned_technologies` Rails y React
- **WHEN** la extracción devuelve Rails solo como opción rechazada
- **THEN** `mentioned_technologies` contiene solo React y `rejected_options` contiene Rails

#### Scenario: Tecnología readoptada
- **GIVEN** una memoria con Rails en `rejected_options`
- **WHEN** la extracción devuelve Rails como tecnología añadida
- **THEN** `mentioned_technologies` contiene Rails y `rejected_options` no

#### Scenario: Restricción retirada
- **GIVEN** una memoria con la restricción «Entrega antes de marzo»
- **WHEN** la extracción devuelve esa restricción como retirada
- **THEN** `explicit_constraints` ya no la contiene

#### Scenario: Elemento añadido y retirado a la vez
- **WHEN** la extracción devuelve la misma tecnología como añadida y como retirada
- **THEN** prevalece la retirada: la tecnología no queda en `mentioned_technologies` y sí en `rejected_options`

#### Scenario: Tecnología de nombre largo
- **GIVEN** una memoria con una tecnología cuyo nombre, de más de 60 caracteres, se guardó recortado a su límite
- **WHEN** la extracción devuelve el nombre completo como opción rechazada
- **THEN** la tecnología sale de `mentioned_technologies` y queda en `rejected_options`: no está en las dos listas a la vez
- **AND** si después la extracción la devuelve como tecnología añadida, vuelve a `mentioned_technologies` y sale de `rejected_options`

### Requirement: Fusión determinista
La fusión de los hechos extraídos con la memoria SHALL hacerla el código, sin consultar al modelo y con el mismo resultado para las mismas entradas. Un valor nuevo de nombre, equipo o alcance sustituye al anterior, y la ausencia de valor conserva el que había. Las listas acumulan los elementos nuevos sin duplicados, sin distinguir mayúsculas de minúsculas y conservando el orden en que se mencionaron.

#### Scenario: Valores que se conservan
- **GIVEN** una memoria con `project_name` «Atlas» y `assumed_team_size` 3
- **WHEN** la extracción devuelve solo la tecnología nueva Django
- **THEN** el nombre y el equipo no cambian y Django queda al final de `mentioned_technologies`

#### Scenario: Sin duplicados
- **GIVEN** una memoria con `mentioned_technologies` React
- **WHEN** la extracción devuelve «react» y «Django»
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
La memoria MUST estar acotada: `project_name` hasta 80 caracteres, `agreed_scope` hasta 600, `assumed_team_size` entre 1 y 200, `mentioned_technologies` hasta 20 elementos de 60 caracteres, `explicit_constraints` hasta 10 de 160 y `rejected_options` hasta 20 de 80. Un texto más largo se recorta a su límite, un equipo fuera de rango se ignora y una lista llena descarta sus elementos más antiguos.

#### Scenario: Texto demasiado largo
- **WHEN** la extracción devuelve un alcance de 900 caracteres
- **THEN** `agreed_scope` guarda sus primeros 600 caracteres

#### Scenario: Equipo fuera de rango
- **GIVEN** una memoria con `assumed_team_size` 3
- **WHEN** la extracción devuelve un equipo de 0 o de 5.000 personas
- **THEN** `assumed_team_size` sigue siendo 3

#### Scenario: Lista llena
- **GIVEN** una memoria con 20 tecnologías
- **WHEN** la extracción devuelve una tecnología nueva
- **THEN** `mentioned_technologies` tiene 20 elementos, incluye la nueva y ya no contiene la más antigua

### Requirement: Fallo de la extracción sin impacto en el turno
Si la consulta de extracción falla (error del proveedor, negativa, respuesta truncada o salida que no cumple el esquema), el turno SHALL responder 200 con su estimación y quedar guardado, y la memoria no incorpora los hechos de ese mensaje. El sistema registra un aviso con la causa, sin contenido.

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
La memoria SHALL añadir como máximo una consulta al LLM por turno, después de la estimación y solo si esta se ha obtenido. La consulta usa la misma pasarela que la estimación, con sus reintentos, su respaldo y su caché, y los parámetros `SESSION_MEMORY_MAX_TOKENS` (2.048 por defecto) y `SESSION_MEMORY_EFFORT` (`low` por defecto).

#### Scenario: Dos consultas por turno
- **WHEN** se completa un turno sin aciertos de caché ni errores
- **THEN** el LLM recibe exactamente dos consultas, primero la de estimación y después la de extracción
- **AND** la de extracción lleva el esquema de salida, un límite de 2.048 tokens y el nivel de razonamiento `low`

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
El sistema SHALL registrar cada extracción correcta con un evento `session_memory_extracted` que incluye el proveedor, el modelo, los tokens, la latencia, el coste y si salió de la caché, y cada extracción fallida con un aviso `session_memory_extraction_failed` que incluye la causa. Los eventos MUST NOT contener los valores de la memoria ni el texto del mensaje.

#### Scenario: Extracción registrada
- **GIVEN** un mensaje que contiene «Atlas» y una extracción que devuelve ese nombre
- **WHEN** se completa el turno
- **THEN** se emite `session_memory_extracted` con el proveedor, el modelo, los tokens, la latencia y el coste de la consulta
- **AND** ningún registro contiene «Atlas»

#### Scenario: Extracción fallida registrada
- **WHEN** la extracción de un turno falla por un error del proveedor de categoría `timeout`
- **THEN** se emite `session_memory_extraction_failed` con la causa `provider_error` y `error_type` `timeout`, en nivel WARNING
