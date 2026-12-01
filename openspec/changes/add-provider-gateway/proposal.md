# Proposal

## Why

Hoy el estimador depende de un único proveedor. Si Anthropic está caído, saturado (429/529) o no responde a tiempo, el endpoint y el chat fallan aunque exista un modelo alternativo. Además, la llamada está acoplada al SDK de Anthropic: cambiar de proveedor implicaría cambiar la llamada, el parseo, los errores y los tokens.

La Sesión 3 del Máster («Abstracción de proveedores y estrategias de fallback») pide resolverlo con una capa que dé una interfaz única para varios proveedores, de modo que cambiar de proveedor sea configuración y no código. Encima de esa capa va un fallback por tipo de error.

Para quién:
- el usuario del estimador (API y chat), que recibe una estimación aunque el proveedor principal falle;
- el autor, que podrá añadir o cambiar modelos por configuración.

Objetivo: que un fallo transitorio del proveedor principal no se traduzca en un error para el usuario mientras haya un proveedor de respaldo disponible. Los errores que no son del proveedor (credenciales, petición inválida, negativa del modelo) no deben quedar enmascarados.

## What Changes

- **Pasarela de LLM multiproveedor** (`app/services/llm_gateway.py`, único módulo que importa LiteLLM):
  - Una interfaz para Anthropic y Google Gemini a través de `litellm.completion`/`acompletion`, con variante asíncrona (endpoint) y en streaming (chat).
  - Devuelve el mismo contrato `QueryResult` / `QueryError` que la capa actual, con el proveedor real que respondió, si hubo fallback y el número de intentos.
- **Política de fallback por tipo de error**, propia y no delegada al Router de LiteLLM. El spike lo confirmó: el Router hace fallback también ante un 401, lo que contradice la tabla de la lección y enmascararía una clave mal configurada.

  | Error | Acción |
  |---|---|
  | `authentication`, `permission` | Se propaga |
  | `bad_request` | Se propaga |
  | Negativa del modelo | Se propaga; no se esquiva una negativa cambiando de proveedor |
  | `rate_limit`, `timeout`, `connection` | Se reintenta con backoff y, agotados los reintentos, se rota al siguiente |
  | `server`, `not_found`, `api` | Se rota |
  | Fallan todos los modelos de la cadena | Nueva categoría `all_providers_failed` (HTTP 503) |

  - En streaming, el fallback solo se aplica antes del primer fragmento.
- **Configuración**:
  - `LLM_PROVIDER` admite `anthropic` y `gemini`, y `LLM_MODEL` fija el modelo del proveedor principal.
  - Nueva `LLM_FALLBACK_MODELS`, la cadena de respaldo en formato `proveedor/modelo`. Por defecto vale `gemini/gemini-3.5-flash-lite`.
  - Nueva `GEMINI_API_KEY`. Un modelo de respaldo sin clave se omite con un aviso al arrancar.
  - El servicio exige la clave del proveedor principal.
- **Migración de las capas**:
  - El endpoint y el chat pasan a usar la pasarela.
  - `llm_service.py` (SDK nativo de Anthropic, API `2026-10-21`) se mantiene para los experimentos de la Sesión 1 y su capability `llm-client`.
- **Contratos**:
  - `EstimationResponse` añade `fallback_used`, un campo nuevo compatible hacia atrás. `provider` pasa a informar el proveedor real (`anthropic` o `gemini`).
  - La barra lateral del chat muestra el proveedor y si hubo fallback.
- **Precios**: se añaden a `pricing.py` los de `gemini-3.5-flash-lite`, verificados el 2026-12-01. El coste sigue calculándose con la tabla propia, no con el mapa de precios de LiteLLM, que se fuerza a la copia local para no descargar nada al importar.
- **Tests**:
  - unitarios sin red, con las funciones de LiteLLM inyectadas y respuestas simuladas;
  - `live` opt-in contra Anthropic, Gemini y un fallback forzado.
- **Documentación**: README, `.env.example`, `CLAUDE.md` (regla de importación de SDK) y el `context` de `openspec/config.yaml`.

### Fuera de alcance

- El Router de LiteLLM, el proxy de LiteLLM, los cooldowns y el balanceo de carga.
- OpenAI, a decisión del autor: Gemini sustituye a OpenAI como segundo proveedor.
- Routing por complejidad de la petición.
- Caché de respuestas y logging estructurado (cambios 3 y 4) y el endpoint SSE.
- Migrar los experimentos de la Sesión 1 a LiteLLM.

## Capabilities

### New Capabilities

- `llm-gateway`: acceso multiproveedor al LLM. Cubre la cadena de modelos configurada, el fallback por tipo de error, los reintentos con backoff, la consulta asíncrona y en streaming con el mismo contrato de resultado, la detección de negativas, el coste por proveedor y el registro de intentos.

### Modified Capabilities

- `llm-client`: la selección de proveedor por configuración pasa a `llm-gateway`. El cliente nativo de Anthropic informa siempre `anthropic` como proveedor.
- `estimation-api`: la respuesta añade `fallback_used` y el proveedor real. La validación al arrancar exige la clave del proveedor principal y avisa de los respaldos sin clave. Se añade la traducción de `all_providers_failed` a 503.
- `estimation-chat`: el panel de métricas muestra el proveedor y el uso de fallback. El aviso de API key ausente se refiere a la clave del proveedor principal.

## Impact

- **Ficheros nuevos**:
  - `app/services/llm_gateway.py`
  - tests en `tests/unit/` (pasarela y política de fallback) y `tests/live/` (Gemini y fallback)
- **Ficheros modificados**:
  - `app/config.py`, `app/main.py` (lifespan con la pasarela y loggers de LiteLLM)
  - `app/routers/estimations.py`, `app/schemas/estimation.py`
  - `app/services/estimation_service.py`, `app/services/schemas.py`, `app/services/pricing.py`
  - `app/services/llm_service.py` (proveedor fijo `anthropic`)
  - `streamlit_app.py`, `tests/conftest.py` y los tests del endpoint, la app y el chat
  - `.env.example`, `pyproject.toml`, `uv.lock`, `README.md`, `CLAUDE.md` y `openspec/config.yaml`
- **API HTTP**:
  - `POST /api/v1/estimate` añade `fallback_used` (boolean) a la respuesta y puede devolver `provider` `gemini`.
  - Nuevo `error_type` `all_providers_failed` con HTTP 503.
  - No hay modelo de datos ni migraciones.
- **Dependencias**:
  - `litellm==1.111.1`, versión exacta. Es la última estable el 2026-12-01 y está publicada con attestations de PyPI Trusted Publishing. Lleva hashes en `uv.lock` y no se aceptan prereleases.
  - Las versiones comprometidas en marzo de 2026 (1.82.7 y 1.82.8) quedan muy atrás y ya no están en PyPI.
  - Arrastra unas 60 dependencias transitivas, entre ellas `openai`, `tokenizers`, `huggingface-hub`, `boto3` y `aiohttp`; el wheel ocupa unos 47 MB. Es el coste aceptado de usar la herramienta del curso.
- **LLM: modelo, coste y latencia**:
  - Primario `claude-haiku-5-5` (sin cambios): menos de 0,003 USD por estimación.
  - Respaldo `gemini-3.5-flash-lite` a 0,30 / 2,50 USD por MTok: unos 0,006 USD por estimación, entre 2 y 5 veces más caro. Solo se paga cuando hay fallback.
  - La latencia en el caso normal no cambia. Con fallback se suma el tiempo de los reintentos agotados (backoff acotado y timeout de 60 s por intento).
  - LiteLLM envía a Anthropic la versión de API `2023-06-01` y no permite cambiarla. El spike verificó que `claude-haiku-5-5` responde con normalidad, con `effort` incluido, y que el streaming entrega el uso de tokens. La app no envía parámetros de muestreo.
- **Evaluación**:
  - Política de fallback cubierta con tests deterministas de cada fila de la tabla y de la cadena agotada.
  - Pruebas `live` contra ambos proveedores y un fallback real con el modelo primario inválido.
  - La calidad de las estimaciones de Gemini se revisa a mano con la transcripción de prueba. No se compara de forma sistemática con Haiku.
- **Riesgos**:
  - Cadena de suministro (dependencia grande y de publicación muy frecuente): versión fija con hashes y revisión antes de cada actualización.
  - Datos enviados a un segundo proveedor (RGPD): con fallback, la transcripción viaja a Google. Queda documentado y se puede desactivar dejando `LLM_FALLBACK_MODELS` vacío.
  - Respuestas distintas entre proveedores: mismo system prompt y mismo formato exigido; el campo `provider` permite saber quién respondió.
  - Coste del respaldo: se registra el coste de cada llamada.
- **Rollback**: el cambio vive en la rama `sesion-03`. Con `LLM_FALLBACK_MODELS` vacío el comportamiento es de un solo proveedor. Para revertirlo del todo se revierten los commits; `llm_service.py` sigue intacto.
