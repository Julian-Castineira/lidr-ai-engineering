# Sesión 04 · Productos IA avanzados

## Enunciado resumido

La sesión convierte el estimador en un producto. El ejercicio previo al directo («del chat a la interfaz de producto») corrige dos defectos del estimador de la Sesión 3 que nacen de la misma decisión: el prompting está en manos del usuario y el prompt vive como texto dentro del código.

| Parte | Qué pide |
|---|---|
| 1. Contrato y formulario | `EstimationRequest` y `EstimationResponse` con Pydantic v2, con los enums `ProjectType`, `DetailLevel` y `OutputFormat`, y un formulario `st.form` que envía el JSON tipado |
| 2. Plantillas | `app/prompts/estimation/vN/` con `system.j2`, `user.j2` y `examples.j2`, y un `loader.py` con `StrictUndefined` y `render_estimation_prompt(request, version)` |
| 3. Endpoint | `POST /estimate` con cuerpo tipado, prompt renderizado y mensajes `system` y `user` separados, y la versión del prompt en la respuesta |
| 4. Tests | Al menos tres tests de la plantilla, no del modelo: sin APIs externas y en milisegundos |

Quedan **fuera de alcance**, porque se ven en el directo: salida JSON estructurada, guardrails y caché semántica. El bonus `reference_projects` es opcional y no se ha hecho.

**Plazo:** domingo 13-12-2026, con el enlace de la rama enviado al menos dos días antes de la sesión en vivo del martes 15-12-2026.

## Qué se ha hecho

Son dos cambios de OpenSpec, cada uno con su propuesta, specs, diseño y tareas, verificados con `openspec-verify-change` y archivados en `openspec/changes/archive/2026-12-08-*`.

| Cambio | Qué añade | Dónde |
|---|---|---|
| `add-prompt-templates` (partes 2, 3 y 4 y el contrato de la parte 1) | Parámetros tipados, plantillas Jinja2 versionadas con su loader, versión del prompt por petición y en la respuesta | `app/schemas/estimation.py`, `app/prompts/`, `app/services/estimation_service.py` |
| `replace-chat-with-estimation-form` (formulario de la parte 1) | Formulario de Streamlit que llama al servicio por HTTP, endpoint en streaming con SSE y retirada del chat y de los prompts antiguos | `streamlit_app.py`, `app/ui/estimation_client.py`, `POST /api/v1/estimate/stream` |

### Parámetros tipados y plantillas versionadas

- **Contrato:**
  - `EstimationRequest` exige `project_type` (`mobile_app`, `web_saas`, `internal_tool`, `data_pipeline`), `detail_level` (`summary`, `medium`, `detailed`) y `output_format` (`line_items`, `phases_table`, `narrative`), además de la transcripción;
  - `EstimationResponse` añade `prompt_version`.
- **Plantillas** en `app/prompts/estimation/v3/`:
  - `system.j2`: rol, tipo de proyecto, tarifas, ejemplos (con `{% include %}`), un bloque condicional por formato de salida y otro por nivel de detalle, y las restricciones. Con `detailed` pide supuestos y confianza por fase o partida; con `summary`, como máximo 5 filas o fases;
  - `user.j2`: la transcripción dentro de `<transcripcion>`, con cualquier etiqueta de cierre interna neutralizada;
  - `examples.j2`: los 5 ejemplos tipados del contexto CAG, con horas y costes calculados por código con las tarifas configuradas.
- **Loader** (`app/prompts/loader.py`):
  - Jinja2 con `StrictUndefined`: una variable que falta es un error, no un texto vacío;
  - solo acepta versiones con forma `vN` que existan como carpeta con las tres plantillas, lo que impide el path traversal;
  - registra `prompt_rendered` con la versión y el SHA-256 del system prompt, nunca su contenido.
- **Versión:** `ESTIMATION_PROMPT_VERSION` (`v3`) fija la versión por defecto y se valida al arrancar; `?prompt_version=vN` la cambia para una petición. Una versión inexistente devuelve un 422 con las versiones disponibles, sin llamar al LLM.

### Formulario y estimación en streaming

- **Formulario** (`streamlit_app.py`): área de texto para la transcripción, tres selectores con etiquetas en español («Aplicación móvil», «Tabla de fases»…) que envían el valor del contrato, y el botón «Estimar». La transcripción vacía se rechaza sin llamar al servicio.
- **La interfaz es un cliente más de la API.** Llama por HTTP al servicio con el cliente httpx de `app/ui/estimation_client.py`: no importa la pasarela ni los servicios y no necesita API keys. Se configura con `ESTIMATION_API_URL` y `ESTIMATION_API_TIMEOUT_S` (180 s por estimación completa).
- **Streaming:** el nuevo `POST /api/v1/estimate/stream` responde con Server-Sent Events nativos de FastAPI:
  - `delta` por cada fragmento de texto;
  - al final, `done` (la misma respuesta que `POST /api/v1/estimate`) o `error` (`error_type` y mensaje genérico).

  La validación (422) se hace antes de abrir el stream, con dependencias compartidas por los dos endpoints, que comparten también la caché. El formulario pinta la estimación a medida que llega.
- **Barra lateral:** proveedor, modelo, uso de respaldo o de la caché, versión del prompt, motivo de finalización, tokens, latencia, coste y el `Request ID` de la estimación, que también aparece en todos los registros del servicio.
- **Errores:** servicio caído (con el comando para levantarlo), 422 del servicio, evento `error` a mitad del stream, respuesta inesperada y timeout. Tras un fallo no queda visible la estimación anterior.
- **Retirados:** el chat multiturno, los prompts `estimation_system.v1.md` y `v2.md` con `string.Template`, la configuración `CHAT_*` y la capacidad `estimation-chat` de las specs.

### Tests

| Momento | Tests sin red | Tests `live` (API real, opt-in) |
|---|---|---|
| Al empezar la sesión | 385 | 9 |
| Al terminar la sesión | 496 | 12 |

- **Plantilla** (`tests/unit/prompts/`): son los tres que pide el enunciado y otros más.
  - Los del enunciado: la transcripción aparece dentro de su bloque, `phases_table` frente a `narrative`, y `detailed` frente a `summary`.
  - Además: cada combinación de parámetros, variable ausente, versión inexistente o con `../`, neutralización de la etiqueta de cierre, render determinista, evento `prompt_rendered` y que no quede ningún prompt fuera de las plantillas versionadas.

  Corren en milisegundos y sin red.
- **Endpoint en streaming:** eventos en orden, 422 antes del stream, fallo antes y durante el texto, caché, registro, OpenAPI y un corte real de la conexión por ASGI.
- **Cliente e interfaz:** `httpx.MockTransport` y `streamlit.testing.AppTest`, sin servicio real ni claves.
- **`live`:** una estimación real con cada formato de salida y una en streaming.

## Decisiones

### Desviaciones respecto al enunciado

- **Las plantillas son `v3`, no `v1`.** El repositorio ya tenía prompts `v1` y `v2` (Sesiones 2 y 3), y reutilizar `v1` con otro contenido habría roto la trazabilidad de los registros y de la caché. Al retirar el chat se eliminaron esos dos ficheros; `v3` es la única versión.
- **El contrato está en `app/schemas/estimation.py`**, no en `app/schemas.py`, siguiendo la estructura por capas que el proyecto ya tenía.
- **El formulario llama a `POST /api/v1/estimate/stream` y no a `POST /estimate`.** El enunciado pide un POST con el JSON tipado; se mantiene ese contrato y se añade el streaming para no perder el pintado progresivo de la Sesión 3. `POST /api/v1/estimate` sigue disponible con el mismo cuerpo.
- **Se elimina el chat**, en lugar de mantenerlo junto al formulario: con parámetros tipados, las repreguntas libres vuelven a poner el prompting en manos del usuario, que es justo lo que el ejercicio quiere evitar.
- **Rama `sesion-04`:** el flujo de entregas del repositorio usa `sesion-NN`. La rama `pre-session-04` que pide el checklist apunta al mismo commit entregado.

### Hallazgos técnicos durante la implementación

- **FastAPI no cierra el generador del endpoint SSE cuando el cliente se desconecta.** Lo itera en el threadpool y lo abandona, así que el cierre quedaba en manos del recolector de basura. La prueba manual lo mostró: tras cortar la conexión, el registro se quedaba en `llm_call_started`, sin cierre de la llamada al proveedor ni evento final. El arreglo:
  - una dependencia con `yield` (`stream_closer`) cierra el stream al terminar la petición, porque su salida se ejecuta después de que termine el productor SSE;
  - la pasarela cierra en un `finally` el stream de LiteLLM, que libera la conexión HTTP con el proveedor.

  Tras el corte se registra `estimation_cancelled` y el resultado no se guarda en caché. Lo reproduce un test por ASGI que fallaba antes del arreglo.
- **Si el corte llega antes del primer fragmento, el cierre espera a que llegue.** Un hilo no se puede interrumpir, y con el razonamiento adaptativo Haiku 5.5 tarda unos 6 s en emitir texto. Queda documentado en el diseño.
- **El ping SSE renueva el timeout de lectura de httpx**, así que un timeout por operación nunca saltaría. El cliente mide él mismo el plazo total de la estimación.
- **Una variable de entorno vacía cuenta como no definida** en la configuración del proyecto: `ESTIMATION_API_URL=` toma el valor por defecto en lugar de fallar.

### Privacidad y seguridad

- **La interfaz no tiene claves:** solo el servicio las lee de `.env`.
- **HTML de la estimación:** se muestra como Markdown sin HTML; un `<script>` en la respuesta del modelo no se interpreta.
- **Plantillas:** solo se renderizan versiones de una lista blanca descubierta en el disco, sin componer rutas con la entrada del usuario.
- **Registros:** `prompt_rendered` guarda la huella del system prompt, no su contenido; ningún evento incluye transcripciones ni estimaciones.

## Cómo probarlo

```bash
uv sync
cp .env.example .env                 # ANTHROPIC_API_KEY (y GEMINI_API_KEY para el respaldo)

# Sin coste
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy app experiments streamlit_app.py

# Con la API real (unos 0,006 USD)
uv run pytest -m live tests/live/test_estimate_live.py
```

**Formulario (el ejercicio):** dos terminales.

```bash
uv run uvicorn app.main:app                   # el servicio
uv run streamlit run streamlit_app.py         # la interfaz, en http://localhost:8501
```

1. Pega una transcripción, elige los tres parámetros y pulsa «Estimar»: la estimación llega en streaming y la barra lateral muestra las métricas y el `Request ID`.
2. Repite el envío: sale de la caché, con coste 0.
3. Para uvicorn y vuelve a enviar: la interfaz indica cómo levantar el servicio.

**Plantillas por petición:** `POST /api/v1/estimate?prompt_version=v99` devuelve 422 con las versiones disponibles; `/docs` documenta los dos endpoints y sus parámetros.

## Verificación

- **Sin red:** 496 tests en verde, sin regresiones en los de las sesiones anteriores. `ruff check`, `ruff format --check` y `mypy --strict` sin errores. `openspec validate --specs` en verde.
- **Con la API real (08-12-2026):** los 12 tests `live` pasan. Cifras con `claude-haiku-5-5`, `web_saas` y `medium`, sin caché:

  | Prueba | Resultado |
  |---|---|
  | `live`, `line_items` | 8,6 s, 3.599 + 1.637 tokens, 0,00118 USD |
  | `live`, `phases_table` | 9,5 s, 3.645 + 2.276 tokens, 0,00150 USD |
  | `live`, `narrative` | 9,5 s, 3.586 + 2.079 tokens, 0,00140 USD |
  | `live`, streaming `line_items` | 121 fragmentos, 7,2 s, 3.599 + 1.432 tokens, 0,00108 USD; la concatenación coincide con `estimation` |
  | Endpoint, `line_items` (uvicorn, `APP_ENV=production`) | 6,9 s, 3.498 + 1.411 tokens, 0,00106 USD. 50 h y 2.850,00 EUR, con la suma de la tabla correcta |
  | Endpoint, `?prompt_version=v99` y `../v3` | 422 con `available: ["v3"]`, sin llamar al LLM |
  | Stream, `phases_table` | 147 fragmentos, 9,4 s, 3.544 + 1.830 tokens, 0,00127 USD |
  | Stream idéntico | `cache_hit: true`, 0,2 ms, coste 0; en el registro, `llm_cache_hit` |
  | Corte tras 5 fragmentos | `estimation_cancelled` al momento, sin `llm_call_completed` ni guardado en caché |
  | Formulario en el navegador | Los tres formatos con pintado progresivo, métricas y `Request ID`; repetición desde la caché; aviso con el servicio parado |

  Coste total de la verificación real: menos de 0,03 USD.
- **Verificación de OpenSpec:** los dos cambios pasaron `openspec-verify-change` sin hallazgos críticos. El aviso del segundo (un escenario sin test: «Sin prompts fuera de las plantillas») se corrigió antes de archivar. La sugerencia restante, que el pintado progresivo no tiene test automático porque `AppTest` no observa los estados intermedios, queda cubierta por el test del cliente y por la prueba en el navegador.

### Checklist del ejercicio

- [x] Rama con todos los cambios (`sesion-04`, y `pre-session-04` en el mismo commit).
- [x] Contrato con los enums, `EstimationRequest` y `EstimationResponse` (en `app/schemas/estimation.py`).
- [x] Cliente con `st.form` que hace POST con el JSON tipado (a `POST /api/v1/estimate/stream`).
- [x] `app/prompts/estimation/vN/` con `system.j2`, `user.j2` y `examples.j2`, y `loader.py` con `StrictUndefined` (versión `v3`).
- [x] `POST /estimate` refactorizado: mensajes `system` y `user` separados y `prompt_version` en la respuesta.
- [x] Al menos 3 tests de la plantilla en verde.
- [x] README con cómo se levanta el proyecto y cómo se ejecutan los tests.
- [ ] (Opcional) Captura o GIF de la interfaz funcionando.
- [ ] Enlace de la rama enviado a Santiago al menos dos días antes de la sesión en vivo (lo envía el autor).
