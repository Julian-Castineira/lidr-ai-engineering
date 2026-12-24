# Spec Delta

## MODIFIED Requirements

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
