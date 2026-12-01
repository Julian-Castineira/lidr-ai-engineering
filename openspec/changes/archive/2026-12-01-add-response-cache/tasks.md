# Tasks

## 1. Dependencia e infraestructura

- [x] 1.1 Añadir `uv add "redis>=8.2.0"` y comprobar:
  - que `uv.lock` registra los hashes;
  - que `uv run python -c "import redis"` funciona;
  - que `uv run pytest` sigue en verde (301 tests).
- [x] 1.2 Crear `docker-compose.yml` con el servicio `redis` (D8). Verificar que `docker compose config` lo valida y que `docker compose up -d redis` responde a `docker compose exec redis redis-cli ping` con `PONG`; después, `docker compose down`.

## 2. Configuración

- [x] 2.1 Escribir tests de `Settings` y verificar rojo:
  - valores por defecto: `CACHE_ENABLED` verdadero, `CACHE_TTL_S` 86400, `CACHE_URL` ausente y `CACHE_MAX_ENTRIES` 256;
  - lectura sin prefijo;
  - `CACHE_TTL_S` y `CACHE_MAX_ENTRIES` menores que 1 rechazados nombrando la variable;
  - `CACHE_URL` con contraseña enmascarada en el `repr`.
- [x] 2.2 Ampliar `app/config.py` (D7), documentar las variables en `.env.example` y verificar que pasan los tests de 2.1 y `test_env_example_matches_settings`.

## 3. Contratos

- [x] 3.1 Escribir tests de `QueryResult` y verificar rojo:
  - `cache_hit` vale `False` por defecto;
  - `attempts` admite 0 y rechaza valores negativos.
- [x] 3.2 Ampliar `app/services/schemas.py` (D4) y verificar que pasan los tests de 3.1 y los existentes.

## 4. Módulo de caché

- [x] 4.1 Escribir tests de `InMemoryCache` con reloj falso y verificar rojo:
  - guardar y leer;
  - entrada caducada tras el TTL;
  - descarte LRU con `max_entries` 2;
  - una lectura renueva el uso de la entrada.
- [x] 4.2 Escribir tests de `RedisCache` con un cliente falso y verificar rojo:
  - `set` con `ex=ttl` y el prefijo `llm-cache:`;
  - `get` de una entrada existente y de una ausente.
- [x] 4.3 Escribir tests de `ResponseCache` y verificar rojo:
  - **Clave:** misma consulta, misma clave; espacios normalizados; sensible a cada componente (modelo de la cadena, system, texto, rol, `max_tokens`, `effort`); 64 caracteres hexadecimales sin el texto de entrada.
  - **Reglas:** se guarda un resultado `stop` del principal; no se guardan `length`, `fallback_used`, `cache_hit` ni `QueryError`.
  - **Acierto:** el resultado recuperado mantiene el texto, el modelo, el proveedor y los tokens, con `cache_hit` verdadero, coste 0, 0 intentos y la latencia de la consulta.
  - **Fallos:** entrada ilegible, o backend que lanza al leer o al guardar, dan un fallo de caché con aviso `llm_cache_unavailable`, sin contenido ni clave completa en el registro.
- [x] 4.4 Implementar `app/services/cache.py` (`CacheBackend`, `InMemoryCache`, `RedisCache`, `ResponseCache`, `build_response_cache`) (D2–D5, D9). Verificar:
  - que pasan los tests de 4.1–4.3;
  - que `build_response_cache` devuelve `None` con `CACHE_ENABLED` falso, memoria sin `CACHE_URL` y Redis con ella, sin conectarse al construirla.

## 5. Integración en la pasarela

- [x] 5.1 Escribir tests de `LLMGateway` con caché y `FakeLiteLLM`, y verificar rojo:
  - `acomplete` dos veces: una sola llamada al proveedor y segundo resultado con `cache_hit`;
  - respuesta `length`: dos llamadas;
  - respuesta del respaldo: el principal se intenta las dos veces;
  - error: no se guarda;
  - backend caído: la consulta llega al proveedor y el resultado es correcto;
  - sin caché (`None`): mismo comportamiento que hoy;
  - `stream` con acierto: varios fragmentos, sin llamada y `cache_hit`;
  - `stream` sin acierto: guarda al terminar, y un `acomplete` posterior acierta;
  - registro en DEBUG sin el texto de los mensajes ni de la respuesta.
- [x] 5.2 Integrar la caché en `LLMGateway.__init__`/`from_settings`, `acomplete` (con `anyio.to_thread.run_sync`) y `GatewayStream` (D1, D5, D6). Verificar que pasan los tests de 5.1 y todos los de la pasarela.

## 6. Endpoint y chat

- [x] 6.1 Escribir tests y verificar rojo:
  - **Endpoint:** primera estimación con `cache_hit` falso; segunda idéntica con `cache_hit` verdadero, `cost_usd` 0 y sin llamada; `estimation_completed` incluye `cache_hit`; `/openapi.json` incluye `cache_hit`.
  - **Chat:** «Nueva estimación» y la misma transcripción muestran la respuesta sin llamada y el panel indica que salió de la caché; el registro del turno incluye `cache_hit`.
- [x] 6.2 Añadir `cache_hit` a `EstimationResponse` y al router, a `estimate`/`log_chat_turn` y a la barra lateral de `streamlit_app.py`. Verificar:
  - que pasan los tests de 6.1 y los existentes del endpoint, la app y el chat;
  - que `mypy app experiments streamlit_app.py` pasa.

## 7. Prueba con Redis real

- [x] 7.1 Añadir `tests/live/test_cache_live.py` (D10), con skip si Redis no responde. Ejecutarlo con `docker compose up -d redis` y `uv run pytest -m live tests/live/test_cache_live.py`, comprobando:
  - guardado y lectura;
  - TTL aplicado en Redis;
  - limpieza de sus claves.

## 8. Documentación

- [x] 8.1 Actualizar `README.md`:
  - sección «Caché de respuestas»: qué se cachea, clave, TTL, Redis con Docker Compose, fail-open, privacidad y cómo desactivarla;
  - `cache_hit` en la tabla del endpoint;
  - stack y estructura (`docker-compose.yml`).
- [x] 8.2 Actualizar `CLAUDE.md` (estructura y comando de Redis) y el `context` de `openspec/config.yaml` (redis-py, caché en la pasarela, Redis opcional). Verificar que pasa `openspec validate add-response-cache --strict`.

## 9. Verificación final

- [x] 9.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, todos en verde y sin regresiones.
- [x] 9.2 Probar a mano con la API real:
  - con el backend en memoria y con Redis, dos `POST /api/v1/estimate` idénticos: el segundo con `cache_hit` y latencia de milisegundos;
  - con Redis y `CACHE_URL`, el acierto persiste tras reiniciar `uvicorn`;
  - con Redis parado, el servicio sigue respondiendo y avisa de `llm_cache_unavailable`.

  Anotar latencias y coste evitado.
- [x] 9.3 Definition of Done: tests en verde sin regresiones, documentación actualizada y specs coherentes con el código (`openspec-verify-change`).

## Workflow follow-up

- Archivar el cambio con `openspec-archive-change` tras la verificación, antes de empezar el cambio 4 (`add-structured-logging`).
