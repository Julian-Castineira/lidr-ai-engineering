# Tasks

## 1. Dependencia

- [x] 1.1 Añadir `litellm==1.111.1` con versión exacta y comprobar:
  - que `uv.lock` registra los hashes;
  - que `uv run python -c "import litellm"` con `LITELLM_LOCAL_MODEL_COST_MAP=True` funciona;
  - que `uv run pytest` sigue en verde (231 tests).

  Anotar en el commit el número de paquetes añadidos.

## 2. Configuración

- [x] 2.1 Escribir tests de `Settings` y verificar rojo:
  - `LLM_PROVIDER` admite `anthropic` y `gemini` y rechaza `openai` nombrando la variable;
  - `GEMINI_API_KEY` opcional, sin prefijo y enmascarada;
  - `LLM_FALLBACK_MODELS` por defecto `["gemini/gemini-3.5-flash-lite"]`;
  - lista separada por comas, con espacios recortados;
  - `none` da una lista vacía y una variable vacía da la cadena por defecto;
  - `gpt-4o` y `openai/gpt-4o` se rechazan nombrando `LLM_FALLBACK_MODELS`.
- [x] 2.2 Ampliar `app/config.py` (D3) y verificar que pasan los tests de 2.1 y los existentes.
- [x] 2.3 Documentar `GEMINI_API_KEY` y `LLM_FALLBACK_MODELS` en `.env.example`, con la nota de privacidad del fallback, y actualizar la nota de `LLM_PROVIDER`. Verificar que pasa `test_env_example_matches_settings`.

## 3. Contratos compartidos y precios

- [ ] 3.1 Escribir tests y verificar rojo:
  - `QueryResult` acepta `fallback_used` (por defecto `False`) y `attempts` (por defecto 1);
  - `all_providers_failed` está en `ErrorType` con un mensaje genérico en `ERROR_MESSAGES`;
  - `to_finish_reason` mapea `stop`→`stop` y `length`→`length`, además de los valores de Anthropic;
  - `calculate_cost("gemini-3.5-flash-lite", input_tokens=4000, output_tokens=2000)` da 0,0062.
- [ ] 3.2 Implementar los cambios de `app/services/schemas.py`, `estimation_service.to_finish_reason` y `app/services/pricing.py` (D4, D5, D9), y actualizar `PRICING_VERIFIED_ON`. Verificar que pasan los tests de 3.1 y los existentes.
- [ ] 3.3 Fijar `provider="anthropic"` en `llm_service._to_result` y comprobar con un test que con `LLM_PROVIDER` `gemini` el cliente nativo informa `anthropic`.

## 4. Pasarela: consulta asíncrona y política de fallback

- [ ] 4.1 Añadir a `tests/conftest.py` los dobles de LiteLLM:
  - constructores de `ModelResponse` reales (texto, modelo, `finish_reason`, `usage`);
  - excepciones reales de `litellm` por categoría;
  - funciones `completion`/`acompletion` falsas con una cola de respuestas por modelo que registran las llamadas;
  - un `sleep` falso que registra las esperas.
- [ ] 4.2 Escribir tests de `LLMGateway.acomplete` y `map_litellm_error` y verificar rojo:
  - responde el principal: contrato completo, `cost_usd` 0,0009, `fallback_used` falso y 1 intento;
  - parámetros enviados: system como primer mensaje, `max_tokens`, `reasoning_effort`, `api_key` de la ruta, `num_retries=0` y `max_retries=0`, sin muestreo;
  - Gemini con `effort` `max` se acota a `high`;
  - 429 seguido de 200: 2 intentos y una espera;
  - timeout ×3 y después el respaldo: 4 intentos y `fallback_used`;
  - 529 rota sin reintentar;
  - 401, 403 y 400 se propagan sin consultar el respaldo;
  - `content_filter` da `refusal` sin respaldo;
  - 500 + 503 dan `all_providers_failed`;
  - cadena de un solo modelo con 500 da `server`;
  - `length` registra un aviso;
  - modelo sin precio da `cost_usd` nulo;
  - principal sin clave da `configuration`, nombra la variable y no hace ninguna llamada;
  - aviso `llm_attempt_failed` con proveedor, modelo, categoría, intento y acción, sin el texto de los mensajes.
- [ ] 4.3 Implementar `app/services/llm_gateway.py` con `ModelRoute`, `LLMGateway.from_settings`, `acomplete` y `map_litellm_error` (D1–D5, D7, D10). Verificar que pasan los tests de 4.2 y que `import app.services.llm_gateway` no hace peticiones de red (`LITELLM_LOCAL_MODEL_COST_MAP` fijada antes del import).
- [ ] 4.4 Comprobar con un test que `from_settings` omite un respaldo sin clave y registra un aviso con `GEMINI_API_KEY` y sin ningún valor secreto.

## 5. Pasarela: streaming

- [ ] 5.1 Escribir tests de `LLMGateway.stream` con chunks reales de `ModelResponseStream` y verificar rojo:
  - fragmentos y resultado final con los tokens del chunk de uso;
  - `.result` vale `None` antes de agotar el stream;
  - 529 al abrir → fragmentos del respaldo y `fallback_used`;
  - 429 al abrir → reintento con espera;
  - 401 al abrir → `authentication` sin respaldo;
  - corte tras un fragmento → `connection` sin respaldo;
  - `content_filter` final → `refusal`;
  - stream sin chunk de uso → tokens a 0, coste nulo y aviso;
  - segunda iteración vacía.
- [ ] 5.2 Implementar `GatewayStream` y `LLMGateway.stream` (D6) y verificar que pasan los tests de 5.1.

## 6. Migración del endpoint

- [ ] 6.1 Adaptar los tests del endpoint y de la app a la pasarela (override de `get_llm_gateway` con funciones falsas) y añadir:
  - respuesta con `fallback_used` falso y `provider` `anthropic`;
  - fallback a Gemini con `provider` `gemini`, `model` `gemini-3.5-flash-lite` y `fallback_used` verdadero;
  - `all_providers_failed` → 503 con un mensaje genérico;
  - el registro `estimation_completed` incluye `provider`, `fallback_used` y `attempts`, sin la transcripción;
  - arranque sin `ANTHROPIC_API_KEY` falla nombrando la variable;
  - arranque sin `GEMINI_API_KEY` funciona con aviso;
  - los loggers de LiteLLM se mantienen en WARNING con `LOG_LEVEL=DEBUG`.

  Verificar rojo.
- [ ] 6.2 Migrar `estimation_service.estimate`, `app/routers/estimations.py` (`get_llm_gateway`, 503 para `all_providers_failed`), `app/schemas/estimation.py` (`fallback_used`) y `app/main.py` (lifespan con la pasarela y `SDK_LOGGERS`) (D8). Verificar:
  - que pasan los tests de 6.1 y todos los existentes;
  - que `/openapi.json` incluye `fallback_used`.

## 7. Migración del chat

- [ ] 7.1 Adaptar los tests de `AppTest` a la pasarela (sustituyendo `get_gateway` o la construcción de `LLMGateway` por funciones falsas) y añadir:
  - la barra lateral muestra el proveedor;
  - respuesta servida por Gemini: proveedor `gemini` e indicación de respaldo;
  - aviso de clave ausente según el proveedor principal.

  Verificar rojo.
- [ ] 7.2 Migrar `streamlit_app.py` a `get_gateway().stream(...)` y mostrar el proveedor y el uso de respaldo. Verificar que pasan los tests de 7.1 y los existentes de la app, y que `mypy app experiments streamlit_app.py` pasa.

## 8. Tests live

- [ ] 8.1 Añadir `tests/live/test_gateway_live.py`, con skip si falta la clave correspondiente:
  - Anthropic por la pasarela (`acomplete` y `stream`): proveedor `anthropic`, tokens y coste;
  - Gemini directo (cadena `gemini/gemini-3.5-flash-lite`): texto, tokens y coste, también en streaming (resuelve la pregunta abierta del diseño);
  - fallback forzado (principal `anthropic/claude-modelo-inexistente`): responde Gemini con `fallback_used`.

  Ejecutar `uv run pytest -m live` y anotar el coste. Requiere que el autor añada `GEMINI_API_KEY` a `.env`; sin ella se ejecuta la parte de Anthropic y la de Gemini queda pendiente.

## 9. Documentación

- [ ] 9.1 Actualizar `README.md`:
  - stack con LiteLLM;
  - sección de proveedores y fallback (cadena, tabla de errores, privacidad);
  - `fallback_used` y `all_providers_failed` en la tabla del endpoint.
- [ ] 9.2 Actualizar `CLAUDE.md` (`llm_gateway.py` es el único módulo que importa LiteLLM y `llm_service.py` el único que importa el SDK de Anthropic) y el `context` de `openspec/config.yaml`:
  - proveedores `anthropic` y `gemini`;
  - LiteLLM 1.111.1 y versión de API `2023-06-01` vía LiteLLM;
  - la pasarela como vía de la aplicación.

  Verificar que pasa `openspec validate add-provider-gateway --strict`.

## 10. Verificación final

- [ ] 10.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py`, todos en verde y sin regresiones.
- [ ] 10.2 Probar a mano:
  - `uv run uvicorn app.main:app` con una estimación real (responde Anthropic, `fallback_used` falso);
  - el mismo flujo con `LLM_MODEL` inválido (responde Gemini);
  - el chat de Streamlit con la transcripción de prueba, con la barra lateral mostrando el proveedor.

  Revisar a mano la calidad de la estimación de Gemini y anotar las métricas.
- [ ] 10.3 Definition of Done: tests en verde sin regresiones, documentación actualizada y specs coherentes con el código (`openspec-verify-change`).

## Workflow follow-up

- Archivar el cambio con `openspec-archive-change` tras la verificación, antes de empezar el cambio 3 (`add-response-cache`).
