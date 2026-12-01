# Proposal

## Why

Hoy la aplicación registra con `logging` estándar y mensajes de texto en formato `clave=valor`. Esto tiene tres problemas:
- no se pueden agregar ni filtrar: un `jq` o una herramienta de observabilidad no sabe leer un texto libre;
- las líneas de una misma petición no se pueden relacionar entre sí: el intento fallido, el fallback, el acierto de caché y la estimación final aparecen sueltos;
- cada módulo decide su propio formato.

Con la pasarela, la caché y el chat, una sola petición genera varias líneas en capas distintas, y responder a «qué pasó con esta estimación» exige reconstruirlo a mano.

La Sesión 3 del Máster («Observabilidad, logging y trazabilidad») pide:
- **logging estructurado con structlog**: JSON en producción y salida legible en desarrollo;
- **un `request_id`** que acompañe a todas las líneas de una petición;
- **el ciclo de vida de cada llamada al LLM** (`llm_call_started`, `llm_call_completed`, `llm_call_failed`) con qué se envió (sin contenido), cuánto costó y qué camino siguió: caché, fallback o reintentos.

Para quién:
- el autor, que opera y depura el servicio;
- la futura integración con una herramienta de observabilidad, porque JSON con campos estables es su entrada natural.

Objetivo: que cualquier petición se pueda seguir de punta a punta por su `request_id`, con métricas por llamada que se puedan agregar. Que nunca aparezcan transcripciones, respuestas ni claves en los registros.

## What Changes

- **Configuración central del registro** (`app/logging_config.py`, con `configure_logging(settings)`):
  - **structlog sobre `logging` estándar.** Los eventos de la aplicación y los de terceros (uvicorn, LiteLLM, httpx) salen por el mismo formateador, con la misma marca de tiempo ISO 8601 en UTC y el mismo nivel.
  - **Formato:** salida legible en consola cuando `APP_ENV=development` y JSON (una línea por evento) en `test` y `production`. La nueva variable `LOG_FORMAT` (`auto`, `console` o `json`) permite forzarlo.
  - **Nivel:** `LOG_LEVEL` sigue fijando el nivel de la aplicación. Los loggers de los SDK y de LiteLLM nunca bajan de WARNING.
  - **Datos sensibles:** un processor de redacción sustituye por `[REDACTED]` cualquier campo con nombre sensible (`api_key`, `messages`, `content`, `transcription`, `prompt`, `system`, `estimation`). Es una segunda barrera por si un evento futuro los incluyera por error.
- **Migración de los registros de la aplicación a eventos estructurados** (`structlog.get_logger`, un nombre de evento y campos):
  - pasarela, caché, servicio de estimación, chat, cliente nativo y precios;
  - se mantienen los nombres de evento ya existentes (`estimation_completed`, `llm_cache_hit`…);
  - los mensajes de texto libre pasan a eventos con nombre (`llm_response_truncated`, `llm_refusal`, `pricing_missing`).
- **Ciclo de vida de las llamadas al LLM en la pasarela:**
  - `llm_call_started`: proveedor, modelo e intento;
  - `llm_call_completed`: proveedor, modelo exacto, intento, latencia, tokens de entrada y salida, coste, `finish_reason`, `fallback_used` y si fue streaming;
  - `llm_call_failed`: proveedor, modelo, intento, `error_type`, `status_code` y acción (`retry`, `rotate` o `propagate`). Sustituye a `llm_attempt_failed`.
  - Junto con los eventos de caché ya existentes, cubren las tres dimensiones de la lección: qué se envió (metadatos), cuánto costó y qué camino siguió.
- **Correlación por petición:**
  - un middleware de FastAPI toma `X-Request-ID` de la petición o, si no viene o no es válido, genera uno;
  - lo vincula con `contextvars` a todos los eventos de la petición y lo devuelve en la cabecera `X-Request-ID` de la respuesta;
  - en el chat, cada turno lleva su propio `request_id`.
- **Configuración:** nueva variable `LOG_FORMAT` en `Settings` y `.env.example`.
- **Tests:**
  - los que comprobaban registros con `caplog` y texto pasan a `structlog.testing.capture_logs`, comprobando los campos del evento;
  - tests nuevos del formato JSON y de consola, la redacción, el `request_id` (generado, propagado e inválido), los eventos del ciclo de vida y la ausencia de contenido sensible.
- **Documentación:** README (formato de los registros, eventos, `request_id` y ejemplos con `jq`), `CLAUDE.md` y el `context` de `openspec/config.yaml`.

### Fuera de alcance

- Herramientas externas de observabilidad (Logfire, Langfuse, LangSmith, Helicone) y trazas OpenTelemetry. Los eventos JSON dejan la puerta abierta, pero no se integra ninguna.
- Métricas agregadas (tasa de aciertos de caché, coste acumulado) y paneles: se pueden calcular a partir de los registros, pero no se exponen.
- Registrar el contenido de prompts y respuestas, ni siquiera en DEBUG: la regla de privacidad del proyecto se mantiene.
- Migrar los `print` de los experimentos de la Sesión 1, que no forman parte del servicio.

## Capabilities

### New Capabilities

- `structured-logging`: registro estructurado de la aplicación. Cubre el formato según el entorno, el nivel y los loggers de terceros, la correlación por `request_id` (HTTP y chat), el ciclo de vida de las llamadas al LLM y la redacción de campos sensibles.

### Modified Capabilities

Ninguna. Los requisitos de registro existentes (`estimation-api`: registro por estimación y nivel configurable; `llm-gateway`: registro de intentos; `llm-response-cache`: privacidad) describen qué se registra y no su formato, así que siguen siendo válidos sin cambios. El nuevo formato los cumple y los nuevos requisitos los complementan.

## Impact

- **Ficheros nuevos:**
  - `app/logging_config.py`
  - tests en `tests/unit/` (configuración, redacción, middleware y eventos)
- **Ficheros modificados:**
  - `app/main.py` (configuración y middleware de `request_id`)
  - `app/config.py` (`LOG_FORMAT`)
  - `app/services/llm_gateway.py`, `cache.py`, `estimation_service.py`, `llm_service.py` y `pricing.py` (eventos estructurados)
  - `streamlit_app.py` (configuración y `request_id` por turno)
  - unos 10 ficheros de tests que comprobaban registros
  - `.env.example`, `pyproject.toml`, `uv.lock`, `README.md`, `CLAUDE.md` y `openspec/config.yaml`
- **API HTTP:** las respuestas añaden la cabecera `X-Request-ID`. El cuerpo no cambia y no hay modelo de datos ni migraciones.
- **Formato de los registros:** cambia la salida de los registros. La salida legible de desarrollo es parecida a la actual; en `production`, cada línea es un objeto JSON. Ningún consumidor dependía del formato anterior: no hay agregador configurado.
- **Dependencias:** `structlog>=26.1.0`, la versión vigente el 2026-12-01, fijada en `uv.lock`. No tiene dependencias propias.
- **LLM: coste, latencia y calidad:** sin cambios. Solo se añaden registros, con un coste de CPU despreciable frente a la llamada al modelo.
- **Evaluación:** tests deterministas de cada evento (campos y nivel) y de la ausencia de contenido sensible. Además, una prueba manual: una estimación real en formato JSON, filtrada por `request_id` con `jq`, debe mostrar la secuencia completa (`llm_call_started` → `llm_call_completed` → `llm_cache_*` → `estimation_completed`).
- **Riesgos:**
  - Fuga de datos en los registros: se mitiga con la regla de no registrar contenido, el processor de redacción y tests que buscan textos de prueba en toda la salida.
  - Volumen de registros (`llm_call_started` en cada intento): es INFO y se puede silenciar con `LOG_LEVEL=WARNING`.
  - `X-Request-ID` controlado por el cliente, que podría inyectar valores arbitrarios en los registros: solo se acepta con un formato acotado (hasta 64 caracteres alfanuméricos, `-`, `_` o `.`); si no lo cumple, se genera uno nuevo.
- **Rollback:** se revierten los commits de la rama `sesion-03`. Con `LOG_FORMAT=console` se recupera una salida legible similar a la actual sin revertir nada.
