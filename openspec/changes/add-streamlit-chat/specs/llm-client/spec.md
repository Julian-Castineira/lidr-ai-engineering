# Spec Delta

## ADDED Requirements

### Requirement: Consulta en streaming
El sistema SHALL ofrecer una consulta a la Messages API que entregue el texto de la respuesta en fragmentos a medida que se genera y que, al agotarse, exponga el mismo contrato de resultado o de error tipado que la consulta síncrona. Acepta los mismos parámetros que la síncrona, incluido un historial multiturno.

#### Scenario: Fragmentos y resultado final
- **GIVEN** un proveedor que genera «Hola», « mundo» y termina con `end_turn`, 10.000 tokens de entrada y 2.000 de salida
- **WHEN** se consume la consulta en streaming hasta el final
- **THEN** se obtienen los fragmentos «Hola» y « mundo» en ese orden
- **AND** el resultado final contiene el texto «Hola mundo», el modelo exacto, el `id`, `stop_reason` `end_turn`, los tokens, `latency_ms` no negativa y `cost_usd` 0,002

#### Scenario: Resultado antes de terminar
- **WHEN** se consulta el resultado de una consulta en streaming que aún no se ha consumido por completo
- **THEN** el resultado todavía no está disponible y se indica así, sin bloquear ni llamar de nuevo al proveedor

#### Scenario: Error al abrir el stream
- **GIVEN** un proveedor que responde 401, 429 tras agotar los reintentos, o no responde dentro del timeout
- **WHEN** se consume la consulta en streaming
- **THEN** no se entrega ningún fragmento y el resultado es el mismo error tipado que devolvería la consulta síncrona, sin propagar la excepción

#### Scenario: Error a mitad del stream
- **GIVEN** un proveedor que entrega un fragmento y después pierde la conexión
- **WHEN** se consume la consulta en streaming
- **THEN** se entrega el primer fragmento, la iteración termina sin propagar la excepción y el resultado es un error tipado de categoría `connection`

#### Scenario: Negativa y API key ausente
- **WHEN** se consulta en streaming sin `ANTHROPIC_API_KEY` o el proveedor declina la petición
- **THEN** el resultado es un error tipado de categoría `configuration` o `refusal`, respectivamente, y sin API key no se llama al proveedor

#### Scenario: Respuesta truncada en streaming
- **GIVEN** un proveedor que termina con `stop_reason` `max_tokens`
- **WHEN** se consume la consulta en streaming
- **THEN** el resultado final informa `stop_reason` `max_tokens` y se registra un aviso de respuesta truncada, igual que en la consulta síncrona
