# Proposal

## Why

Cada estimación cuesta una llamada al LLM: entre 5 y 10 s de espera y en torno a 0,001 USD con Haiku, o hasta 6 veces más si responde el respaldo de Gemini. Esto ocurre también cuando la petición es idéntica a otra reciente: la misma transcripción enviada otra vez, el chat que se reabre o una demo que se repite.

La Sesión 3 del Máster («Cacheo inteligente de respuestas de LLMs») pide una caché exact-match: una clave SHA-256 de todo lo que afecta a la salida, guardada en Redis con TTL. Debe cumplir además tres reglas:
- no cachear respuestas truncadas;
- seguir funcionando si Redis cae (fail-open);
- invalidar de forma implícita cuando cambia el system prompt.

Para quién:
- el usuario del estimador (API y chat), que recibe al instante una estimación ya calculada;
- el autor, que reduce coste y latencia en las pruebas y demos.

Objetivo: que una petición idéntica dentro del TTL no llegue al proveedor, sin servir nunca respuestas incompletas ni errores cacheados. Que un fallo de la caché no afecte nunca a la disponibilidad.

## What Changes

- **Caché de respuestas del LLM** (`app/services/cache.py`):
  - Interfaz `CacheBackend` con dos implementaciones: en memoria (por defecto, con TTL y número máximo de entradas) y Redis (si se define `CACHE_URL`).
  - Fail-open: un error del backend (Redis caído, timeout) se registra como aviso y la consulta sigue contra el LLM.
- **Clave determinista:** SHA-256 de un JSON canónico con:
  - la versión del formato de la clave;
  - la cadena de modelos (principal y respaldos);
  - el system prompt, que incluye la versión del prompt, las tarifas y los ejemplos CAG, así que cambiar cualquiera invalida la caché sin hacer nada más;
  - los mensajes, con los espacios normalizados;
  - `max_tokens` y `effort`.

  La transcripción no aparece en claro en la clave.
- **Qué se cachea:** solo respuestas correctas, completas (`finish_reason` `stop`) y servidas por el proveedor principal. No se cachean:
  - errores ni negativas del modelo;
  - respuestas truncadas;
  - respuestas servidas por un respaldo, para no fijar durante 24 h una respuesta del proveedor degradado.
- **Integración en la pasarela:** `acomplete` y `stream` consultan la caché antes de llamar al proveedor y guardan el resultado al terminar.
  - Un acierto devuelve el resultado guardado con `cache_hit` verdadero, coste 0 y la latencia de la propia consulta a la caché.
  - En streaming, el acierto se vuelve a emitir en fragmentos.
- **Contratos:**
  - `QueryResult` y `EstimationResponse` añaden `cache_hit`, un campo nuevo compatible hacia atrás.
  - El registro `estimation_completed` y el de cada turno del chat incluyen `cache_hit`.
  - La barra lateral del chat indica si la respuesta salió de la caché.
- **Configuración:**
  - `CACHE_ENABLED`, por defecto `true`;
  - `CACHE_TTL_S`, por defecto 86400 (24 h);
  - `CACHE_URL`, opcional, por ejemplo `redis://127.0.0.1:6379/0`;
  - `CACHE_MAX_ENTRIES`, por defecto 256 (backend en memoria).

  Todas documentadas en `.env.example`.
- **Infraestructura de desarrollo:** `docker-compose.yml` con Redis (`redis:8.12.0-alpine`), expuesto solo en `127.0.0.1` y sin persistencia en disco.
- **Tests:**
  - unitarios sin red ni Redis: backend en memoria, clave, reglas, fail-open con un cliente Redis falso, y aciertos y fallos a través de la pasarela, el endpoint y el chat;
  - una prueba opt-in contra un Redis real si está levantado.
- **Documentación:** README (caché, Redis con Docker, nuevas variables), `CLAUDE.md` y el `context` de `openspec/config.yaml`.

### Fuera de alcance

- Caché semántica por embeddings y caché multinivel (L1 en memoria + L2 en Redis). La lección las presenta, pero la entrega pide exact-match.
- Prompt caching del proveedor (`cache_control` de Anthropic), que reduce el coste de entrada pero no evita la llamada.
- Métricas agregadas de la caché (tasa de aciertos, coste evitado): llegan con el cambio 4, de registro estructurado, a partir de los eventos que se añaden aquí.
- Invalidación por evento o manual, caché por cliente (tenant) y persistencia de Redis.

## Capabilities

### New Capabilities

- `llm-response-cache`: caché exact-match de respuestas del LLM. Cubre la clave y sus componentes, qué se guarda y qué no, el TTL, los backends en memoria y Redis, el fail-open, la integración con la consulta normal y en streaming, y la privacidad de lo guardado y registrado.

### Modified Capabilities

- `estimation-api`: la respuesta añade `cache_hit` y el registro por estimación lo incluye.
- `estimation-chat`: el panel de métricas indica si la respuesta salió de la caché.

## Impact

- **Ficheros nuevos:**
  - `app/services/cache.py`
  - `docker-compose.yml`
  - tests en `tests/unit/` (caché e integración) y `tests/live/` (Redis real, opt-in)
- **Ficheros modificados:**
  - `app/config.py`
  - `app/services/llm_gateway.py` (consulta y guardado en la caché)
  - `app/services/schemas.py` (`cache_hit`)
  - `app/services/estimation_service.py` (registro)
  - `app/schemas/estimation.py` y `app/routers/estimations.py` (`cache_hit` en la respuesta)
  - `streamlit_app.py`
  - `tests/conftest.py`
  - `.env.example`, `pyproject.toml`, `uv.lock`, `README.md`, `CLAUDE.md` y `openspec/config.yaml`
- **API HTTP:** `POST /api/v1/estimate` añade `cache_hit` (boolean). No hay modelo de datos ni migraciones; Redis es una caché volátil.
- **Dependencias:**
  - `redis>=8.2.0` (redis-py, cliente oficial). Es la versión vigente el 2026-12-01 y se fija en `uv.lock`.
  - Imagen `redis:8.12.0-alpine` solo para desarrollo, vía Docker Compose.
  - Sin Redis, la caché funciona en memoria y no hace falta Docker.
- **LLM: coste y latencia:**
  - Un acierto cuesta 0 USD y tarda milisegundos (memoria) o pocos milisegundos (Redis local), frente a 5–10 s por llamada.
  - Un fallo de caché añade la consulta al backend, despreciable en memoria y acotada por un timeout corto en Redis.
  - La calidad no cambia: un acierto devuelve exactamente la respuesta guardada.
- **Evaluación:** tests deterministas de la clave (estable ante cambios de espacios y sensible a cada componente), de las reglas de guardado, del TTL, del fail-open y de la integración. Además, una prueba manual: dos envíos idénticos al endpoint, con el segundo marcado como `cache_hit`.
- **Riesgos:**
  - Privacidad (RGPD): la caché guarda estimaciones que derivan de transcripciones, aunque la clave es un hash. Mitigación: TTL de 24 h, Redis solo local y sin persistencia en disco, ningún contenido en los registros y posibilidad de desactivarla con `CACHE_ENABLED=false`.
  - Respuestas desactualizadas: el TTL y la invalidación implícita por system prompt las acotan.
  - Redis inaccesible: fail-open, de modo que el servicio sigue sin caché.
  - Determinismo: una petición idéntica devuelve siempre la misma estimación dentro del TTL. Es el comportamiento buscado; para forzar una estimación nueva basta con desactivar la caché.
- **Rollback:** `CACHE_ENABLED=false` desactiva la caché sin tocar código. Para un rollback completo se revierten los commits de la rama `sesion-03`.
