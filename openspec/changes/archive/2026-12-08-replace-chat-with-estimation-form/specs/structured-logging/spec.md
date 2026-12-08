# Spec Delta

## ADDED Requirements

### Requirement: Identificador de petición en el formulario
La interfaz de formulario SHALL generar un `request_id` válido por cada envío, enviarlo en la cabecera `X-Request-ID` de la petición al servicio y mostrarlo junto a las métricas, de modo que todos los eventos que el servicio registra para esa estimación lleven ese mismo identificador.

#### Scenario: Envío correlacionado
- **WHEN** el usuario envía el formulario y el servicio atiende la estimación
- **THEN** la petición lleva un `X-Request-ID`, los eventos del servicio para esa petición llevan ese `request_id` y la interfaz muestra el mismo valor

#### Scenario: Envíos distintos
- **WHEN** el usuario envía el formulario dos veces
- **THEN** cada petición lleva un `X-Request-ID` distinto

## REMOVED Requirements

### Requirement: Identificador de turno en el chat
**Reason**: El chat desaparece y la interfaz ya no llama al LLM en su propio proceso, así que no registra eventos de turno.

**Migration**: Requisito «Identificador de petición en el formulario» de esta capacidad: el identificador viaja en `X-Request-ID` y lo propaga el middleware del servicio.
