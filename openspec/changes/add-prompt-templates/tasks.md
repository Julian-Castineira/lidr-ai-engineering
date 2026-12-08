# Tasks

## 1. Dependencia

- [ ] 1.1 Ejecutar `uv add "jinja2>=3.1.6"` y comprobar que `jinja2` aparece como dependencia directa en `pyproject.toml`, que `uv.lock` se actualiza sin cambiar otras versiones y que `uv run pytest` sigue en verde (línea base sin regresiones).

## 2. Contrato de la petición y la respuesta

- [ ] 2.1 Escribir los tests de los esquemas en `tests/unit/test_estimation_schemas.py` y verificar que fallan:
  - los tres enums con sus valores exactos;
  - una petición válida con los tres parámetros;
  - un parámetro ausente o fuera de la lista se rechaza y el error enumera los valores admitidos;
  - `model_dump(mode="json")` serializa los enums como cadenas (`"mobile_app"`);
  - `EstimationResponse` exige `prompt_version`.
- [ ] 2.2 Añadir `ProjectType`, `DetailLevel` y `OutputFormat` y los campos nuevos de `EstimationRequest` (con su ejemplo de OpenAPI) y de `EstimationResponse` en `app/schemas/estimation.py` (diseño, decisión 7), y verificar que pasan los tests de 2.1.

## 3. Loader de plantillas

- [ ] 3.1 Crear el paquete `app/prompts/` (`__init__.py`) y escribir `tests/unit/prompts/test_loader.py` (con `__init__.py`) sobre plantillas mínimas en `tmp_path`, y verificar que fallan:
  - descubrimiento de versiones: la carpeta incompleta `v9` y los nombres que no cumplen `^v[1-9]\d*$` se ignoran, y el orden es numérico (`v2` antes de `v10`);
  - versión desconocida, `../../config` y `v3/../v1` producen `UnknownPromptVersionError` con las versiones disponibles, y no se lee ningún fichero;
  - una variable ausente rompe el render nombrando la variable (`StrictUndefined`);
  - un bloque condicional falso no deja líneas vacías sobrantes;
  - `<`, `&`, comillas, `{{ x }}` y `{% include "x" %}` dentro de un valor salen literales;
  - dos renders iguales dan el mismo resultado byte a byte;
  - con `capture_logs`, el evento `prompt_rendered` lleva `template`, `prompt_version` y `system_sha256` (64 hexadecimales), no contiene el texto del valor del usuario y su huella solo cambia cuando cambia el system.
- [ ] 3.2 Implementar `app/prompts/loader.py` con `PromptLoader` (raíz inyectable, `available_versions`, `render`, `Environment` con `StrictUndefined`, `trim_blocks`, `lstrip_blocks` y sin autoescape) y `UnknownPromptVersionError` (decisiones 1, 2, 3 y 9), y verificar que pasan los tests de 3.1, `ruff` y `mypy`.

## 4. Plantillas de estimación v3

- [ ] 4.1 Añadir a `tests/unit/test_examples.py` los tests de `example_view(example, rates)` y verificar que fallan: filas con tarea, rol, horas y coste formateados; total de horas, coste total, equipo y duración iguales a los de `render_example`; error que nombra el rol si falta su tarifa. Después, implementar `example_view` en `app/context/examples.py` reutilizando el cálculo actual (decisión 4) y verificar que pasan, sin cambios en los tests de `render_example`.
- [ ] 4.2 Escribir `tests/unit/prompts/test_estimation_v3.py` sobre las plantillas reales y verificar que fallan:
  - los 3 tests del enunciado:
    - la transcripción aparece literal dentro de `<transcripcion>…</transcripcion>` en el mensaje de usuario;
    - con `phases_table`, el system contiene la cabecera `Fase | Semanas | Horas | Coste (EUR) | Confianza (%)` y con `narrative` no;
    - con `detailed`, el system contiene la instrucción de supuestos por fase o partida y con `summary` no;
  - `line_items` exige `Tarea | Rol | Horas | Coste (EUR)` y no la tabla de fases; `narrative` exige tres párrafos y ninguna tabla; con `medium`, supuestos generales y sin supuestos por fase; con `summary`, el límite de 5 filas o fases;
  - los elementos comunes (título, total de horas, coste total, equipo y duración) aparecen con los tres formatos;
  - la etiqueta en español de cada `project_type` (por ejemplo, «aplicación móvil» con `mobile_app`) y cuatro system prompts distintos;
  - el orden de las secciones: rol < tarifas < ejemplo 1 < ejemplo 5 < formato de salida < nivel de detalle < restricciones;
  - las tarifas salen de la configuración;
  - los 5 ejemplos con los costes de `example_view` y el aviso de que el formato lo fija la sección de formato de salida;
  - la transcripción no aparece en el system;
  - una transcripción con `</transcripcion>` deja una sola etiqueta de cierre;
  - en las 36 combinaciones de parámetros no hay tres saltos de línea seguidos;
  - render determinista;
  - huella de inmutabilidad: el SHA-256 del system para una petición y unas tarifas fijas.
- [ ] 4.3 Escribir `app/prompts/estimation/v3/system.j2`, `user.j2` y `examples.j2` (decisión 5), con las restricciones de `v2` que se conservan y sin la sección de repreguntas. Implementar `render_estimation_prompt(request, version=None, *, settings=None)` (decisión 4) y verificar que pasan los tests de 4.2. Fijar la huella de inmutabilidad con el system definitivo.
- [ ] 4.4 Revisar a mano el system y el mensaje de usuario renderizados con `line_items`, `phases_table` y `narrative` (con `detailed` y `summary`) para una transcripción ficticia, y comprobar que el texto es coherente y no tiene huecos ni líneas sobrantes. Guardar los renders en el scratchpad, fuera del repo.

## 5. Versión por defecto y validación al arrancar

- [ ] 5.1 Escribir los tests de `ESTIMATION_PROMPT_VERSION` y verificar que fallan:
  - por defecto `v3`;
  - un valor que no cumple el patrón se rechaza nombrando la variable;
  - con `v99`, el arranque de la app (lifespan) falla con un error que nombra `ESTIMATION_PROMPT_VERSION` y las versiones disponibles;
  - `test_env_example_matches_settings` exige la variable en `.env.example`.
- [ ] 5.2 Añadir `estimation_prompt_version` a `app/config.py`, la comprobación al arrancar en `app/main.py` y la variable documentada en `.env.example` (decisión 6), y verificar que pasan los tests de 5.1 y los de `test_app.py` y `test_config.py`.

## 6. Servicio y endpoint

- [ ] 6.1 Adaptar los tests del endpoint en `tests/unit/test_estimate_endpoint.py` al cuerpo con parámetros y añadir los nuevos. Verificar que fallan:
  - el LLM recibe el system de `v3` y un único mensaje de usuario con la transcripción;
  - dos `output_format` distintos dan system distintos y el mismo mensaje de usuario;
  - un parámetro ausente o fuera de la lista y un cuerpo con solo `transcription` devuelven 422 sin llamar al LLM;
  - la respuesta incluye `prompt_version` `v3`;
  - `?prompt_version=v99` y `?prompt_version=../v3` devuelven 422 con las versiones disponibles y sin llamar al LLM;
  - `?prompt_version=v4` con un loader de prueba con `v3` y `v4` usa las plantillas de `v4` y lo devuelve en la respuesta;
  - misma transcripción y mismos parámetros dan un acierto de caché, y con otro `detail_level` no;
  - el evento `estimation_completed` lleva `prompt_version` `v3` y ningún registro contiene la transcripción;
  - `/openapi.json` incluye los valores de los enums y el query param `prompt_version`.
- [ ] 6.2 Cambiar `estimation_service.estimate` para que reciba `EstimationRequest` y `version` y renderice con el loader. Renombrar `PROMPT_VERSION` a `CHAT_PROMPT_VERSION` en el servicio, `streamlit_app.py` y sus tests, sin tocar el resto del chat (decisiones 7 y 8). Añadir al router el query param `prompt_version` con su validación y `prompt_version` en la respuesta (decisión 6). Verificar que pasan los tests de 6.1 y que los del chat (`test_chat_request.py`, `test_streamlit_app.py`, `test_estimation_prompt.py`) siguen en verde sin cambios de comportamiento.
- [ ] 6.3 Actualizar la prueba `live` `tests/live/test_estimate_live.py` para enviar los tres parámetros y comprobar la estructura por formato (cabecera de la tabla de partidas o de fases, o ausencia de tablas con `narrative`). Ejecutar `uv run pytest -m live tests/live/test_estimate_live.py` (unos 0,01 USD) y anotar latencia, tokens y coste reales.

## 7. Documentación

- [ ] 7.1 Actualizar el README y verificar que el `curl` documentado funciona contra el servicio levantado:
  - el ejemplo de `curl` con los tres parámetros;
  - la tabla de endpoints con `prompt_version` en la respuesta y el query param;
  - una sección de plantillas de prompts (estructura, versiones, `ESTIMATION_PROMPT_VERSION`, evento `prompt_rendered`);
  - el stack (Jinja2).
- [ ] 7.2 Actualizar `CLAUDE.md` (`app/prompts/` con `loader.py` y `<caso>/vN/*.j2`) y el `context` de `openspec/config.yaml` (plantillas Jinja2, versión vigente `v3`, `v2` solo para el chat hasta su sustitución, jinja2 en el stack) y verificar que no quedan referencias a `nombre.vN.md` como mecanismo vigente del endpoint.

## 8. Verificación final

- [ ] 8.1 Ejecutar `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .` y `uv run mypy app experiments streamlit_app.py` y verificar que todo pasa sin regresiones. Anotar el número de tests antes y después.
- [ ] 8.2 Levantar `uv run uvicorn app.main:app` y comprobar a mano:
  - `/docs` muestra los enums y `prompt_version`;
  - una estimación real por cada `output_format` con la misma transcripción ficticia;
  - una petición con `?prompt_version=v99` da 422;
  - el registro muestra `prompt_rendered` y `estimation_completed` con `prompt_version` `v3` y sin contenido.

  Anotar las cifras para la memoria de la sesión.
- [ ] 8.3 Arrancar `uv run streamlit run streamlit_app.py` y comprobar que el chat sigue funcionando con `v2` (una estimación y una repregunta).

## Workflow follow-up

- Verificar el cambio con `openspec-verify-change` y resolver o justificar sus hallazgos.
- Archivar el cambio y comprobar que `openspec/specs/` incorpora `prompt-templates` y los deltas de `estimation-api` y `estimation-context`.
- Continuar con el cambio `replace-chat-with-estimation-form`, que elimina el chat, `estimation_system.v1.md` y `v2.md`, `string.Template`, `CHAT_*` y los requisitos del chat.
