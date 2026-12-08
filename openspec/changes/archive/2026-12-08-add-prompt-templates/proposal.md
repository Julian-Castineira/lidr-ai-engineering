# Proposal

## Why

El estimador de la Sesión 3 recibe solo una transcripción. Cómo debe ser la estimación (formato, nivel de detalle, tipo de proyecto) lo decide el modelo o, en el chat, el propio usuario al escribir. Por eso la calidad depende de cómo pregunte cada persona y no de una decisión de producto.

Además, el prompt es un fichero `.md` con `string.Template`: no admite condicionales ni inclusiones. Cada variante (otro formato, otro nivel de detalle) obligaría a duplicar el prompt o a montar el texto con condicionales en Python.

La Sesión 4 del Máster («Productos IA avanzados») pide dos cosas:
- que el usuario aporte **parámetros tipados** y no prompts;
- que el prompt viva en el backend como **plantillas Jinja2 versionadas** (`system.j2`, `user.j2`, `examples.j2`), cargadas con un loader y probadas sin llamar al LLM.

Este cambio cubre el lado del servicio. El formulario de Streamlit que sustituye al chat es el cambio siguiente, `replace-chat-with-estimation-form`.

Para quién:
- el consumidor de `POST /api/v1/estimate`, que elige tipo de proyecto, nivel de detalle y formato de salida y recibe siempre la misma estructura de prompt para los mismos parámetros;
- el autor y quien revise el prompt, que lo editan en ficheros legibles, con diff limpio y tests rápidos.

Objetivo: que el endpoint componga el prompt con una plantilla versionada a partir de parámetros validados, que la versión se pueda elegir y devolver en cada respuesta, y que la plantilla tenga tests que corren en milisegundos y sin red.

## What Changes

- **Parámetros de la estimación** (`app/schemas/estimation.py`):
  - enums `ProjectType` (`mobile_app`, `web_saas`, `internal_tool`, `data_pipeline`), `DetailLevel` (`summary`, `medium`, `detailed`) y `OutputFormat` (`phases_table`, `line_items`, `narrative`);
  - los tres son campos obligatorios de `EstimationRequest`, junto a `transcription`, que no cambia (de 50 caracteres al máximo configurado);
  - **BREAKING**: un cuerpo con solo `transcription` deja de ser válido (422). No hay consumidores externos de `/api/v1`, y el chat no usa el endpoint.
- **Respuesta:** `EstimationResponse` añade `prompt_version`. No se elimina ningún campo.
- **Plantillas Jinja2 versionadas** en `app/prompts/estimation/v3/`:
  - `system.j2`: rol, tipo de proyecto, tarifas, ejemplos (con `{% include "estimation/v3/examples.j2" %}`), un bloque condicional por `output_format`, otro por `detail_level` (con `detailed`, supuestos y rango de confianza por fase o partida) y las restricciones;
  - `user.j2`: la transcripción delimitada en `<transcripcion>`, con la etiqueta de cierre neutralizada;
  - `examples.j2`: recorre con `{% for %}` los ejemplos tipados de `app/context/examples.py`, con los costes calculados por código a partir de las tarifas configuradas.
  - La numeración sigue la de los prompts existentes (`v1` y `v2`) para no reusar un identificador con otro contenido.
- **Loader** (`app/prompts/loader.py`), el único módulo que toca las plantillas:
  - `render_estimation_prompt(request, version=...) -> tuple[str, str]` devuelve `(system, user)`;
  - `Environment` con `StrictUndefined`, `trim_blocks`, `lstrip_blocks` y sin autoescape;
  - las versiones se descubren en el disco y se validan contra esa lista antes de componer ninguna ruta;
  - emite el evento `prompt_rendered` con la plantilla, la versión y el SHA-256 del system prompt, nunca su contenido.
- **Elección de versión:**
  - `ESTIMATION_PROMPT_VERSION` fija la versión por defecto (`v3`), que se valida al arrancar;
  - `POST /api/v1/estimate?prompt_version=vN` la cambia para una petición; una versión que no existe se rechaza con 422 sin llamar al LLM.
- **Servicio:** `estimation_service.estimate` recibe el `EstimationRequest` y la versión, renderiza con el loader y llama a la pasarela con `system` y `user` separados, como ya hacía. La caché exact-match no cambia: su clave ya incluye el system prompt, así que parámetros distintos producen claves distintas.
- **Convivencia temporal con el chat:**
  - el chat de `streamlit_app.py` sigue funcionando sin cambios con el prompt `v2` (`estimation_system.v2.md`) y `build_chat_request`;
  - el cambio `replace-chat-with-estimation-form` elimina el chat, `estimation_system.v1.md` y `v2.md`, `string.Template` y los límites `CHAT_*`.

  Así la aplicación no queda rota entre los dos cambios.
- **Dependencia:** `jinja2` pasa a ser dependencia directa (ya estaba instalada como transitiva, en la 3.1.6).
- **Tests:**
  - `tests/unit/prompts/test_estimation_v3.py` con los tres tests del enunciado (la transcripción aparece en su bloque; `phases_table` frente a `narrative`; `detailed` frente a `summary`);
  - además: variable ausente con `StrictUndefined`, versión desconocida o con intento de salir del directorio, neutralización de la etiqueta de cierre, render determinista y evento `prompt_rendered`;
  - tests del endpoint y del servicio adaptados al nuevo contrato, y la prueba `live` de estimación con los parámetros.
- **Documentación:** README (cuerpo de la petición, parámetro `prompt_version`, plantillas), `.env.example` (`ESTIMATION_PROMPT_VERSION`), `CLAUDE.md` y el `context` de `openspec/config.yaml`.

### Fuera de alcance

- El formulario de Streamlit y la eliminación del chat: cambio `replace-chat-with-estimation-form`.
- Salida JSON estructurada, guardrails y caché semántica: se trabajan en el directo de la Sesión 4.
- `reference_projects` (bonus opcional del enunciado).
- Una segunda versión de las plantillas (`v4`): el mecanismo de versiones se prueba con plantillas de test en un directorio temporal.
- Selección de ejemplos por tipo de proyecto: se incluyen siempre los 5 ejemplos.

## Capabilities

### New Capabilities
- `prompt-templates`: carga y render de prompts desde plantillas Jinja2 versionadas por caso de uso. Cubre el descubrimiento y la validación de versiones, el error ante variables ausentes, el control de espacios, el render determinista y el evento de registro con hash.

### Modified Capabilities
- `estimation-api`: el cuerpo de `POST /api/v1/estimate` exige los tres parámetros tipados; se acepta `prompt_version` como query param; la respuesta incluye `prompt_version`.
- `estimation-context`: el prompt del endpoint pasa a ser la plantilla `v3`, con secciones que dependen de `output_format` y `detail_level`; los ejemplos se renderizan desde la plantilla; `v2` queda solo para el chat hasta el cambio siguiente.

## Impact

- **Código:** `app/schemas/estimation.py`, `app/prompts/` (nuevo paquete con `loader.py` y `estimation/v3/*.j2`), `app/services/estimation_service.py`, `app/routers/estimations.py`, `app/config.py` y `app/main.py` (validación de la versión al arrancar).
- **API pública:** el cuerpo de `POST /api/v1/estimate` cambia (**BREAKING**), se añade el query param `prompt_version` y el campo de respuesta `prompt_version`. El esquema OpenAPI de `/docs` refleja los enums.
- **Dependencias:** `jinja2>=3.1.6` como dependencia directa en `pyproject.toml` y `uv.lock`.
- **LLM:** mismo modelo y misma cadena (`claude-haiku-5-5` con respaldo `gemini-3.5-flash-lite`).
  - Coste y latencia: el system prompt `v3` tiene un tamaño parecido al de `v2` (rol, tarifas, 5 ejemplos, formato), así que se espera menos de 0,003 USD por estimación con Haiku y una latencia similar a la actual. Con `detailed` la salida será más larga.
  - Calidad: tests de plantilla en CI sin red, la prueba `live` con comprobaciones estructurales por formato, y una revisión manual de una estimación real por cada `output_format`, sobre la misma transcripción ficticia (unos 0,01 USD en total). La evaluación con un dataset de casos llega en la sesión de evals.
- **Riesgos:**
  - Los ejemplos tienen forma de partidas (tarea, rol, horas); con `phases_table` o `narrative` el modelo podría copiar su formato. Se mitiga indicando en el prompt que el formato lo fija la sección de formato y no los ejemplos, y se comprueba en la revisión manual.
  - La transcripción sigue siendo texto libre dentro del prompt (prompt injection). Se mantiene la delimitación y la instrucción de tratarla como datos; los guardrails llegan en el directo. No hay riesgo de inyección de plantilla, porque la transcripción entra como valor de una variable y no como plantilla.
- **Rollback:** revertir el merge del cambio. No hay datos ni migraciones. Las entradas de caché creadas con `v3` caducan por TTL y no afectan a otras versiones, porque la clave incluye el system prompt.
