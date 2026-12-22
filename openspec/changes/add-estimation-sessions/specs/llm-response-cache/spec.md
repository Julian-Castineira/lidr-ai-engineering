# Spec Delta

## MODIFIED Requirements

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
