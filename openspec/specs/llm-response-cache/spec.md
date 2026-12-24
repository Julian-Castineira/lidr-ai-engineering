# llm-response-cache Specification

## Purpose

Caché exact-match de las respuestas del LLM: evita repetir una llamada idéntica dentro de un TTL, sin servir respuestas incompletas ni errores y sin que un fallo de la caché afecte a la disponibilidad del servicio.

## Requirements

### Requirement: Clave de caché determinista
El sistema SHALL identificar cada consulta con una clave SHA-256 calculada sobre todo lo que afecta a la respuesta: la cadena de modelos, el system prompt, los mensajes, `max_tokens`, `effort` y, cuando se pide, el esquema de salida. Los espacios en blanco del contenido se normalizan antes de calcular la clave, y esta MUST NOT contener el texto de los mensajes en claro.

#### Scenario: Misma consulta, misma clave
- **WHEN** se calcula la clave de dos consultas con los mismos componentes
- **THEN** las dos claves son idénticas

#### Scenario: Diferencias solo de espacios
- **WHEN** dos consultas difieren solo en espacios, tabulaciones o saltos de línea repetidos, o en los espacios de los extremos
- **THEN** las dos claves son idénticas

#### Scenario: Sensibilidad a cada componente
- **WHEN** dos consultas difieren en un único componente: un modelo de la cadena, el system prompt, el texto de un mensaje, el rol de un mensaje, `max_tokens` o `effort`
- **THEN** las dos claves son distintas

#### Scenario: Clave sin datos de la transcripción
- **WHEN** se calcula la clave de una consulta cuya transcripción contiene «Ana Pérez»
- **THEN** la clave es un resumen hexadecimal de 64 caracteres que no contiene ese texto

#### Scenario: Esquema de salida en la clave
- **WHEN** dos consultas difieren solo en el esquema de salida, o solo una de ellas lo lleva
- **THEN** las dos claves son distintas

#### Scenario: Consulta sin esquema
- **WHEN** se calcula la clave de una consulta sin esquema de salida
- **THEN** la clave es la misma que se calculaba antes de admitir esquemas, de modo que las entradas ya guardadas siguen siendo válidas

### Requirement: Qué respuestas se guardan
El sistema SHALL guardar en la caché solo las respuestas correctas, terminadas de forma natural (motivo `stop`) y servidas por el modelo principal de la cadena. No SHALL guardar errores, negativas del modelo, respuestas truncadas ni respuestas servidas por un respaldo.

#### Scenario: Respuesta completa del principal
- **GIVEN** una consulta sin entrada en la caché y un principal que responde con motivo `stop`
- **WHEN** se consulta dos veces seguidas
- **THEN** la segunda consulta no llama al proveedor y devuelve el mismo texto

#### Scenario: Respuesta truncada
- **GIVEN** un principal que responde con motivo `length`
- **WHEN** se consulta dos veces seguidas
- **THEN** las dos consultas llaman al proveedor

#### Scenario: Error o negativa
- **GIVEN** un principal que responde con un error o declina la petición
- **WHEN** se consulta
- **THEN** no se guarda nada en la caché

#### Scenario: Respuesta del respaldo
- **GIVEN** un principal que responde 529 y un respaldo que responde correctamente
- **WHEN** se consulta dos veces seguidas
- **THEN** las dos consultas vuelven a intentar el principal

### Requirement: Resultado de un acierto
Un acierto de caché SHALL devolver el texto, el modelo, el proveedor, los tokens y el motivo de parada de la respuesta guardada, marcado como acierto de caché. Su coste SHALL ser 0 y su latencia, la de la consulta a la caché. Una respuesta obtenida del proveedor SHALL quedar marcada como no procedente de la caché.

#### Scenario: Métricas de un acierto
- **GIVEN** una respuesta guardada de `claude-haiku-5-5` con 4.000 tokens de entrada y 1.000 de salida
- **WHEN** una consulta idéntica acierta en la caché
- **THEN** el resultado tiene el mismo texto, `model` `claude-haiku-5-5`, `provider` `anthropic`, 4.000 y 1.000 tokens, `cost_usd` 0, acierto de caché verdadero y ningún respaldo usado

#### Scenario: Fallo de caché
- **WHEN** una consulta no encuentra entrada y la responde el proveedor
- **THEN** el resultado está marcado como no procedente de la caché

### Requirement: Caducidad de las entradas
Cada entrada SHALL caducar a los `CACHE_TTL_S` segundos de guardarse (86.400 por defecto). Pasado ese tiempo, la consulta vuelve a llamar al proveedor.

#### Scenario: Entrada caducada
- **GIVEN** una respuesta guardada hace más de `CACHE_TTL_S` segundos
- **WHEN** se repite la consulta
- **THEN** se llama al proveedor y la nueva respuesta sustituye a la anterior

#### Scenario: TTL inválido
- **WHEN** `CACHE_TTL_S` o `CACHE_MAX_ENTRIES` es menor que 1
- **THEN** la carga de la configuración falla con un error que nombra la variable

### Requirement: Backend configurable
El sistema SHALL usar un backend en memoria del proceso, con un máximo de `CACHE_MAX_ENTRIES` entradas (256 por defecto) que descarta primero la usada hace más tiempo. Si `CACHE_URL` está definida, usará Redis en esa dirección. Con `CACHE_ENABLED` falso, no SHALL consultar ni guardar nada.

#### Scenario: Backend por defecto
- **GIVEN** un entorno sin `CACHE_URL`
- **WHEN** se construye la caché
- **THEN** usa el backend en memoria

#### Scenario: Límite de entradas en memoria
- **GIVEN** `CACHE_MAX_ENTRIES` 2 y dos entradas guardadas
- **WHEN** se guarda una tercera
- **THEN** se descarta la entrada usada hace más tiempo y se conservan las otras dos

#### Scenario: Redis configurado
- **GIVEN** `CACHE_URL` `redis://127.0.0.1:6379/0`
- **WHEN** se construye la caché
- **THEN** guarda y lee las entradas en Redis, con el TTL configurado como caducidad de cada clave

#### Scenario: Caché desactivada
- **GIVEN** `CACHE_ENABLED` falso
- **WHEN** se consulta dos veces la misma petición
- **THEN** las dos consultas llaman al proveedor y la caché no se consulta

### Requirement: Fallo de la caché sin impacto en el servicio
Si el backend de la caché falla al leer o al guardar (conexión rechazada, timeout o dato ilegible), el sistema SHALL tratarlo como un fallo de caché, registrar un aviso sin contenido y continuar la consulta contra el proveedor.

#### Scenario: Redis caído
- **GIVEN** un backend Redis que rechaza la conexión
- **WHEN** se consulta
- **THEN** la consulta llega al proveedor, el resultado es correcto y se registra un aviso de caché no disponible con la categoría del fallo

#### Scenario: Entrada ilegible
- **GIVEN** una entrada de la caché con datos que no corresponden a una respuesta válida
- **WHEN** se consulta esa clave
- **THEN** se trata como un fallo de caché y se llama al proveedor

### Requirement: Caché en la consulta en streaming
La consulta en streaming SHALL consultar la caché antes de abrir el stream. En un acierto, SHALL entregar el texto guardado en varios fragmentos sin llamar al proveedor; en un fallo, SHALL guardar la respuesta al terminar el stream si cumple las condiciones de guardado.

#### Scenario: Acierto en streaming
- **GIVEN** una respuesta guardada de varias palabras
- **WHEN** se consume la consulta en streaming idéntica
- **THEN** se entregan varios fragmentos cuya concatenación es el texto guardado, no se llama al proveedor y el resultado final está marcado como acierto de caché

#### Scenario: Guardado tras el stream
- **GIVEN** una consulta en streaming sin entrada en la caché
- **WHEN** el principal completa el stream con motivo `stop`
- **THEN** la respuesta queda guardada y una consulta normal idéntica acierta en la caché

### Requirement: Privacidad de la caché
El sistema MUST NOT registrar el contenido de los mensajes ni de las respuestas al consultar, guardar o fallar la caché. En los registros, la clave SHALL aparecer como mucho abreviada (sus primeros caracteres).

#### Scenario: Registro de un acierto
- **WHEN** una consulta acierta en la caché con el registro en nivel DEBUG
- **THEN** ningún registro contiene el texto de los mensajes ni de la respuesta
