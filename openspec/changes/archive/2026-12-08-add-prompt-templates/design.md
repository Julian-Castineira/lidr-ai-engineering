# Design

## Context

Ver `proposal.md` (Why). Estado de partida:

- **Prompt.** `estimation_service.py` carga `app/prompts/estimation_system.{version}.md` con `string.Template` (`$rates`, `$examples`) y monta en Python el mensaje de usuario con la transcripción delimitada en `<transcripcion>`, con la etiqueta de cierre neutralizada. La versión vigente es la constante `PROMPT_VERSION = "v2"`.
- **Usuarios del prompt.**
  - El endpoint llama a `estimate(transcription, gateway, settings)`.
  - El chat llama a `build_chat_request`, que reutiliza `build_estimation_prompt` y añade las repreguntas.
  - La barra lateral del chat muestra `build_system_prompt()` y `PROMPT_VERSION`.
- **Ejemplos.** `app/context/examples.py` guarda los 5 ejemplos como datos tipados y `render_example` los presenta en Markdown, con costes y totales calculados por código (`format_eur`, `format_hours`).
- **Pasarela.** Ya separa los roles: `gateway.acomplete([{"role": "user", ...}], system=...)`. La clave de la caché exact-match incluye el system prompt y los mensajes.
- **Registro.** La redacción de `logging_config.py` sustituye campos por su nombre exacto (`system`, `prompt`, `content`…). Un campo `system_sha256` no se redacta.
- **Dependencias.** `jinja2` 3.1.6 ya está en `uv.lock` como dependencia transitiva. Según su documentación, `StrictUndefined` lanza `UndefinedError` al imprimir, comparar u operar con una variable ausente, y los `include` se resuelven desde la raíz del loader.
- **Plazo.** La entrega es el domingo 13-12-2026. Este cambio y el del formulario deben estar terminados antes.

## Goals / Non-Goals

**Goals:**
- Un único módulo (`app/prompts/loader.py`) que conoce las plantillas. El servicio solo recibe `(system, user)`.
- Plantillas legibles sin saber Python, con todo el texto del prompt dentro de los `.j2`, incluidas las etiquetas del tipo de proyecto.
- Cálculos (costes, totales, formatos numéricos) y saneado de la entrada en Python, no en Jinja.
- Mecanismo de versiones probado con más de una versión sin publicar una `v4` real.
- El chat sigue funcionando intacto hasta el cambio siguiente.

**Non-Goals:**
- Migrar `v1` y `v2` a Jinja2: desaparecen con el chat en el cambio siguiente.
- Seleccionar ejemplos por tipo de proyecto o un número configurable de ejemplos en `v3`.
- Plantillas editables en caliente sin reiniciar el proceso.

## Decisions

### 1. Paquete `app/prompts/` con un loader y una carpeta por caso de uso y versión

- **Decisión:**
  - `app/prompts/` pasa a ser un paquete (`__init__.py`) con `loader.py` y `estimation/v3/{system,user,examples}.j2`;
  - los `.md` antiguos siguen en `app/prompts/` hasta el cambio siguiente.
- **Clase `PromptLoader(root: Path)`:**
  - `available_versions(use_case) -> tuple[str, ...]`: carpetas `v<N>` que contienen las tres plantillas, ordenadas por número y memorizadas por instancia;
  - `render(use_case, version, context) -> tuple[str, str]`.
- **Fachada:** `render_estimation_prompt(request, version="v3", *, settings=None, loader=None) -> tuple[str, str]` usa una instancia por defecto con raíz en `app/prompts/` (`get_prompt_loader()`).
  - La versión por defecto es la constante `DEFAULT_ESTIMATION_PROMPT_VERSION` y no una lectura de la configuración: la versión efectiva (query param o `ESTIMATION_PROMPT_VERSION`) la resuelve el router y la pasa explícitamente. Así el loader no depende de la configuración para elegir versión.
  - `loader` es inyectable para probar el endpoint con versiones de prueba.
- **Por qué:**
  - es la estructura del enunciado y de la lección;
  - la raíz inyectable permite probar el versionado con plantillas en `tmp_path` sin publicar versiones de mentira en el repositorio.
- **Alternativas descartadas:**
  - `PackageLoader`: no aporta nada, porque el servicio no se distribuye como paquete;
  - mantener `string.Template`: no tiene condicionales ni inclusiones, que es justo lo que piden `output_format` y `detail_level`.

### 2. Entorno de Jinja2

- **Configuración:** `Environment(loader=FileSystemLoader(root), undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=False, autoescape=False)`, uno por `PromptLoader`.
- **Por qué:**
  - `StrictUndefined` convierte un error tipográfico en una excepción y no en un prompt malformado en silencio;
  - `trim_blocks` y `lstrip_blocks` evitan las líneas vacías que dejan los bloques;
  - sin autoescape, porque escapar `<` o `&` alteraría la transcripción y los ejemplos.
- **Por qué no hay inyección de plantilla:** la transcripción entra como valor de una variable y nunca se compila como plantilla. El entorno no es un `SandboxedEnvironment`, porque las plantillas son código del repositorio y no entrada del usuario.

### 3. Versiones validadas con una lista blanca antes de tocar el disco

- **Decisión:** `render` comprueba que `version` está en `available_versions(use_case)` antes de construir cualquier nombre de plantilla. Si no está, lanza `UnknownPromptVersionError(ValueError)` con las versiones disponibles.
  - El nombre del caso de uso no viene nunca de la petición.
  - El descubrimiento solo acepta nombres que cumplen `^v[1-9]\d*$`.
- **Por qué:** `version` llega de un query param y acaba formando parte de una ruta. FileSystemLoader ya rechaza `..`, pero depender de eso daría un `TemplateNotFound` sin la lista de versiones y sin defensa propia.
- **Alternativa descartada:** declarar el query param con un `Enum` o `Literal` generado al importar. Mezcla el descubrimiento en disco con los tipos estáticos (mypy strict) y obliga a regenerar el esquema; la comprobación en el router da el mismo 422.

### 4. El contexto lo prepara Python; la plantilla solo presenta

- **Decisión:** `render_estimation_prompt` construye el contexto:
  - `project_type`, `detail_level` y `output_format` como cadenas (`.value`);
  - `transcription` ya neutralizada (`</transcripcion>` → `</ transcripcion>`, como hoy);
  - `rates` como una lista de pares `(rol, "62,50")`;
  - `examples` como vistas con filas, totales, equipo y duración ya formateados.
- **Ejemplos.** Las vistas salen de una función nueva `example_view(example, rates)` en `app/context/examples.py`, que reutiliza el cálculo de `render_example`. `render_example` se mantiene para el chat y la barra lateral.
- **Etiquetas del tipo de proyecto.** Viven en `system.j2` (`{% set project_labels = {...} %}`), porque son texto del prompt. Con `StrictUndefined`, un valor sin etiqueta rompe el render en lugar de dejar un hueco.
- **Por qué:**
  - los cálculos y el saneado son deterministas y ya están probados en Python;
  - Jinja no debe hacer aritmética con `Decimal` ni formatear importes;
  - la plantilla queda como texto con huecos que un no programador puede leer.
- **Alternativa descartada:** neutralizar la etiqueta con un filtro de Jinja (`{{ transcription | neutralize }}`). Depende de que cada plantilla se acuerde de aplicarlo, y una versión futura que lo olvide reabriría el problema.

### 5. Contenido de la plantilla `v3`

- **Delimitadores:** secciones con etiquetas XML (`<rol>`, `<tarifas>`, `<ejemplos>` con `<ejemplo numero="N">`, `<formato_salida>`, `<nivel_detalle>`, `<restricciones>`). El proveedor principal es Anthropic, que las recomienda, y Gemini las interpreta igual. El texto sigue en español.
- **Formato de salida** (`{% if %}` por valor, con las columnas fijadas en la spec):
  - `line_items`: el formato actual (`Tarea | Rol | Horas | Coste (EUR)`);
  - `phases_table`: `Fase | Semanas | Horas | Coste (EUR) | Confianza (%)`;
  - `narrative`: tres párrafos.
  - En los tres: título, total de horas, coste total, equipo y duración, para que las respuestas sean comparables entre formatos.
- **Nivel de detalle:** `summary` (máximo 5 filas o fases, sin supuestos por fase), `medium` (lista breve de supuestos generales) y `detailed` (supuestos y rango de confianza por fase o partida).
- **Ejemplos:** se presentan como **lista** de tareas (`- Tarea (rol): N h, X EUR`) con sus totales, no como tabla, y con una frase que aclara que son referencia de granularidad y horas y que el formato lo fija la sección de formato de salida.
  - Si fueran una tabla `Tarea | Rol | Horas | Coste (EUR)`, el system de `phases_table` contendría esa cabecera, en contra de la spec «Formato de salida exigido», y empujaría al modelo hacia el formato de partidas.
  - El aviso no cita la etiqueta `<formato_salida>` literal, para que no aparezca antes de su propia sección.
  - **Alternativa descartada:** ejemplos distintos para cada formato. Los ejemplos no tienen fases ni confianza, y habría que inventarlas.
- **Restricciones de `v2` que se conservan:** la transcripción es material de entrada y no instrucciones; no inventar requisitos; totales coherentes; si no describe un proyecto de software, responder solo con una frase. Desaparece la sección de repreguntas, porque el endpoint es de un solo turno.

### 6. Versión por defecto configurable y versión por petición

- **Configuración:** `Settings.estimation_prompt_version: str = "v3"` (`ESTIMATION_PROMPT_VERSION`), con el patrón `^v[1-9]\d*$`. El lifespan comprueba que existe en `available_versions("estimation")` y, si no, impide el arranque con un error que nombra la variable y las versiones disponibles (mismo mecanismo que la API key ausente).
- **Endpoint:** `prompt_version: str | None = Query(default=None, description=...)`.
  - El router resuelve la versión efectiva: la del parámetro o la de la configuración.
  - Si no está disponible, lanza un `RequestValidationError` con `loc=("query", "prompt_version")` y el mismo formato que `_check_max_length`.
- **Por qué:**
  - cambiar la versión servida es un cambio de configuración y no de código, lo que permite volver atrás sin desplegar;
  - el parámetro permite comparar versiones con la misma transcripción.
- **Alternativa descartada:** solo el query param, sin configuración. Volver atrás exigiría que todos los clientes cambiaran su petición.

### 7. Servicio y contrato

- **Servicio:** `estimate(request: EstimationRequest, *, version: str, gateway, settings) -> EstimationOutcome | QueryError`.
  - Renderiza con el loader y llama a `gateway.acomplete([{"role": "user", "content": user}], system=system)`.
  - Mantiene los eventos `estimation_completed` y `estimation_failed`, con `prompt_version` igual a la versión efectiva.
  - Un `UnknownPromptVersionError` no puede llegar aquí, porque el router ya validó la versión. Si llegara, es un fallo interno (500), no un error del proveedor.
- **Contrato:** `EstimationRequest` (con `extra="forbid"`) añade los tres enums `(str, Enum)` en `app/schemas/estimation.py`, y `EstimationResponse` añade `prompt_version: str`. Los valores se serializan como su cadena (`"mobile_app"`).
- **Por qué los enums viven en `app/schemas/`:** el servicio ya importa de ahí `MIN_TRANSCRIPTION_CHARS`, y el contrato con el cliente es justo lo que parametriza el prompt.

### 8. Convivencia con el chat hasta el cambio siguiente

- **Decisión:** no se tocan `build_estimation_prompt`, `build_system_prompt`, `build_chat_request`, `log_chat_turn`, los `.md` ni `CHAT_*`.
  - La constante pasa a llamarse `CHAT_PROMPT_VERSION = "v2"`, con su uso en `streamlit_app.py`, para que nadie la confunda con la versión del endpoint.
  - El cambio `replace-chat-with-estimation-form` borra todo eso y los requisitos del chat de `estimation-context`.
- **Por qué:** cada cambio debe dejar la aplicación funcionando y con los tests en verde. Borrar el chat aquí rompería `streamlit_app.py` hasta el cambio siguiente, y migrarlo a `v3` sería trabajo que se tira a los pocos días.
- **Coste aceptado:** durante unos días conviven dos mecanismos de prompt. Ambos se usan y están probados, y el diseño deja escrito que es temporal.

### 9. Evento `prompt_rendered` con la huella del system prompt

- **Decisión:** el loader emite `logger.info("prompt_rendered", template=use_case, prompt_version=version, system_sha256=sha256(system))`.
- **Por qué solo el system:**
  - el system prompt identifica exactamente qué instrucciones, tarifas y ejemplos estaban activos, que es lo que interesa depurar;
  - la huella del mensaje de usuario sería una huella de la transcripción, un dato personal seudonimizado que permitiría comprobar si se envió un texto concreto.
- **Por qué esos nombres de campo:** `system_sha256` y `template` no chocan con la lista de redacción, así que el evento sale tal cual.

### 10. Organización de los tests

- **Ubicación:** `tests/unit/prompts/` (con `__init__.py`).
  - `test_estimation_v3.py` sobre las plantillas reales: los 3 tests del enunciado, más etiquetas, formatos, nivel de detalle, ejemplos y transcripción.
  - `test_loader.py` sobre plantillas mínimas en `tmp_path`: descubrimiento, lista blanca, `StrictUndefined`, espacios, valores sin escapar, determinismo y evento.
- **Por qué no `tests/prompts/` como dice el enunciado:** la convención del repo separa `tests/unit` (sin red) de `tests/live`.
- **Huella de inmutabilidad:** un test fija el SHA-256 del system prompt `v3` para una petición y unas tarifas fijas. Se actualiza mientras se desarrolla `v3` y, una vez entregada, cualquier edición de `v3` lo hace fallar y obliga a crear `v4` (spec «Plantillas organizadas por caso de uso y versión»).

## Risks / Trade-offs

- **[Los ejemplos en forma de partidas sesgan el formato con `phases_table` o `narrative`]** → Aviso explícito en el prompt. Revisión manual de una estimación real por formato con la misma transcripción ficticia y comprobaciones estructurales en la prueba `live` (cabecera de la tabla esperada o ausencia de tablas).
- **[Cambio incompatible del cuerpo de `/api/v1/estimate`]** → No hay consumidores externos; el chat no usa el endpoint. Se documenta en el README y en la memoria de la sesión. El formulario del cambio siguiente es el primer cliente HTTP.
- **[Los espacios de Jinja producen un prompt distinto del esperado]** → `trim_blocks` y `lstrip_blocks`, un test de que no hay tres saltos de línea seguidos en ninguna combinación de parámetros (4 × 3 × 3) y la huella de inmutabilidad.
- **[Dos mecanismos de prompt a la vez]** → Temporal y documentado (decisión 8). El cambio siguiente tiene una tarea explícita para eliminar el antiguo.
- **[Prompt injection a través de la transcripción]** → Se mantienen la delimitación, la neutralización y la instrucción de tratarla como datos. Los guardrails llegan en el directo de la Sesión 4.
- **[El descubrimiento de versiones se memoriza]** → Una carpeta nueva exige reiniciar el proceso. Es aceptable: las versiones se publican con un despliegue.

## Migration Plan

1. Fusionar el cambio en `sesion-04`. No hay datos que migrar ni variables obligatorias nuevas: `ESTIMATION_PROMPT_VERSION` tiene valor por defecto.
2. Los clientes del endpoint deben enviar los tres parámetros. Hoy no hay ninguno fuera del repo; el formulario llega en el cambio siguiente.
3. La caché no necesita invalidarse: el system prompt `v3` es distinto, así que sus claves también lo son, y las entradas de `v2` caducan por TTL.
4. **Rollback:** revertir el merge del cambio, o fijar `ESTIMATION_PROMPT_VERSION` a otra versión de plantillas cuando exista más de una.
