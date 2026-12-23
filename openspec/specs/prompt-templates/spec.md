# prompt-templates Specification

## Purpose

Compone los prompts que el servicio envía al LLM a partir de plantillas versionadas en el repositorio, una carpeta por caso de uso y por versión. Así el prompt es un artefacto que se puede revisar, versionar, probar sin llamar al modelo y elegir por versión sin tocar el código de negocio.

## Requirements

### Requirement: Plantillas organizadas por caso de uso y versión
Cada caso de uso SHALL tener sus plantillas en una carpeta propia bajo el directorio de prompts del servicio, con una subcarpeta por versión llamada `v<N>`. Cada versión contiene una plantilla de system prompt, una de mensaje de usuario y una de ejemplos que se incluye en el system prompt. Una versión publicada MUST NOT editarse: un cambio de contenido crea una versión nueva.

#### Scenario: Versión de estimación disponible
- **WHEN** se consultan las versiones disponibles del caso de uso `estimation`
- **THEN** la lista incluye `v3`, que contiene plantillas de system prompt, de mensaje de usuario y de ejemplos

#### Scenario: Carpeta incompleta
- **GIVEN** una carpeta `v9` del caso de uso a la que le falta la plantilla del mensaje de usuario
- **WHEN** se consultan las versiones disponibles
- **THEN** `v9` no aparece en la lista

### Requirement: Render en dos mensajes separados
El render de un caso de uso SHALL devolver por separado el system prompt y el mensaje de usuario, listos para enviarse al LLM con sus roles respectivos.

#### Scenario: Render de una estimación
- **WHEN** se renderiza la versión `v3` de `estimation` para una petición válida
- **THEN** se obtienen un system prompt y un mensaje de usuario no vacíos y distintos

### Requirement: Versiones validadas antes de cargar plantillas
El sistema MUST aceptar como versión solo un identificador de la lista de versiones disponibles del caso de uso. Ante cualquier otro valor, incluido uno con separadores de ruta o `..`, SHALL fallar con un error de versión desconocida que nombre las versiones disponibles, sin leer ningún fichero fuera del directorio de prompts.

#### Scenario: Versión inexistente
- **WHEN** se pide renderizar la versión `v99` de `estimation`
- **THEN** se produce un error de versión desconocida que enumera las versiones disponibles

#### Scenario: Intento de salir del directorio
- **WHEN** se pide renderizar la versión `../../config` o `v3/../v1`
- **THEN** se produce un error de versión desconocida y no se lee ningún fichero

### Requirement: Variables ausentes como error explícito
Si una plantilla usa una variable que no está en el contexto del render, el render MUST fallar con un error que nombre la variable, en lugar de sustituirla por una cadena vacía.

#### Scenario: Variable que falta
- **GIVEN** una plantilla que usa la variable `tone` y un contexto sin ella
- **WHEN** se renderiza la plantilla
- **THEN** el render falla con un error que nombra `tone`

### Requirement: Control de espacios de las plantillas
El render SHALL eliminar los saltos de línea y la indentación que introducen las etiquetas de control (condicionales, bucles e inclusiones) en líneas propias, de modo que no queden líneas vacías sobrantes donde una condición no se cumple.

#### Scenario: Bloque condicional no aplicado
- **GIVEN** una plantilla con un bloque condicional en líneas propias entre dos párrafos
- **WHEN** se renderiza con la condición falsa
- **THEN** los dos párrafos quedan separados solo por el espacio que había en la plantilla fuera del bloque

### Requirement: Valores insertados sin transformar
El render MUST insertar los valores de las variables tal cual, sin escapar HTML ni interpretarlos como plantilla. Un valor que contenga sintaxis de plantilla (`{{ … }}` o `{% … %}`) aparece literalmente en el resultado.

#### Scenario: Caracteres especiales en la transcripción
- **WHEN** se renderiza una petición cuya transcripción contiene `<`, `&` y comillas
- **THEN** el mensaje de usuario contiene esos caracteres sin escapar

#### Scenario: Sintaxis de plantilla en la transcripción
- **WHEN** se renderiza una petición cuya transcripción contiene `{{ rates }}` y `{% include "x" %}`
- **THEN** el mensaje de usuario contiene ese texto literal y el render no evalúa nada

### Requirement: Render determinista
Para el mismo caso de uso, la misma versión, los mismos parámetros y la misma configuración, el render SHALL producir exactamente el mismo system prompt y el mismo mensaje de usuario.

#### Scenario: Dos renders idénticos
- **WHEN** se renderiza dos veces la misma petición con la misma versión y configuración
- **THEN** los dos system prompts y los dos mensajes de usuario son idénticos byte a byte

### Requirement: Registro de cada render sin contenido
Cada render SHALL emitir un evento `prompt_rendered` con el caso de uso, la versión y el SHA-256 del system prompt renderizado. Si el system prompt incluye datos derivados de los mensajes del usuario, como la memoria del proyecto, la huella SHALL calcularse sobre el system prompt sin esos datos. El evento MUST NOT incluir el texto del system prompt, del mensaje de usuario ni ninguna huella derivada de los mensajes del usuario.

#### Scenario: Evento de render
- **WHEN** se renderiza una estimación con la versión `v3`
- **THEN** se emite un evento `prompt_rendered` con `template` `estimation`, `prompt_version` `v3` y un `system_sha256` de 64 caracteres hexadecimales, y ningún campo contiene la transcripción

#### Scenario: Huella estable
- **WHEN** se renderizan dos peticiones con los mismos parámetros y transcripciones distintas
- **THEN** los dos eventos tienen el mismo `system_sha256`

#### Scenario: Huella sensible a la configuración
- **GIVEN** dos configuraciones que solo difieren en una tarifa
- **WHEN** se renderiza la misma petición con cada una
- **THEN** los dos eventos tienen `system_sha256` distintos

#### Scenario: Huella independiente de la memoria
- **GIVEN** dos memorias del proyecto distintas y una vacía
- **WHEN** se renderiza con cada una el mismo turno de la versión `v4`, con los mismos parámetros
- **THEN** los tres system prompts son distintos y los tres eventos tienen el mismo `system_sha256`
- **AND** ningún campo de los eventos contiene valores de la memoria
