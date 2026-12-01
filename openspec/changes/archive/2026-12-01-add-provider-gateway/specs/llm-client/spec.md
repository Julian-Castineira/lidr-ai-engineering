# Spec Delta

## MODIFIED Requirements

### Requirement: Selección de proveedor por configuración
El sistema SHALL leer el proveedor principal de LLM de `LLM_PROVIDER`, con `anthropic` como valor por defecto y `anthropic` o `gemini` como únicos valores admitidos. El cliente nativo de la Messages API SHALL informar siempre `anthropic` como proveedor en sus resultados, porque solo habla con Anthropic. La selección y el encadenamiento de proveedores para la aplicación corresponden a la pasarela multiproveedor.

#### Scenario: Proveedor por defecto
- **GIVEN** un entorno sin `LLM_PROVIDER`
- **WHEN** se carga la configuración
- **THEN** el proveedor es `anthropic`

#### Scenario: Proveedor no soportado
- **GIVEN** un entorno con `LLM_PROVIDER` `openai`
- **WHEN** se carga la configuración
- **THEN** la carga falla con un error de validación que nombra `LLM_PROVIDER`

#### Scenario: Cliente nativo con otro proveedor principal
- **GIVEN** `LLM_PROVIDER` `gemini`
- **WHEN** se consulta con el cliente nativo de la Messages API indicando el modelo `claude-haiku-5-5`
- **THEN** el resultado informa `provider` `anthropic`
