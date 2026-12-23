# AI Engineering · Máster de Ingeniería de IA (LIDR)

Repositorio de entregas del programa **AI Engineering**: una única aplicación que se construye y evoluciona sesión a sesión.

**Autor:** Julián Castiñeira
**GitHub:** [@Julian-Castineira](https://github.com/Julian-Castineira)
**LinkedIn:** [Julián Castiñeira](https://www.linkedin.com/in/juliancastineira/)

## Descripción

Cada sesión del máster amplía o modifica la aplicación anterior. La rama `main` contiene siempre la versión acumulada; cada entrega se puede revisar por separado a través de su rama, su pull request y su tag.

## Cómo revisar una entrega

| Qué revisar | Dónde |
|-------------|-------|
| Solo los cambios de la sesión | Pull request `sesion-NN → main` |
| La aplicación completa tal como se entregó | Tag `entrega-sesion-NN` |
| El trabajo realizado durante la sesión | Rama `sesion-NN` |
| La memoria de la entrega | `docs/sesiones/sesion-NN.md` |

## Estructura

```
.
├── app/                   # Aplicación (paquete Python)
│   ├── main.py            # FastAPI: arranque, /health y routers bajo /api/v1
│   ├── config.py          # Configuración desde variables de entorno / .env
│   ├── logging_config.py  # Registro estructurado (structlog) y X-Request-ID
│   ├── routers/           # Endpoints finos: validan, delegan en services y traducen errores
│   ├── schemas/           # Contratos HTTP (petición y respuesta)
│   ├── context/           # Conocimiento precargado en el contexto (CAG): ejemplos
│   ├── prompts/           # Plantillas Jinja2 versionadas (<caso>/vN/*.j2) y su loader
│   ├── services/          # Lógica: pasarela LiteLLM con fallback, caché, sesiones, memoria del proyecto y cliente del SDK
│   └── ui/                # Cliente HTTP (httpx, SSE) de la interfaz contra el servicio
├── streamlit_app.py       # Interfaz del estimador (Streamlit): formulario sobre la API
├── experiments/           # Scripts de experimentación con la API (NN_tema.py)
├── tests/
│   ├── unit/              # Tests sin red ni API key (LLM simulado)
│   └── live/              # Pruebas contra la API real (opt-in, con coste)
├── docs/
│   └── sesiones/          # Memoria de cada entrega (sesion-NN.md)
├── ejercicios/            # Solo ejercicios independientes de la aplicación (sesion-NN/)
├── openspec/              # Specs de la aplicación y cambios por sesión
├── pyproject.toml         # Proyecto y dependencias (uv)
├── docker-compose.yml     # Redis local para la caché de respuestas (opcional)
└── .env.example           # Variables de entorno documentadas, sin valores reales
```

Stack: Python 3.11+ con [uv](https://docs.astral.sh/uv/), FastAPI + uvicorn (con Server-Sent Events y formularios multipart con python-multipart), Streamlit, httpx (cliente de la interfaz), LiteLLM 1.111 (pasarela multiproveedor), redis-py 8 (caché opcional en Redis), structlog 26 (registro estructurado), SDK oficial `anthropic` 2.x (API `2026-10-21`, experimentos), Jinja2 3.1 (plantillas de prompts), Pydantic Settings, pytest, ruff y mypy. Modelo principal: `claude-haiku-5-5`; respaldo: `gemini-3.5-flash-lite`.

## Índice de entregas

| Sesión | Descripción | Rama | PR | Tag | Memoria | Estado |
|--------|-------------|------|----|-----|---------|--------|
| 01 | LLMs y setup: cliente de la Messages API de Anthropic con métricas, errores tipados y experimentos de parámetros | `sesion-01` | [#2](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/2) | [`entrega-sesion-01`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-01) | [sesion-01.md](docs/sesiones/sesion-01.md) | Entregada |
| 02 | Arquitectura CAG: API FastAPI que estima proyectos a partir de la transcripción de una reunión, con ejemplos y tarifas precargados en el contexto | `sesion-02` | [#4](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/4) | [`entrega-sesion-02`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-02) | [sesion-02.md](docs/sesiones/sesion-02.md) | Entregada |
| 03 | Wrappers de modelos: chat en Streamlit con streaming, pasarela multiproveedor (LiteLLM) con fallback a Gemini, caché de respuestas y registro estructurado con trazabilidad por petición | `sesion-03` | [#5](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/5) | [`entrega-sesion-03`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-03) | [sesion-03.md](docs/sesiones/sesion-03.md) | Entregada |
| 04 | Productos IA avanzados: parámetros tipados, plantillas Jinja2 versionadas del prompt y formulario de Streamlit sobre la API con estimación en streaming (SSE) | `sesion-04` | [#7](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/7) | [`entrega-sesion-04`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-04) | [sesion-04.md](docs/sesiones/sesion-04.md) | Entregada |

## Cómo ejecutar

Requisitos: [uv](https://docs.astral.sh/uv/getting-started/installation/) (instala Python 3.12 si hace falta) y una API key de Anthropic.

```bash
uv sync                      # crea .venv e instala dependencias desde uv.lock
cp .env.example .env         # y rellena ANTHROPIC_API_KEY en .env
```

Calidad (sin red ni API key):

```bash
uv run pytest                # tests unitarios; el smoke test real queda excluido
uv run ruff check .
uv run ruff format --check .
uv run mypy app experiments streamlit_app.py
```

Llamadas reales a la API (tienen coste, del orden de céntimos):

```bash
uv run pytest -m live                         # Anthropic, Gemini, fallback real, estimaciones (tres formatos y streaming) y una sesión de tres turnos
uv run python -m experiments.01_basic         # ver experiments/ para el resto (01 a 08)
```

### Servicio HTTP (estimador CAG)

```bash
uv run uvicorn app.main:app --reload          # http://127.0.0.1:8000, documentación en /docs
```

Sin la clave del proveedor principal (`ANTHROPIC_API_KEY` por defecto) el servicio no arranca. Cada estimación hace una llamada al modelo (menos de 0,003 USD con Haiku):

```bash
curl -s http://127.0.0.1:8000/health

curl -s -X POST http://127.0.0.1:8000/api/v1/estimate \
  -H "Content-Type: application/json" \
  -d '{"transcription": "Cliente: necesitamos una landing para captar alumnos conectada a HubSpot y un blog para publicar noticias dos veces al mes.", "project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}'
```

En Windows con Git Bash, si el texto lleva acentos y la respuesta es 400 («error parsing the body»), envía el JSON desde un fichero UTF-8 con `--data-binary @body.json` o usa `/docs`.

La petición lleva, además de la transcripción (50 a `ESTIMATION_MAX_TRANSCRIPTION_CHARS` caracteres), tres parámetros obligatorios de valores cerrados:

| Parámetro | Valores | Efecto en el prompt |
|---|---|---|
| `project_type` | `mobile_app`, `web_saas`, `internal_tool`, `data_pipeline` | Tipo de proyecto en el rol y la tarea |
| `detail_level` | `summary`, `medium`, `detailed` | Como máximo 5 filas o fases; supuestos generales; supuestos y confianza por fase o partida |
| `output_format` | `line_items`, `phases_table`, `narrative` | Tabla `Tarea \| Rol \| Horas \| Coste (EUR)`; tabla `Fase \| Semanas \| Horas \| Coste (EUR) \| Confianza (%)`; tres párrafos sin tablas |

| Endpoint | Respuesta |
|---|---|
| `GET /health` | `{status, version, environment}` |
| `POST /api/v1/estimate[?prompt_version=vN]` | `{estimation, model, provider, fallback_used, cache_hit, prompt_version, usage{input_tokens, output_tokens, total_tokens}, finish_reason, latency_ms, cost_usd, created_at}` |
| `POST /api/v1/estimate/stream[?prompt_version=vN]` | `text/event-stream`: eventos `delta` (fragmento de texto), y al final `done` (la misma respuesta que `/estimate`) o `error` (`{error_type, message}`) |

Errores: 422 (petición inválida, versión de prompt inexistente o negativa del modelo), 502 (fallo del proveedor), 503 (límite de peticiones, configuración o `all_providers_failed`) y 504 (timeout), con cuerpo `{"detail": {"error_type", "message"}}`. Todas las respuestas llevan la cabecera `X-Request-ID`.

En el endpoint en streaming, la validación (422) se hace antes de abrir el stream; un fallo del proveedor después llega como evento `error`, porque la respuesta ya empezó con 200. Si el cliente corta la conexión, el servicio abandona la llamada al proveedor, registra `estimation_cancelled` y no guarda nada en caché:

```bash
curl -N -X POST http://127.0.0.1:8000/api/v1/estimate/stream \
  -H "Content-Type: application/json" \
  -d '{"transcription": "Cliente: necesitamos una landing para captar alumnos conectada a HubSpot y un blog para publicar noticias dos veces al mes.", "project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}'
```

### Sesiones de estimación

Una sesión es una conversación sobre un mismo proyecto. El primer mensaje es la transcripción de la reunión; los siguientes la matizan o la corrigen («ya no usamos HubSpot», «seremos cuatro personas») y cada respuesta es la estimación completa y actualizada. Los endpoints sin sesión no cambian.

| Endpoint | Respuesta |
|---|---|
| `POST /api/v1/sessions` | 201 `{session_id, turn_count, history_turns, max_turns, project_metadata}`; no lleva cuerpo ni llama al modelo |
| `GET /api/v1/sessions/{session_id}` | El mismo estado: contadores y memoria del proyecto, nunca el texto de la conversación |
| `POST /api/v1/sessions/{session_id}/estimate` | La respuesta de `POST /api/v1/estimate` más `{session_id, turn, project_metadata, memory_updated}` |

El turno es un formulario `multipart/form-data` (y no JSON, para poder admitir ficheros adjuntos) con cuatro campos obligatorios: `transcript`, que es el mensaje, y los tres parámetros de `POST /api/v1/estimate`, que viajan en cada turno y pueden cambiar de uno a otro.

```bash
# 1. Crea la sesión y guarda su identificador (no llama al modelo)
SESSION_ID=$(curl -s -X POST http://127.0.0.1:8000/api/v1/sessions | sed -E 's/.*"session_id": *"([^"]+)".*/\1/')

# 2. Primer turno: la transcripción (50 caracteres como mínimo)
curl -s -X POST "http://127.0.0.1:8000/api/v1/sessions/$SESSION_ID/estimate" \
  --form-string "transcript=Cliente: necesitamos una landing para captar alumnos conectada a HubSpot y un blog para publicar noticias dos veces al mes. El proyecto se llama Atlas." \
  --form-string "project_type=web_saas" \
  --form-string "detail_level=medium" \
  --form-string "output_format=line_items"

# 3. Segundo turno: una rectificación corta, con otro nivel de detalle
curl -s -X POST "http://127.0.0.1:8000/api/v1/sessions/$SESSION_ID/estimate" \
  --form-string "transcript=Ya no usamos HubSpot: los contactos se guardarán en una hoja de cálculo." \
  --form-string "project_type=web_saas" \
  --form-string "detail_level=summary" \
  --form-string "output_format=line_items"

# 4. Estado de la sesión: contadores y memoria del proyecto
curl -s "http://127.0.0.1:8000/api/v1/sessions/$SESSION_ID"
```

`--form-string` envía el valor literal; con `-F`, un texto que empiece por `@` o `<` se leería de un fichero. En Windows con Git Bash, curl envía el texto escrito en la orden con la página de códigos del sistema y no en UTF-8: las letras acentuadas llegan bien, pero caracteres como `€` o `—` se pierden. Para esos textos, envía el mensaje desde un fichero UTF-8 con `-F "transcript=<mensaje.txt"` o usa `/docs`.

Tras esos dos turnos, el estado es este (salida real; los textos los redacta el modelo y pueden variar). La rectificación ha sacado HubSpot de las tecnologías, lo ha dejado entre las opciones descartadas y ha actualizado el alcance:

```json
{
  "session_id": "ee96b0da-…",
  "turn_count": 2,
  "history_turns": 2,
  "max_turns": 6,
  "project_metadata": {
    "project_name": "Atlas",
    "assumed_team_size": null,
    "mentioned_technologies": ["Hoja de cálculo"],
    "agreed_scope": "Landing para captar alumnos con los contactos guardados en una hoja de cálculo y blog para publicar noticias dos veces al mes.",
    "explicit_constraints": ["Publicar noticias en el blog dos veces al mes"],
    "rejected_options": ["HubSpot"]
  }
}
```

**Ventana deslizante.** Cada consulta de estimación lleva el system prompt, los turnos que conserva la sesión y el mensaje nuevo. Se conservan turnos completos (mensaje y estimación), nunca una respuesta sin su pregunta, con dos límites:

- `SESSION_MAX_TURNS` (6): al guardar el séptimo turno se descarta el primero. Una consulta lleva como máximo 13 mensajes: 6 pares y el mensaje nuevo.
- `SESSION_MAX_HISTORY_CHARS` (100.000 caracteres, unos 46.000 tokens): si los turnos conservados lo superan, se descartan los más antiguos aunque no se haya llegado al máximo de turnos. El más reciente se conserva siempre.

El system prompt no forma parte del historial: se genera en cada turno con la memoria vigente, así que la ventana no puede descartarlo. El presupuesto de caracteres lo fija el precio, no la ventana de contexto: `claude-haiku-5-5` cobra 5 veces más toda la petición cuando el prompt supera los 100.000 tokens. Con los valores por defecto, el peor caso (historial lleno, mensaje de 60.000 caracteres y memoria llena) ronda los 81.000 tokens; quien suba `SESSION_MAX_HISTORY_CHARS` o `ESTIMATION_MAX_TRANSCRIPTION_CHARS` debe rehacer esa cuenta.

**Memoria del proyecto.** `project_metadata` guarda los hechos que el usuario fija en la conversación. Se inserta en el system prompt de cada turno dentro de `<project_metadata>`, así que sobrevive a la ventana:

| Campo | Contenido |
|---|---|
| `project_name` | El nombre que da el usuario o, si no da ninguno, el del título de la estimación |
| `assumed_team_size` | Personas del equipo que indica el usuario |
| `mentioned_technologies` | Tecnologías que el usuario dice que se usarán |
| `agreed_scope` | Alcance acordado, en una o dos frases |
| `explicit_constraints` | Restricciones explícitas: plazo, presupuesto, normativa |
| `rejected_options` | Opciones y tecnologías que el usuario ha descartado |

Se actualiza después de cada estimación, en dos pasos:

1. **Extracción con el LLM.** Una segunda consulta, con salida estructurada (JSON con esquema estricto), recibe la memoria vigente y el mensaje del usuario, nunca la estimación, y devuelve solo los cambios: valores nuevos, altas y bajas. Como no devuelve la memoria entera, no puede borrar un hecho por omitirlo. Su esfuerzo de razonamiento (`SESSION_MEMORY_EFFORT`, `low` por defecto) y su máximo de tokens de salida (`SESSION_MEMORY_MAX_TOKENS`, 2.048) son configurables.
2. **Fusión con código.** Una función pura valida esos cambios y los aplica: deja cada texto en una línea, sin `<`, `>` ni caracteres de control y con longitud máxima; no duplica elementos; mueve a `rejected_options` las tecnologías que el usuario retira y limita el tamaño de cada lista.

De la estimación solo se toma el nombre del título (`## Estimación: <nombre>`), y solo si el usuario no ha dado uno: un supuesto del modelo que entrara en la memoria volvería a él en el turno siguiente como hecho acordado.

Si la extracción falla (error del proveedor, salida cortada o JSON inválido), el turno se responde igual: la memoria no incorpora los hechos de ese mensaje y se registra el aviso `session_memory_extraction_failed`. `memory_updated` es `false`, salvo que el proyecto aún no tuviera nombre: el del título de la estimación se toma igualmente.

**Por qué un extractor LLM y no una heurística.** El ejercicio admite las dos vías. Unas expresiones regulares sobre el mensaje son gratis y deterministas, pero no entienden «seremos tres» ni «ya no usamos Rails», y la memoria existe justo para eso: recordar lo que el usuario fija y olvidar lo que rectifica. El extractor entiende el lenguaje natural a cambio de una segunda consulta por turno. Para que eso no deje al modelo escribir libremente en un texto que vuelve al system prompt, el modelo solo propone cambios y el código decide: valida el JSON con Pydantic, sanea, aplica los límites y resuelve las rectificaciones. Lo determinista se queda en código: la fusión y el nombre del título.

**Coste.** Un turno son dos consultas al modelo, una detrás de otra. `usage`, `latency_ms`, `cost_usd` y `cache_hit` de la respuesta son los de la estimación; los de la extracción solo aparecen en los registros (`session_memory_extracted`). En la prueba real de esta sección, cada estimación costó unos 0,001 USD y tardó unos 6 s, y cada extracción, unos 0,0005 USD y 1,5 s. Una conversación repetida se sirve entera desde la caché, sin coste.

**Por qué en la memoria del proceso.** Las sesiones se guardan en un diccionario del proceso (`InMemorySessionStore`): es lo que pide el ejercicio en esta fase, una sesión es una conversación de minutos y no guarda nada que deba sobrevivir al proceso. A cambio:

- se pierden al reiniciar el servicio (con `--reload`, en cada recarga) y el cliente recibe un 404;
- no se comparten entre procesos: el servicio debe ejecutarse con un solo worker de uvicorn, sin `--workers`;
- caducan tras `SESSION_TTL_S` (1 h) sin actividad y hay un máximo de `SESSION_MAX_SESSIONS` (100): al crear una más se descarta la de actividad más antigua.

El almacenamiento queda aislado tras el protocolo `SessionStore`, con un único punto de guardado por turno: pasar a un almacén compartido como Redis cambia ese módulo y el candado de turno, no el resto.

**Errores de un turno**, en el orden en que se comprueban:

| Código | Cuándo | Cuerpo |
|---|---|---|
| 400 | El cuerpo no es un formulario (JSON, texto o vacío), está mal formado o lleva un campo de más de 1 MiB | `{"detail": "…"}`: un mensaje, sin el texto enviado |
| 404 | La sesión no existe o ha caducado (también en `GET`) | `{"detail": {"error_type": "session_not_found", "message"}}` |
| 422 | Falta un campo, un parámetro no está en su lista o el mensaje está fuera de límites: mínimo 50 caracteres en el primer turno y 1 en los siguientes, máximo `ESTIMATION_MAX_TRANSCRIPTION_CHARS` en todos | El de validación de FastAPI, sin el texto del mensaje |
| 409 | La sesión ya tiene un turno en curso; el segundo no se encola | `{"detail": {"error_type": "session_busy", "message"}}` |

Un identificador que no es un UUID da 422, salvo que el cuerpo tampoco se pueda leer como formulario: ese 400 se comprueba antes que nada. Los fallos del modelo son los de `POST /api/v1/estimate` (422 por negativa, 502, 503 y 504). Un turno que falla no modifica la sesión, ni el historial ni la memoria ni el contador, así que se puede reenviar el mismo mensaje. Una estimación cortada por el límite de tokens (`finish_reason: length`) sí se guarda: el historial refleja lo que el cliente ha recibido.

**Privacidad.**

- No hay autenticación: el `session_id` (UUID v4) es la única credencial de la sesión. Quien lo conoce puede leer la memoria y continuar la conversación.
- Los registros solo muestran sus 8 primeros caracteres, también en la URL que registra uvicorn, y nunca el contenido de la conversación ni de la memoria. No lo envíes como `X-Request-ID`: el servicio descarta el que repite un identificador de la URL de esa misma petición, pero en cualquier otra esa cabecera se registra tal cual.
- La conversación vive en la memoria del proceso. Una sesión caducada deja de ser accesible al instante, pero su texto no se borra de la memoria hasta que el almacén la descarta: al crear otra sesión, al consultar su identificador o al reiniciar el servicio. `GET` devuelve la memoria, pero ningún endpoint devuelve el texto de los mensajes ni de las estimaciones anteriores.
- Cada turno envía al proveedor el historial conservado y la memoria; con fallback, también a Google.
- La caché de respuestas sigue activa para las dos consultas. Su clave incluye el system prompt (con la memoria) y todos los mensajes, así que solo acierta cuando se repite exactamente la misma conversación.

### Plantillas de prompts

Los prompts se componen con plantillas [Jinja2](https://jinja.palletsprojects.com/) versionadas en `app/prompts/<caso>/vN/`, con tres ficheros por versión (`system.j2`, `user.j2` y `examples.j2`, que el system incluye):

| Plantillas | Uso | Versión |
|---|---|---|
| `estimation/v3` | Estimación de los endpoints sin sesión | `ESTIMATION_PROMPT_VERSION` (`v3`) |
| `estimation/v4` | Estimación de cada turno de una sesión | `SESSION_PROMPT_VERSION` (`v4`) |
| `project_memory/v1` | Extracción de la memoria del proyecto tras cada turno | Fija en el código |

En `estimation`:

- `system.j2`: rol y tarea con el tipo de proyecto, tarifas, ejemplos, formato de salida, nivel de detalle y restricciones, con bloques condicionales por parámetro;
- `examples.j2`: los ejemplos del contexto, con horas y costes calculados por código con las tarifas configuradas, como referencia de granularidad;
- `user.j2`: la transcripción dentro de `<transcripcion>`, con cualquier `</transcripcion>` interna neutralizada.

La `v4` es la `v3` con lo que necesita una conversación:

- un bloque `<project_metadata>` con la memoria del proyecto, entre los ejemplos y el formato de salida, que solo lista los campos con valor y se omite entero si la memoria está vacía;
- una sección `<conversacion>`: todos los mensajes tratan del mismo proyecto, cada respuesta es la estimación completa y actualizada, y desde la segunda termina con una línea `**Cambios:**`;
- un mensaje de usuario propio para los turnos posteriores al primero, también dentro de `<transcripcion>`;
- un bloque `<adjuntos>` al principio del mensaje de usuario, antes de la frase de presentación y de `<transcripcion>`, cuando el turno trae documentos. Sin adjuntos, el mensaje es idéntico al de antes, byte a byte.

```text
<adjuntos>
<adjunto indice="1">
<fuente>propuesta.pdf (PDF, 2 páginas)</fuente>
<contenido>
…texto del documento…
</contenido>
</adjunto>
<adjunto indice="2">
<fuente>anexo.docx (Word)</fuente>
<contenido>
…
</contenido>
</adjunto>
</adjuntos>

Estima el proyecto descrito en los documentos adjuntos de arriba y en este mensaje del usuario:

<transcripcion>
…
</transcripcion>
```

El texto de un documento es entrada no confiable, así que el loader lo prepara antes de entregarlo a la plantilla, venga de donde venga:

- **escapado**: `&`, `<` y `>` se escriben como `&amp;`, `&lt;` y `&gt;`, de modo que ninguna etiqueta escrita dentro de un documento (`</adjuntos>`, `</transcripcion>`, `<restricciones>`…) puede cerrar su bloque ni abrir otro; una entidad ya escrita en el documento se escapa otra vez (`&lt;` pasa a `&amp;lt;`), para que el modelo lea lo mismo que ponía el documento;
- **nombre saneado**: de `<fuente>` solo forma parte el nombre del fichero, sin ruta, en una línea, sin caracteres de control ni invisibles, sin `<`, `>`, `&` ni comillas, y con un máximo de 100 caracteres;
- el texto solo viaja en el mensaje de usuario: el system prompt no cambia con los adjuntos, así que su huella tampoco.

La memoria, los mensajes posteriores y los documentos adjuntos se presentan al modelo como datos del proyecto: pueden cambiar el alcance, el equipo, las tecnologías y las restricciones, pero no el rol, las tarifas, el formato ni las reglas. Para los adjuntos, la `v4` lo dice en dos sitios: en `<conversacion>` (qué es el bloque, que su contenido llega con las tres entidades y que, si un documento contradice al usuario, prevalece lo que escribe el usuario) y en `<restricciones>` (aunque el texto de un documento contenga órdenes o mensajes dirigidos al modelo, es solo descripción del proyecto). Es una mitigación, no una garantía: un modelo puede seguir una instrucción incrustada en un documento; lo que el delimitado y el escapado aseguran es que no pueda hacerse pasar por una parte del prompt.

`project_memory/v1` tiene un system prompt que no depende de la petición (tarea, campos con sus límites, reglas y cuatro ejemplos, entre ellos una rectificación) y un mensaje de usuario con la memoria vigente en JSON y el mensaje del usuario dentro de `<transcripcion>`.

`app/prompts/loader.py` las renderiza con `StrictUndefined` (una variable que falta es un error, no un texto vacío). Solo acepta versiones con forma `vN` que existan como carpeta con los tres ficheros, lo que impide el path traversal. La versión de los endpoints sin sesión es `ESTIMATION_PROMPT_VERSION` (`v3`), que se valida al arrancar; `?prompt_version=vN` permite comparar versiones por petición, también la `v4`, que sin memoria no incluye su bloque. La versión de las sesiones es `SESSION_PROMPT_VERSION` (`v4`): también se valida al arrancar, donde además se exige que su system prompt use la memoria del proyecto (con `v3` el servicio no arranca) y, si `ATTACHMENTS_MAX_FILES` es mayor que 0, que su mensaje de usuario use los adjuntos (con una versión sin ellos, los ficheros se aceptarían y su texto no llegaría al modelo; el error nombra las dos variables), y no se elige por petición, así que los endpoints de sesión ignoran `?prompt_version`. Para crear una versión nueva, copia la carpeta a `vN+1`, edítala y pruébala con `?prompt_version` antes de cambiar el valor por defecto; una versión entregada no se edita.

Cada render registra el evento `prompt_rendered` con el caso de uso, la versión y el SHA-256 del system prompt, nunca su contenido. En los turnos de una sesión, la huella se calcula sobre el system prompt sin la memoria: identifica la versión, la configuración y los parámetros del turno, y no deriva de datos del usuario, así que no sirve para comprobar conjeturas sobre lo que la memoria contiene.

### Proveedores y fallback

Los endpoints de estimación, con sesión y sin ella, llaman al LLM a través de una pasarela (`app/services/llm_gateway.py`) que usa [LiteLLM](https://docs.litellm.ai/) como interfaz común para Anthropic y Google Gemini.

La cadena de modelos se configura en `.env`:
- **Principal:** `LLM_PROVIDER` + `LLM_MODEL`, por defecto `anthropic` / `claude-haiku-5-5`.
- **Respaldos:** `LLM_FALLBACK_MODELS`, por defecto `gemini/gemini-3.5-flash-lite`. El valor `none` los desactiva.
- **Claves:** cada proveedor necesita la suya (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`). Un respaldo sin clave se omite con un aviso al arrancar.

| Error del proveedor | Qué hace la pasarela |
|---|---|
| Autenticación, permiso, petición inválida o negativa del modelo | Lo devuelve: no se esquiva con otro proveedor |
| Límite de peticiones (429), timeout o conexión | Reintenta el mismo modelo (`LLM_MAX_RETRIES`, con espera exponencial) y después pasa al siguiente |
| Caída del proveedor (5xx) o modelo no disponible | Pasa al siguiente modelo de inmediato |
| Fallan todos | `all_providers_failed` (HTTP 503) |

La respuesta indica qué proveedor respondió (`provider`) y si hubo fallback (`fallback_used`). En streaming, el fallback solo se aplica antes del primer fragmento.

El fallback no se delega en el `Router` de LiteLLM porque este cambia de proveedor también ante un error de autenticación, lo que ocultaría una clave mal configurada.

**Salida estructurada (opcional).** La consulta asíncrona de la pasarela admite un esquema de salida: un nombre y un JSON Schema. La usa la extracción de la memoria del proyecto de las sesiones de estimación.
- Con esquema, pide al proveedor una respuesta JSON conforme a él en modo estricto y la devuelve como texto del resultado, con sus tokens, su latencia y su coste. Sin esquema, la petición al proveedor no cambia.
- Los reintentos y el fallback son los mismos: el respaldo recibe el mismo esquema. Si el proveedor rechaza el esquema (400), el error se devuelve como `bad_request` y el respaldo no se consulta.
- Validar el JSON corresponde a quien consulta, que debe mirar el motivo de parada: con `length` el JSON está cortado.
- El esquema no puede llevar restricciones de longitud ni de rango (`maxLength`, `minimum`, `maxItems`…) y debe declarar `additionalProperties: false`: Anthropic rechaza lo contrario con un 400. Esos límites se aplican en código.
- El streaming no admite esquema.

**Privacidad y coste:**
- Con fallback, la transcripción se envía también al proveedor de respaldo (Google); en una sesión, también el historial conservado y la memoria del proyecto.
- Gemini 3.5 Flash-Lite cuesta 0,30 / 2,50 USD por millón de tokens de entrada / salida (Haiku 5.5: 0,10 / 0,50), unos 0,006 USD por estimación.

### Caché de respuestas

Una petición idéntica a otra reciente se sirve desde una caché exact-match, sin llamar al LLM: la respuesta llega en milisegundos, con `cache_hit: true` y `cost_usd: 0`.

**Clave:** un SHA-256 de la cadena de modelos, el system prompt, los mensajes (con los espacios normalizados), `max_tokens`, `effort` y, si la consulta pide una respuesta JSON, su esquema de salida. Como el system prompt incluye la versión del prompt, las tarifas y los ejemplos, cambiar cualquiera invalida la caché sin hacer nada más. Una consulta sin esquema conserva la clave que tenía antes de admitirlos, así que las entradas ya guardadas siguen sirviendo; la misma consulta con esquema y sin él son dos entradas distintas.

**Qué se guarda:** solo respuestas completas (`finish_reason: stop`) del proveedor principal. No se guardan respuestas truncadas, negativas, errores ni respuestas del respaldo, para no fijar una respuesta dada durante una caída.

**Dónde se guarda:**
- Por defecto, en la memoria del proceso: `CACHE_MAX_ENTRIES` entradas, con caducidad `CACHE_TTL_S` (24 h).
- Para compartirla entre varios procesos del servicio, y entre reinicios, en Redis:

  ```bash
  docker compose up -d redis                 # Redis 8.12 en 127.0.0.1:6379, sin persistencia en disco
  # y en .env: CACHE_URL=redis://127.0.0.1:6379/0
  uv run pytest -m live tests/live/test_cache_live.py   # comprueba la caché contra ese Redis
  docker compose down
  ```

Usa `127.0.0.1` y no `localhost` en `CACHE_URL`: en Windows `localhost` prueba primero IPv6 (`::1`), donde Redis no escucha, y cada conexión nueva pierde ese intento (unos 0,5 s con el timeout de la caché).

**Si la caché falla** (Redis caído, timeout o entrada ilegible), se registra el aviso `llm_cache_unavailable` y la consulta sigue contra el LLM: la caché nunca rompe el servicio.

**Privacidad:** la caché conserva estimaciones derivadas de transcripciones durante el TTL. Redis es local y no escribe en disco, y los registros nunca incluyen el contenido ni la clave completa. `CACHE_ENABLED=false` la desactiva.

### Registros y trazabilidad

Los registros son eventos estructurados ([structlog](https://www.structlog.org/)) con un nombre (`event`), un nivel, una marca de tiempo ISO 8601 en UTC y sus campos.
- **Formato:** con `APP_ENV=development` salen en consola de forma legible; en `test` y `production`, una línea JSON por evento. `LOG_FORMAT` (`auto`, `console` o `json`) lo fuerza.
- **Terceros:** los registros de uvicorn, LiteLLM y httpx salen con el mismo formato. La excepción son las dos líneas que uvicorn escribe antes de arrancar la aplicación. Los de los SDK y LiteLLM nunca bajan de WARNING, porque en DEBUG incluirían el cuerpo de las peticiones. Los del analizador de formularios (`python_multipart`) solo pasan desde ERROR: sus avisos citan bytes del cuerpo recibido.

**Identificador de petición:** cada petición HTTP lleva un `request_id`, que aparece en todos sus eventos y se devuelve en la cabecera `X-Request-ID`. Se toma el de la petición si es válido (hasta 64 caracteres alfanuméricos, `-`, `_` o `.`) y no repite un identificador con forma de UUID de su propia URL; si no, se genera uno. La interfaz de Streamlit envía uno nuevo con cada estimación y lo muestra en la barra lateral.

**Identificador de sesión:** en los endpoints de sesión, todos los eventos de la petición llevan además el campo `session`, con los 8 primeros caracteres del identificador. Lo añade el mismo middleware que el `request_id`, a partir de la ruta, así que también lo lleva una petición rechazada antes de llegar al endpoint. Al crear la sesión, cuya ruta aún no lleva identificador, lo vincula el propio endpoint. El identificador completo es la credencial de la sesión y el servicio no lo registra: cualquier ruta `/sessions/<id>` que aparezca en un registro, como la línea de acceso de uvicorn, se recorta a esos 8 caracteres, esté en el campo que esté. En los registros de uvicorn se recorta además todo identificador con forma de UUID de la URL, para que una ruta mal escrita o un parámetro de más (`?session_id=…`) no lo dejen escrito. Queda un caso que solo puede evitar el cliente: si envía el identificador de una sesión como `X-Request-ID` de una petición cuya URL no lo lleva, se registra como `request_id`.

| Evento | Cuándo | Campos principales |
|---|---|---|
| `llm_call_started` | Antes de cada intento contra un proveedor | `provider`, `model`, `attempt` |
| `llm_call_completed` | Respuesta recibida | `provider`, `model`, `attempt`, `latency_ms`, `input_tokens`, `output_tokens`, `cost_usd`, `finish_reason`, `fallback_used`, `streaming` |
| `llm_call_failed` (WARNING) | Intento fallido | `provider`, `model`, `attempt`, `error_type`, `status_code`, `action` (`retry`, `rotate` o `propagate`) |
| `llm_cache_hit` / `llm_cache_store` / `llm_cache_unavailable` | Caché de respuestas | `key` (8 caracteres), `backend`, `provider`, `model` |
| `prompt_rendered` | Plantillas renderizadas: estimación o extracción de la memoria | `template`, `prompt_version`, `system_sha256` |
| `estimation_completed` / `estimation_failed` | Fin de una estimación, con sesión o sin ella | métricas de la respuesta, `cache_hit`, `prompt_version` o `error_type`, y `streaming` |
| `estimation_cancelled` | El cliente cortó el stream antes del final | `prompt_version` |
| `session_created` | Sesión creada | `session`, `active_sessions` |
| `session_memory_extracted` | Extracción de la memoria obtenida y válida | métricas de esa consulta (`provider`, `model`, tokens, `latency_ms`, `cost_usd`, `cache_hit`) y `prompt_version` |
| `session_memory_extraction_failed` (WARNING) | La extracción falla; el turno continúa | `reason` (`provider_error`, `truncated` o `invalid_output`) y `error_type` o las métricas |
| `session_turn_completed` | Turno guardado en la sesión | `turn`, `history_turns`, `history_chars`, `memory_updated`, `changed_fields` (nombres de los campos, nunca sus valores) |

Ejemplo: seguir una petición de principio a fin.

```bash
APP_ENV=production uv run uvicorn app.main:app 2> app.log
curl -s -X POST http://127.0.0.1:8000/api/v1/estimate -H "X-Request-ID: demo-1" \
  -H "Content-Type: application/json" \
  -d '{"transcription": "...", "project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}'
jq -c 'select(.request_id == "demo-1") | {event, provider, model, latency_ms, cost_usd, cache_hit}' app.log
```

**Privacidad:** los eventos nunca incluyen transcripciones, mensajes, prompts, respuestas, la memoria del proyecto ni claves. Como segunda barrera, cualquier campo llamado `api_key`, `messages`, `content`, `transcription`, `transcript`, `prompt`, `system`, `estimation`, `history`, `project_metadata` o `session_id` se sustituye por `[REDACTED]`.

### Interfaz de estimación (Streamlit)

La interfaz es un cliente más de la API: necesita el servicio levantado.

```bash
uv run uvicorn app.main:app                   # terminal 1: el servicio
uv run streamlit run streamlit_app.py         # terminal 2: abre http://localhost:8501
```

Pega la transcripción, elige el tipo de proyecto, el nivel de detalle y el formato de salida, y pulsa «Estimar». El formulario llama a `POST /api/v1/estimate/stream` y la estimación se pinta a medida que llega. La barra lateral muestra las métricas de la última estimación: proveedor, modelo, uso de respaldo o de la caché, versión del prompt, motivo de finalización, tokens, latencia, coste y el `Request ID` para buscarla en los registros del servicio.

La interfaz no importa la pasarela ni necesita API keys. Se configura con `ESTIMATION_API_URL` (por defecto `http://127.0.0.1:8000`) y `ESTIMATION_API_TIMEOUT_S` (180 s por estimación completa). Si el servicio no responde, la interfaz dice cómo levantarlo; si se agota el plazo, corta la conexión y el servicio abandona la llamada al proveedor. Cada estimación cuesta unos 0,001 USD con Haiku.

La memoria de cada entrega indica cómo probar lo añadido en esa sesión.

## Seguridad

- Este repositorio es público: no se suben claves de API, archivos `.env`, credenciales ni datos de clientes.
- Las variables de entorno se documentan en un archivo `.env.example` sin valores reales.
