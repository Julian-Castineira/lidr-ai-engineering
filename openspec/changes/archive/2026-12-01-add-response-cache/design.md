# Design

## Context

Ver `proposal.md` (Why). Estado de partida:

- `LLMGateway` (`app/services/llm_gateway.py`) es la única vía al LLM del endpoint y del chat:
  - `acomplete` es asíncrona y la usa FastAPI;
  - `stream` es síncrona y la usa Streamlit;
  - conoce la cadena de modelos y aplica los valores por defecto de `max_tokens` y `effort`.
- La pasarela se crea una vez por proceso: en el lifespan de FastAPI y con `st.cache_resource` en Streamlit. Una caché en memoria solo se comparte dentro de cada proceso; Redis la comparte entre ambos.
- `QueryResult` es un modelo de pydantic serializable a JSON.
- redis-py 8.2 ofrece un cliente síncrono (`redis.Redis.from_url`) con timeouts de conexión y de socket. La imagen `redis:8.12.0-alpine` es la estable vigente.

## Goals / Non-Goals

**Goals:**
- Una caché que la aplicación pueda ignorar: si falla o está desactivada, el comportamiento es exactamente el de hoy.
- Clave y reglas de guardado puras y testeables sin Redis ni red.
- Mismo comportamiento de caché en `acomplete` y en `stream`.

**Non-Goals:**
- Caché semántica, multinivel o por cliente (tenant).
- Métricas agregadas de aciertos, que llegan con el cambio 4.
- Comprobar la conexión con Redis al arrancar: el fail-open cubre ese caso en la primera consulta.

## Decisions

### 1. La caché vive dentro de la pasarela

- **Decisión:** `LLMGateway` recibe un `cache: ResponseCache | None`. `acomplete` y `stream` calculan la clave, consultan la caché antes de llamar a la cadena y guardan el resultado al terminar. `from_settings` construye la caché a partir de la configuración.
- **Por qué:**
  - Es el único punto por el que pasan el endpoint y el chat.
  - Es donde se conocen la cadena de modelos y los parámetros efectivos que forman la clave.
  - Es donde se sabe si respondió el principal o un respaldo, que es una de las reglas de guardado.
- **Alternativas descartadas:**
  - Caché en `estimation_service`: no cubriría el chat, que llama a la pasarela directamente, y no conoce la cadena.
  - Un envoltorio `CachedGateway` alrededor de la pasarela: duplicaría las firmas de `acomplete` y `stream` sin ganar aislamiento real.

### 2. Módulo `app/services/cache.py`: backend intercambiable y lógica de caché separada

- **`CacheBackend` (Protocol):** `get(key) -> str | None` y `set(key, value, ttl_s) -> None`. Es síncrono: lo usan tanto Streamlit (síncrono) como FastAPI (vía hilo, ver decisión 5).
- **`InMemoryCache(max_entries, clock=time.monotonic)`:**
  - Usa un `OrderedDict` de `clave → (caduca_en, valor)`.
  - Al leer, descarta la entrada si ha caducado y la mueve al final como usada recientemente.
  - Al guardar, descarta las más antiguas si se supera `max_entries`.
  - Protegido con un `threading.Lock`, porque FastAPI accede desde hilos.
  - El reloj es inyectable para probar el TTL sin esperas.
- **`RedisCache(client)`:** `get` y `set(key, value, ex=ttl_s)` sobre un cliente redis-py creado con `Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5, decode_responses=True)`. Las claves llevan el prefijo `llm-cache:`.
- **`ResponseCache(backend, ttl_s)`:**
  - `key(...)` calcula la clave.
  - `lookup(key) -> QueryResult | None` lee la entrada y la deserializa con `QueryResult.model_validate_json`.
  - `store(key, result)` aplica las reglas de guardado y serializa con `model_dump_json()`.
- **`build_response_cache(settings) -> ResponseCache | None`:** devuelve `None` si `CACHE_ENABLED` es falso, Redis si hay `CACHE_URL` y memoria en otro caso.
- **Por qué:** la clave y las reglas no dependen del backend, y cada pieza se prueba por separado.
- **Alternativas descartadas:**
  - `fakeredis` para los tests: es una dependencia más. Un cliente falso de dos métodos basta para probar `RedisCache`.
  - Cliente asíncrono `redis.asyncio`: obligaría a mantener dos backends, uno para Streamlit y otro para FastAPI.

### 3. Clave

- **Cálculo:** `sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")))` con este `payload`:

  ```
  {"v": 1,
   "chain": ["anthropic/claude-haiku-5-5", "gemini/gemini-3.5-flash-lite"],
   "system": normalize(system),
   "messages": [[role, normalize(content)], ...],
   "max_tokens": <efectivo>,
   "effort": <efectivo o null>}
  ```

  `normalize(text) = " ".join(text.split())`.
- **Parámetros efectivos:** se usan `max_tokens` y `effort` ya resueltos con los valores por defecto de la configuración, de modo que pedir explícitamente el valor por defecto da la misma clave que no pedirlo.
- **Versión del formato:** `v` permite invalidar toda la caché si cambia el formato de la clave o del valor guardado.
- **Invalidación implícita:** el system prompt incluye la versión del prompt, las tarifas y los ejemplos CAG, así que cambiar cualquiera produce claves nuevas.
- **Alternativas descartadas:**
  - Incluir `temperature`, `top_p` y `seed`, como sugiere la lección: la pasarela nunca los envía (decisión 5 de `add-provider-gateway`). Si se añadieran, entrarían en el `payload` y se subiría `v`.
  - No normalizar los espacios: dos transcripciones iguales pegadas desde fuentes distintas fallarían la caché sin motivo.

### 4. Reglas de guardado y resultado de un acierto

- **Qué se guarda:** `store` solo guarda un `QueryResult` con `stop_reason == "stop"`, `fallback_used` falso y `cache_hit` falso. Esta última condición evita volver a guardar un acierto.
  - No se guardan respuestas de un respaldo: con un TTL de 24 h, una respuesta de Gemini durante una caída de Anthropic seguiría sirviéndose cuando Anthropic ya estuviera disponible.
  - No se guardan truncadas, negativas ni errores, para no repetir resultados incompletos.
- **Qué devuelve un acierto:** `result.model_copy(update={"cache_hit": True, "cost_usd": 0.0, "latency_ms": <consulta a la caché>, "attempts": 0, "fallback_used": False})`.
  - Los tokens, el modelo y el proveedor son los de la respuesta original: describen cómo se generó el texto. El coste 0 refleja que esta petición no ha costado nada.
- **Cambios en `QueryResult`:** añade `cache_hit: bool = False`, y `attempts` pasa a admitir 0 (`ge=0`), que significa ninguna llamada al proveedor.
- **Alternativa descartada:** poner los tokens a 0 en un acierto. Se perdería la información de qué respuesta se está sirviendo, y el coste ya indica que no se ha consumido nada.

### 5. Fail-open y acceso desde código asíncrono

- **Fail-open:** `lookup` y `store` capturan cualquier excepción del backend o de la deserialización, registran `llm_cache_unavailable op=<get|set> error=<tipo>` como aviso y continúan como un fallo de caché. Se captura `Exception` de forma deliberada: la caché es opcional y ningún fallo suyo debe llegar al usuario.
- **Timeouts:** de 0,5 s en Redis, para que una caché caída no añada más de un segundo por consulta.
- **`127.0.0.1` en `CACHE_URL`:** verificado en la prueba manual. En Windows, `localhost` resuelve primero a IPv6 (`::1`), donde el Redis de `docker-compose.yml` no escucha. La primera conexión tardaba 540 ms con `localhost` y 4 ms con `127.0.0.1`. La documentación y los ejemplos usan `127.0.0.1`.
- **Acceso asíncrono:** en `acomplete`, `lookup` y `store` se ejecutan con `anyio.to_thread.run_sync`, para no bloquear el event loop con una llamada de red a Redis. En `stream` se llaman directamente, porque ya es síncrono.
- **Alternativa descartada:** desactivar la caché tras el primer fallo (circuit breaker). Añade estado y complejidad; con un timeout corto, reintentar en cada consulta es aceptable.

### 6. Streaming

- **Acierto:** `GatewayStream` consulta la caché antes de abrir el stream. Si acierta, entrega el texto guardado troceado por palabras (cada palabra con su espacio, como hace el streaming real) y fija `result` al resultado del acierto.
- **Fallo de caché:** tras construir el resultado final del stream, lo pasa a `store`.
- **Por qué trocear:** la interfaz mantiene el mismo comportamiento visual y los tests pueden comprobar que llegan varios fragmentos.

### 7. Configuración

| Variable | Tipo y valor por defecto |
|---|---|
| `CACHE_ENABLED` | `bool`, `true` |
| `CACHE_TTL_S` | `int ≥ 1`, 86400 |
| `CACHE_URL` | `SecretStr \| None`: la URL de Redis puede llevar contraseña y no debe aparecer en el `repr` ni en los registros |
| `CACHE_MAX_ENTRIES` | `int ≥ 1`, 256 |

Las cuatro van sin prefijo y documentadas en `.env.example`.

### 8. Docker Compose para Redis

- `docker-compose.yml` con un único servicio `redis` (`redis:8.12.0-alpine`), publicado en `127.0.0.1:6379`, no en todas las interfaces.
- Se arranca con `redis-server --save "" --appendonly no --maxmemory 64mb --maxmemory-policy allkeys-lru`: sin persistencia en disco (los datos derivados de transcripciones no sobreviven a un reinicio) y con memoria acotada.
- **Alternativa descartada:** dockerizar también la aplicación. Queda fuera del alcance de la sesión, porque la app se ejecuta con `uv`.

### 9. Qué se registra

- **Eventos:**
  - `llm_cache_hit` (INFO) y `llm_cache_store` (DEBUG), con `key=<8 primeros caracteres>`, `provider` y `model`;
  - `llm_cache_unavailable` (WARNING), con la operación y el tipo de error.
- **Por estimación y por turno de chat:** `estimation_completed` y `estimation_chat_completed` añaden `cache_hit`.
- **Nunca** se registran los mensajes, la respuesta, la clave completa ni `CACHE_URL`.

### 10. Tests

- **Unitarios sin red:**
  - `InMemoryCache` con reloj falso: TTL, LRU y concurrencia básica;
  - `RedisCache` con un cliente falso de diccionario y con un cliente que lanza `ConnectionError`;
  - `ResponseCache`: clave, reglas, deserialización inválida y fail-open;
  - integración en `LLMGateway` con `FakeLiteLLM`, para `acomplete` y `stream`;
  - endpoint y chat: segundo envío con `cache_hit` y sin llamada.
- **Prueba `live` opt-in** (`tests/live/test_cache_live.py`): contra un Redis real en `CACHE_URL` o `redis://127.0.0.1:6379/15`; se omite si no responde. Guarda, lee, comprueba el TTL con `ttl()` y limpia sus claves.

## Risks / Trade-offs

- [Datos personales en la caché] → TTL de 24 h, Redis local sin persistencia, `CACHE_ENABLED=false` para desactivarla y nada de contenido en los registros. Documentado en el README.
- [El backend en memoria no se comparte entre FastAPI y Streamlit ni sobrevive a reinicios] → Es el comportamiento esperado sin infraestructura; Redis resuelve ambos casos.
- [Una respuesta errónea pero completa queda fijada 24 h] → Se puede desactivar la caché o vaciar Redis (`docker compose restart redis`, que al no persistir la vacía). Cambiar el prompt la invalida.
- [Bloqueo del event loop con Redis lento] → `to_thread` y timeouts de 0,5 s.
- [Divergencia entre el valor guardado y el modelo `QueryResult` tras futuros cambios] → La deserialización inválida es un fallo de caché, y se sube `v` de la clave si cambia el formato.

## Migration Plan

1. `uv sync` instala redis-py.
2. Sin configurar nada, la caché funciona en memoria.
3. Para Redis: `docker compose up -d redis` y `CACHE_URL=redis://127.0.0.1:6379/0` en `.env`.
4. Rollback: `CACHE_ENABLED=false`, o revertir los commits.
