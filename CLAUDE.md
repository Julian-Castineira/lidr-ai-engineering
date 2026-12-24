# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Propósito del repositorio

Repositorio **público** de entregas del Máster AI Engineering de LIDR. Es **una única aplicación que evoluciona sesión a sesión**: cada sesión construye sobre la anterior y puede añadir funcionalidades o refactorizar a fondo el código existente. `main` contiene siempre la versión acumulada.

## Estructura

- La aplicación vive en una sola estructura evolutiva, no en carpetas por sesión: paquete `app/` en la raíz con `main.py` (FastAPI, `lifespan` y `/health`), `config.py`, `logging_config.py` (registro estructurado con structlog y middleware `X-Request-ID`; los módulos registran eventos con `structlog.get_logger(__name__)` y campos, nunca contenido, y de un adjunto solo recuentos, nunca su nombre ni su texto; el logger de `pypdf` queda silenciado, porque sus avisos citan el documento; en los endpoints de sesión, ese mismo middleware añade a partir de la ruta el campo `session` (al crear la sesión, cuya ruta no lleva identificador, lo vincula el endpoint), con los 8 primeros caracteres del identificador, que es una credencial y nunca se registra completo), `routers/` (endpoints finos bajo `/api/v1`: `estimations.py`, con `POST /estimate` y `POST /estimate/stream` (SSE), y `sessions.py`, con `POST /sessions`, `GET /sessions/{session_id}` y el turno, `POST /sessions/{session_id}/estimate` y su variante en streaming `…/estimate/stream` (SSE: eventos `delta` y al final `done` o `error`; los errores HTTP salen antes de abrir el stream, y si el cliente corta, el turno se guarda solo si la estimación había terminado), los dos como formulario multipart, con un campo opcional `attachments` de ficheros PDF o `.docx`, y con la reserva del turno en una dependencia compartida (`reserved_turn`), que entrega el turno validado; un adjunto no válido es un 422 `attachment_*` con el formato de validación, un solo error y la posición del fichero en lugar de su nombre, y un cuerpo de más de 32 MiB, un 413), `schemas/` (contratos HTTP), `context/` (conocimiento precargado, CAG), `prompts/` (plantillas Jinja2 versionadas `<caso>/vN/{system,user,examples}.j2` y `loader.py`, que las renderiza con lista blanca de versiones; la versión de los endpoints sin sesión la fija `ESTIMATION_PROMPT_VERSION` (`v3`) y la de las sesiones `SESSION_PROMPT_VERSION` (`v4`, que incluye la memoria del proyecto), `project_memory/v1` es el prompt de extracción de la memoria, y una versión nueva es una carpeta nueva, nunca la edición de una entregada), la lógica en `services/` (`llm_gateway.py` es el único módulo que importa LiteLLM y es la vía de todas las consultas al LLM de los endpoints, con fallback entre proveedores; `llm_service.py` es el único que importa el SDK de Anthropic y lo usan los experimentos; `cache.py` es la caché de respuestas de la pasarela, en memoria o en Redis; `sessions.py` guarda las sesiones de estimación en la memoria del proceso tras el protocolo `SessionStore`, con ventana deslizante del historial; `project_memory.py` extrae con el LLM los cambios de la memoria del proyecto, a partir del mensaje del usuario y del texto de sus adjuntos, y los fusiona con código determinista, que es el único que escribe en ella porque ese texto vuelve al system prompt; lo que sale de la consulta con adjuntos solo puede añadir, y al principio de cada lista (`merge_additions`); retirar o sustituir queda para la consulta del mensaje, que no recibe nada de los adjuntos de su turno; `attachments.py` extrae en local el texto de los adjuntos con `pypdf` y `python-docx`, en un hilo, con los límites `ATTACHMENTS_*` y sin importar FastAPI; `session_service.py` orquesta el turno por fases (preparar, consultar y cerrar), que comparten el turno con streaming y sin él, con un único punto de guardado) y `ui/` (`estimation_client.py`, cliente httpx de las sesiones y del turno en streaming; `conversation.py`, el estado de la conversación que pinta la interfaz, con sus transiciones y sin Streamlit; `markdown.py`, cuyo `inert_markdown` deja sin efecto las imágenes y los diagramas Mermaid de un Markdown que no escribe la interfaz). Interfaz en `streamlit_app.py` (raíz): una conversación por turnos sobre una sesión del servicio, al que llama por HTTP con `app/ui/`, sin importar `app.services` ni necesitar API keys; el texto que no escribe ella se pinta sin interpretarlo (mensaje, memoria y nombres de fichero con `st.text`; la estimación, los avisos y los datos de las métricas, como Markdown sin HTML y pasado por `inert_markdown`). Scripts de experimentación en `experiments/` y tests en `tests/unit` (sin red) y `tests/live` (API real, opt-in).
- `docs/sesiones/sesion-NN.md`: memoria de cada entrega (enunciado resumido, qué se hizo, decisiones y cómo probarlo, más la verificación con las cifras reales de latencia, tokens y coste y el checklist del enunciado). Es lo primero que lee el profesor.
- `ejercicios/sesion-NN/`: solo para ejercicios independientes que no formen parte de la aplicación.
- Stack: Python 3.11+ con uv. Comandos: `uv sync`, `uv run pytest` (excluye los tests `live`), `uv run pytest -m live` (con coste), `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy app experiments streamlit_app.py`, `uv run uvicorn app.main:app --reload` (servicio, documentación en `/docs`; siempre con un solo worker, porque las sesiones viven en la memoria del proceso y se pierden al reiniciar), `uv run streamlit run streamlit_app.py` (interfaz de estimación; requiere el servicio levantado) y `docker compose up -d redis` (Redis opcional para la caché, con `CACHE_URL` en `.env`).

## Flujo de entrega por sesión

El profesor evalúa cada sesión por separado, así que este flujo no debe romperse:

1. Rama `sesion-NN` (dos dígitos) creada desde `main` actualizado, con la sesión anterior ya fusionada.
2. Pull request `sesion-NN → main` con la descripción de la entrega.
3. Al entregar, tag anotado `entrega-sesion-NN` sobre el último commit entregado.
4. Fusión en `main` en el momento de la entrega, sin esperar a la corrección, con **merge commit** (`--no-ff`); nunca squash ni rebase.
5. Las ramas `sesion-NN` no se borran, y ni ellas ni los tags `entrega-sesion-NN` se reescriben tras la entrega. Las correcciones por feedback van en una rama nueva o en la sesión siguiente.
6. Al cerrar cada sesión, añade su memoria en `docs/sesiones/` y su fila en el «Índice de entregas» del `README.md` (rama, PR, tag, memoria y estado). La actualización final de la fila (tag y estado «Entregada») se commitea en `sesion-NN` antes de crear el tag, para que la entrega la incluya y no haga falta un commit directo en `main`. Sube también la versión menor en `pyproject.toml` y `app/__init__.py`; un test comprueba que coinciden.

Los cambios que no son de una sesión (configuración, documentación general) van en ramas `chore/<descripción>`.

## Convenciones de código y tests

- **LiteLLM solo se importa desde `app/services/llm_gateway.py`.** Ese módulo fija `LITELLM_MODE=PRODUCTION` y el mapa de precios local antes de importarlo. Importado en otro sitio, LiteLLM copiaría el `.env` al entorno del proceso y descargaría precios de GitHub.
- **El coste se calcula con `app/services/pricing.py`**, con precios verificados en la documentación oficial y fechados en `PRICING_VERIFIED_ON`, nunca con la tabla de LiteLLM.
- **Todo presupuesto de contexto respeta el umbral de 100.000 tokens de prompt.** Por encima, `claude-haiku-5-5` cobra el tramo alto (5 veces más) a toda la petición. Cualquier límite que haga crecer el prompt (transcripción, historial de la sesión, memoria del proyecto, adjuntos) debe dejar el peor caso por debajo; un test de `tests/unit/prompts/test_session_prompts.py` vigila la suma de los valores por defecto.
- **Las comprobaciones entre campos de `Settings` (`app/config.py`) son validadores de campo, nunca de modelo.** El error de un `model_validator` lleva como entrada todas las variables leídas, incluidas las claves de los proveedores; el de un `field_validator` solo lleva el valor de su campo. Se declara sobre el campo que se define después y lee los anteriores en `ValidationInfo.data`, donde falta el que ya haya fallado (modelo: `_check_attachments_fit_in_the_body`; lo vigila `test_attachment_limits_error_does_not_carry_the_secrets`).
- **Tests unitarios sin red:**
  - el LLM se simula con `FakeLiteLLM` (`tests/conftest.py`) inyectado en `LLMGateway`;
  - los registros se comprueban con `structlog.testing.capture_logs` sobre los campos del evento, no buscando texto con `caplog`;
  - los documentos de prueba (PDF y Word) se generan en memoria con `tests/documents.py`: no se añaden ficheros binarios al repositorio. Los endpoints de sesión se prueban con el cliente de `tests/session_api.py`; un stream que hay que ver abierto o cortar, con su `LiveTurn`, que llama a la aplicación por ASGI. Los eventos SSE se leen con `tests/sse.py`;
  - la interfaz se prueba con `AppTest` contra un servicio simulado con `httpx.MockTransport`, y los formularios multipart que envía se leen con `tests/http_forms.py`.
- **Tests `live` (API real, con coste):**
  - `tests/live/test_memory_extraction_live.py` es la evaluación de `project_memory/v1` (menos de 0,02 USD cada pasada completa). Se ejecuta antes y después de tocar ese prompt o la forma en que `app/services/project_memory.py` compone sus consultas, con `uv run pytest -m live tests/live/test_memory_extraction_live.py -s`: al añadir los adjuntos detectó una regresión en un caso sin adjuntos;
  - la salida completa de una ejecución `live` se escribe en un fichero fuera del repositorio (por ejemplo, `… -s 2>&1 | tee <fichero>`). Las cifras de latencia, tokens y coste que imprime son las que se anotan en la memoria de la sesión y en las tareas de OpenSpec, y recuperarlas repitiendo la ejecución vuelve a costar.

## Git

- Mensajes de commit en español (prevalece sobre la regla global de commits en inglés).

## OpenSpec

El repo usa OpenSpec (`openspec/`, schema `spec-driven`) para los cambios no triviales: las specs vigentes en `openspec/specs/`, los cambios en curso en `openspec/changes/` y los cerrados en `openspec/changes/archive/`. Usa las skills `openspec-*` instaladas en lugar de un proceso paralelo. Cada funcionalidad de una sesión es un cambio de OpenSpec que se verifica con `openspec-verify-change` y se archiva antes de fusionar, de modo que `openspec/specs/` describe la aplicación completa.

`openspec/config.yaml` define el `context` del repo y las `rules` por artefacto (proposal, specs, design, tasks) que OpenSpec inyecta al generar cada artefacto. Mantén su `context` al día cuando cambien el stack, los modelos o la estructura.

## Seguridad

Repo público: nada de claves, `.env`, credenciales, datos reales ni nombres de clientes. Variables de entorno documentadas en `.env.example` sin valores reales.
