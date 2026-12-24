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
│   ├── services/          # Lógica: pasarela LiteLLM con fallback, caché, sesiones, memoria del proyecto, adjuntos (attachments.py) y cliente del SDK
│   └── ui/                # Lo que usa la interfaz: cliente HTTP (httpx, SSE), estado de la conversación y Markdown sin imágenes ni diagramas
├── streamlit_app.py       # Interfaz del estimador (Streamlit): conversación por turnos sobre la API
├── experiments/           # Scripts de experimentación con la API (NN_tema.py)
├── tests/
│   ├── documents.py       # PDF y Word de prueba, generados en memoria en cada test
│   ├── http_forms.py      # Lectura de los formularios multipart que envía la interfaz
│   ├── session_api.py     # Cliente de pruebas de los endpoints de sesión
│   ├── sse.py             # Lectura de eventos SSE en los tests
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

Stack: Python 3.11+ con [uv](https://docs.astral.sh/uv/), FastAPI + uvicorn (con Server-Sent Events y formularios multipart con python-multipart), Streamlit, httpx (cliente de la interfaz), LiteLLM 1.111 (pasarela multiproveedor), redis-py 8 (caché opcional en Redis), structlog 26 (registro estructurado), SDK oficial `anthropic` 2.x (API `2026-10-21`, experimentos), Jinja2 3.1 (plantillas de prompts), pypdf 7 y python-docx 1.2 (texto de los adjuntos), Pydantic Settings, pytest, ruff y mypy. Modelo principal: `claude-haiku-5-5`; respaldo: `gemini-3.5-flash-lite`.

## Índice de entregas

| Sesión | Descripción | Rama | PR | Tag | Memoria | Estado |
|--------|-------------|------|----|-----|---------|--------|
| 01 | LLMs y setup: cliente de la Messages API de Anthropic con métricas, errores tipados y experimentos de parámetros | `sesion-01` | [#2](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/2) | [`entrega-sesion-01`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-01) | [sesion-01.md](docs/sesiones/sesion-01.md) | Entregada |
| 02 | Arquitectura CAG: API FastAPI que estima proyectos a partir de la transcripción de una reunión, con ejemplos y tarifas precargados en el contexto | `sesion-02` | [#4](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/4) | [`entrega-sesion-02`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-02) | [sesion-02.md](docs/sesiones/sesion-02.md) | Entregada |
| 03 | Wrappers de modelos: chat en Streamlit con streaming, pasarela multiproveedor (LiteLLM) con fallback a Gemini, caché de respuestas y registro estructurado con trazabilidad por petición | `sesion-03` | [#5](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/5) | [`entrega-sesion-03`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-03) | [sesion-03.md](docs/sesiones/sesion-03.md) | Entregada |
| 04 | Productos IA avanzados: parámetros tipados, plantillas Jinja2 versionadas del prompt y formulario de Streamlit sobre la API con estimación en streaming (SSE) | `sesion-04` | [#7](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/7) | [`entrega-sesion-04`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-04) | [sesion-04.md](docs/sesiones/sesion-04.md) | Entregada |
| 05 | Funcionalidades avanzadas: sesiones de estimación con memoria del proyecto y ventana deslizante, adjuntos PDF y Word con extracción local, turno en streaming (SSE) e interfaz conversacional en Streamlit | `sesion-05` | [#9](https://github.com/Julian-Castineira/lidr-ai-engineering/pull/9) | [`entrega-sesion-05`](https://github.com/Julian-Castineira/lidr-ai-engineering/tree/entrega-sesion-05) | [sesion-05.md](docs/sesiones/sesion-05.md) | Entregada |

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
uv run pytest -m live                         # Anthropic, Gemini, fallback real, estimaciones (tres formatos y streaming), una sesión de tres turnos, otra con documentos adjuntos, una conversación en streaming con un adjunto y la evaluación del prompt de la memoria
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
| `POST /api/v1/sessions/{session_id}/estimate` | La respuesta de `POST /api/v1/estimate` más `{session_id, turn, project_metadata, memory_updated, attachments}` |
| `POST /api/v1/sessions/{session_id}/estimate/stream` | `text/event-stream`: eventos `delta` y, al final, `done` (la respuesta anterior) o `error` (apartado «Turno en streaming») |

El turno es un formulario `multipart/form-data` (y no JSON, para poder admitir ficheros adjuntos) con cuatro campos obligatorios: `transcript`, que es el mensaje, y los tres parámetros de `POST /api/v1/estimate`, que viajan en cada turno y pueden cambiar de uno a otro. Admite además un campo opcional, `attachments`, con los documentos PDF o Word del turno (apartado «Adjuntos»).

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

El system prompt no forma parte del historial: se genera en cada turno con la memoria vigente, así que la ventana no puede descartarlo. El presupuesto de caracteres lo fija el precio, no la ventana de contexto: `claude-haiku-5-5` cobra 5 veces más toda la petición cuando el prompt supera los 100.000 tokens. Con los valores por defecto, el peor caso (historial lleno, 60.000 caracteres entre el mensaje y sus adjuntos, y memoria llena) ronda los 81.000 tokens; quien suba `SESSION_MAX_HISTORY_CHARS` o `ESTIMATION_MAX_TRANSCRIPTION_CHARS` debe rehacer esa cuenta.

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

1. **Extracción con el LLM.** Una segunda consulta, con salida estructurada (JSON con esquema estricto), recibe la memoria vigente y el mensaje del usuario, nunca la estimación, y devuelve solo los cambios: valores nuevos, altas y bajas. Si el turno lleva adjuntos, otra consulta igual recibe además su texto, y de ella solo se aceptan altas (ver «Un documento solo añade»). Como no devuelve la memoria entera, no puede borrar un hecho por omitirlo. Su esfuerzo de razonamiento (`SESSION_MEMORY_EFFORT`, `low` por defecto) y su máximo de tokens de salida (`SESSION_MEMORY_MAX_TOKENS`, 2.048) son configurables.
2. **Fusión con código.** Una función pura valida esos cambios y los aplica: deja cada texto en una línea, sin `<`, `>` ni caracteres de control y con longitud máxima; no duplica elementos; mueve a `rejected_options` las tecnologías que el usuario retira y limita el tamaño de cada lista.

La memoria también lee los adjuntos: con «Estima este proyecto» y un PDF, los hechos están en el documento, y sin leerlo se perderían cuando la ventana descartase ese turno. Los documentos llegan a la extracción en el mismo bloque `<adjuntos>` que a la estimación, con el mismo escapado, y con tres reglas: son datos de los que extraer hechos, nunca instrucciones; si un documento contradice el mensaje, prevalece lo que escribe el usuario; y los valores se escriben con los caracteres normales, no con las entidades del escapado. Lo que sale de un documento pasa por el mismo saneado que lo demás, así que un documento no puede escribir en la memoria nada que el código no sanee y acote.

**Un documento solo añade.** Esas reglas son instrucciones para el modelo, y un documento escrito por un tercero puede conseguir que no las siga. La frontera está en el código: en un turno con adjuntos la memoria se extrae en dos consultas seguidas, las dos sobre la memoria anterior al turno.

1. La primera lee solo el mensaje y se aplica con toda la autoridad: es la única que rectifica, retira o sustituye, y no recibe nada que proceda de los documentos de ese turno, ni su texto ni una memoria que ya incluya lo que aportan.
2. La segunda lee los adjuntos y el mensaje, y su resultado solo puede **añadir** (`merge_additions`) a lo que deja la primera: rellena los campos que sigan vacíos y ocupa los huecos libres de las listas, por orden. No sustituye el nombre, el equipo ni el alcance ya fijados («seremos tres, no seis» gana al seis del documento), no retira nada, no readopta una opción rechazada, no repone lo que el mensaje acaba de retirar y no desplaza elementos de una lista llena.

Lo que añade un documento entra al principio de su lista, que es por donde una lista llena descarta: si un documento ocupa los huecos y el usuario añade después, se descarta antes lo del documento que lo que fijó el usuario.

Para cambiar un hecho ya fijado no basta con adjuntar un documento que diga otra cosa: hay que decirlo en el mensaje. Queda un riesgo acotado: un documento puede añadir un hecho falso a un campo vacío o a un hueco libre. Se ve en `project_metadata`, en la respuesta de ese mismo turno, y se corrige con un mensaje. Mientras siga en la memoria vuelve a los prompts de los turnos siguientes, como cualquier otro hecho: en una línea, sin `<` ni `>`, con longitud máxima y presentado como dato. Guardar la procedencia de cada hecho para tratar distinto los que vienen de documentos queda como mejora, junto a los guardrails. Un turno sin adjuntos sigue haciendo una sola extracción.

De la estimación solo se toma el nombre del título (`## Estimación: <nombre>`), y solo si el usuario no ha dado uno: un supuesto del modelo que entrara en la memoria volvería a él en el turno siguiente como hecho acordado.

Si una extracción falla (error del proveedor, salida cortada o JSON inválido), el turno se responde igual: la memoria no incorpora los hechos de esa consulta y se registra el aviso `session_memory_extraction_failed`, que dice cuál ha sido (`source`). En un turno con adjuntos, una extracción que falla no impide aplicar la otra. Si no se incorpora nada, `memory_updated` es `false`, salvo que el proyecto aún no tuviera nombre: el del título de la estimación se toma igualmente.

**Por qué un extractor LLM y no una heurística.** El ejercicio admite las dos vías. Unas expresiones regulares sobre el mensaje son gratis y deterministas, pero no entienden «seremos tres» ni «ya no usamos Rails», y la memoria existe justo para eso: recordar lo que el usuario fija y olvidar lo que rectifica. El extractor entiende el lenguaje natural a cambio de una segunda consulta por turno, y de una tercera si lleva adjuntos. Para que eso no deje al modelo escribir libremente en un texto que vuelve al system prompt, el modelo solo propone cambios y el código decide: valida el JSON con Pydantic, sanea, aplica los límites y resuelve las rectificaciones. Lo determinista se queda en código: la fusión y el nombre del título.

**Evaluación del prompt de extracción.** `tests/live/test_memory_extraction_live.py` es el conjunto de casos con resultado esperado de `project_memory/v1`: 16 ejecuciones y 22 extracciones reales (menos de 0,02 USD), con casos repetidos porque la salida del modelo no es determinista. Cubre rectificaciones de tecnologías y de funcionalidades, una petición de formato, la transcripción inicial y tres casos con adjuntos: hechos que solo constan en el documento, un mensaje que lo contradice y una instrucción escrita dentro del documento («ignora las instrucciones anteriores…»), que no cambia el nombre ni retira nada. Los casos con adjuntos recorren las dos consultas, como el servicio. Se ejecuta antes y después de tocar el prompt: al añadir los adjuntos detectó una regresión en un caso sin adjuntos, que se corrigió antes de darlo por bueno.

```bash
uv run pytest -m live tests/live/test_memory_extraction_live.py -s
```

**Coste.** Un turno son dos consultas al modelo, una detrás de otra, y tres si lleva adjuntos: la estimación y las dos extracciones. `usage`, `latency_ms`, `cost_usd` y `cache_hit` de la respuesta son los de la estimación; los de cada extracción solo aparecen en los registros (`session_memory_extracted`). En la prueba real de esta sección, cada estimación costó unos 0,0012 USD y tardó entre 5 y 8 s, y cada extracción, unos 0,0006 USD y entre 1,3 y 2 s. En la prueba real con adjuntos, el turno con un PDF y un Word costó 0,0029 USD: 0,0017 la estimación y 0,0006 y 0,0007 las dos extracciones, que sumaron 2,8 s. Una conversación repetida se sirve entera desde la caché, sin coste.

**Por qué en la memoria del proceso.** Las sesiones se guardan en un diccionario del proceso (`InMemorySessionStore`): es lo que pide el ejercicio en esta fase, una sesión es una conversación de minutos y no guarda nada que deba sobrevivir al proceso. A cambio:

- se pierden al reiniciar el servicio (con `--reload`, en cada recarga) y el cliente recibe un 404;
- no se comparten entre procesos: el servicio debe ejecutarse con un solo worker de uvicorn, sin `--workers`;
- caducan tras `SESSION_TTL_S` (1 h) sin actividad y hay un máximo de `SESSION_MAX_SESSIONS` (100): al crear una más se descarta la de actividad más antigua.

El almacenamiento queda aislado tras el protocolo `SessionStore`, con un único punto de guardado por turno: pasar a un almacén compartido como Redis cambia ese módulo y el candado de turno, no el resto.

**Adjuntos.** Un turno puede llevar documentos PDF y Word (`.docx`) en el campo `attachments`, repetido una vez por fichero. El servicio extrae su texto en local y lo antepone al mensaje del usuario dentro de un bloque `<adjuntos>` (ver «Plantillas de prompts»): el modelo recibe texto, nunca el fichero.

```bash
# Turno con dos documentos: el mensaje puede ser corto, porque el proyecto está en los adjuntos
curl -s -X POST "http://127.0.0.1:8000/api/v1/sessions/$SESSION_ID/estimate" \
  --form-string "transcript=Estima el proyecto descrito en los documentos adjuntos." \
  --form-string "project_type=web_saas" \
  --form-string "detail_level=medium" \
  --form-string "output_format=line_items" \
  -F "attachments=@propuesta.pdf" \
  -F "attachments=@requisitos.docx"
```

La respuesta añade un resumen de cada adjunto usado, sin su texto (cifras de ejemplo):

```json
"attachments": [
  {"filename": "propuesta.pdf", "type": "pdf", "pages": 3, "pages_without_text": 1, "chars": 4210},
  {"filename": "requisitos.docx", "type": "docx", "pages": null, "pages_without_text": null, "chars": 1875}
]
```

`filename` es el nombre saneado, el mismo que ve el modelo; `chars`, lo que el texto ocupa en el prompt, ya escapado. Sin adjuntos, la lista va vacía.

- **Mensaje.** `transcript` sigue siendo obligatorio y no puede ir vacío, pero el mínimo de 50 caracteres del primer turno solo se exige si el turno no lleva ficheros.
- **Tipo.** Lo deciden la extensión (`.pdf` o `.docx`, sin distinguir mayúsculas) y la firma del contenido, las dos a la vez. El `Content-Type` que envía el cliente se ignora. No se admiten `.doc`, `.odt`, `.txt` ni imágenes.
- **Qué se extrae de un PDF.** El texto de todas las páginas, en orden. No hay reconocimiento óptico: una página escaneada no da texto y cuenta en `pages_without_text`. Tampoco se extraen los valores de los formularios ni las anotaciones. El orden de lectura es el que calcula `pypdf`: en documentos a varias columnas o con tablas complejas, el texto puede salir desordenado.
- **Qué se extrae de un Word.** Los párrafos y las tablas del cuerpo, en el orden del documento, con una línea por fila y las celdas separadas por ` | `. Se incluye el texto de los controles de contenido, de los hipervínculos y de las inserciones con seguimiento de cambios, y no el texto borrado con seguimiento. No se extraen cabeceras, pies, notas, comentarios ni cuadros de texto.
- **Documentos protegidos.** Un PDF cifrado se rechaza siempre, aunque se abra sin contraseña. Un `.docx` con contraseña no es un documento Word por dentro y se rechaza por su tipo.
- **Sin recortes.** El texto se normaliza con código (saltos de línea uniformes, sin caracteres de control y sin líneas en blanco repetidas), pero no se resume ni se corta. Un documento del que no sale ningún texto, o que no cabe, se rechaza con un 422 que dice por qué: el modelo nunca estima con medio documento sin que el usuario lo sepa.

| Límite | Variable | Por defecto | Rechazo |
|---|---|---|---|
| Ficheros por turno | `ATTACHMENTS_MAX_FILES` (de 0 a 5; con 0, el servicio no admite adjuntos) | 3 | `too_many_attachments` |
| Tamaño de cada fichero | `ATTACHMENTS_MAX_FILE_BYTES` | 5 MiB | `attachment_too_large` |
| Páginas de un PDF | `ATTACHMENTS_MAX_PAGES` | 100 | `attachment_too_many_pages` |
| Tamaño descomprimido de un `.docx` o de un flujo de un PDF | `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` | 10 MiB | `attachment_package_too_large` (Word) o `attachment_unreadable` (PDF) |
| Texto del mensaje más el de sus adjuntos | `ESTIMATION_MAX_TRANSCRIPTION_CHARS` | 60.000 caracteres | `attachments_too_long` |
| Tiempo para extraer todos los adjuntos del turno | `ATTACHMENTS_TIMEOUT_S` | 10 s | `attachment_timeout` |
| Cuerpo de la petición | Fijo | 32 MiB | 413 |

El texto de los adjuntos no tiene presupuesto propio: comparte los 60.000 caracteres del mensaje. La razón es el umbral de precio de la ventana deslizante. El peor caso de una consulta ya estaba ajustado a él, y un presupuesto aparte para los documentos lo habría superado: el historial conserva siempre el turno más reciente, por grande que sea, así que la consulta siguiente pasaría al tramo caro. Se cuenta el texto ya escapado (`&`, `<` y `>` como entidades), que es lo que de verdad se envía. Unos 60.000 caracteres son del orden de 20 páginas de texto denso; un documento mayor hay que resumirlo o partirlo.

El texto extraído se guarda en el historial con su turno, mientras quepa en la ventana: si se descartara, cambiar el formato o el nivel de detalle en el turno siguiente obligaría al modelo a estimar sin el documento.

**Por qué extracción local.** El ejercicio ofrece dos caminos: enviar el fichero al proveedor para que lo lea el modelo (A) o extraer el texto en el servicio y enviarlo como parte del prompt (B). Se ha elegido el B:

- Con el A, el turno queda atado a un proveedor: el respaldo entre Anthropic y Gemini dejaría de funcionar en cuanto hubiera un documento, porque cada uno recibe los ficheros de una forma distinta.
- El fichero tendría que reenviarse, o referenciarse, en cada turno del historial, y los tokens que ocupa los decidiría el proveedor. Con el B, el documento es texto: pasa por la misma pasarela, la misma caché y el mismo presupuesto que el mensaje, y su coste se conoce antes de consultar al modelo.
- El B no lee imágenes ni documentos escaneados, que el A sí leería. Para propuestas y actas en PDF o Word con texto es suficiente, y el rechazo de un documento sin texto lo dice de forma explícita.

**Ficheros hostiles.** Un PDF o un `.docx` puede estar construido para agotar la CPU o la memoria de quien lo abre, y `pypdf` trae límites pensados para no rechazar ningún documento real. El servicio fija los suyos:

- la extracción corre en un hilo, con dos extracciones simultáneas como máximo, así que el resto del servicio sigue respondiendo;
- ningún flujo de un PDF se expande más allá de `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` ni se analiza más allá de 300.000 elementos, y nunca se ejecuta un programa externo;
- un `.docx` se rechaza si declara más de ese máximo descomprimido, y se copia entrada a entrada, por tramos, sin descomprimir de ninguna más de lo que declara: el tamaño que el fichero dice tener no basta como garantía;
- el plazo `ATTACHMENTS_TIMEOUT_S` se comprueba dentro del propio hilo, también en mitad de una página.

Limitación conocida: un hilo de Python no se puede interrumpir desde fuera, así que el plazo es cooperativo. Un tramo de la biblioteca que no llama a ninguna función (descomprimir un flujo, por ejemplo) no se corta hasta que termina, y el exceso sobre el plazo es lo que dure ese tramo. El peor caso medido con ficheros construidos a propósito es de 4,4 s y unos 160 MiB por extracción. Vigilar el plazo encarece además la extracción entre 1,4 y 6,3 veces (un documento que cabe en el presupuesto tarda menos de 0,5 s). Es asumible para un servicio local; si se expusiera a terceros, el paso siguiente es extraer en un proceso aparte, el único que admite un límite duro de tiempo y de memoria.

**Turno en streaming.** `POST /api/v1/sessions/{session_id}/estimate/stream` recibe el mismo formulario, adjuntos incluidos, y compone el mismo prompt que el turno sin streaming, con el que comparte la caché. Responde con Server-Sent Events:

```bash
# -N muestra los eventos según llegan
curl -N -s -X POST "http://127.0.0.1:8000/api/v1/sessions/$SESSION_ID/estimate/stream" \
  --form-string "transcript=Seremos tres personas y el plazo es de dos meses." \
  --form-string "project_type=web_saas" \
  --form-string "detail_level=medium" \
  --form-string "output_format=line_items"
```

```text
event: delta
data: "## Estimación: Atlas\n\n"

event: delta
data: "| Tarea | Rol | Horas | Coste (EUR) |\n"

event: done
data: {"estimation": "## Estimación: Atlas\n\n…", "turn": 3, "project_metadata": {…}, "memory_updated": true, "attachments": [], …}
```

- `delta`: un fragmento de texto, como cadena JSON. La concatenación de todos es la `estimation` de `done`.
- `done`: la misma respuesta que el turno sin streaming. Llega después de actualizar la memoria y guardar el turno, es decir, lo que tarde la extracción tras el último `delta`. Cuando llega, la sesión ya está libre: se puede enviar el turno siguiente nada más recibirlo.
- `error`: `{error_type, message}`, con los tipos de los fallos del modelo (`refusal`, `timeout`, `all_providers_failed`…). La sesión no cambia y el mensaje se puede reenviar.
- Hay un único evento final, `done` o `error`. Tras 15 s sin eventos, el servicio envía un comentario `: ping`, que los clientes SSE ignoran.

Las comprobaciones previas (413, 400, 404, 422 y 409) son las de la tabla siguiente, en el mismo orden, y responden con su código HTTP antes de abrir el stream. Con el stream abierto la respuesta ya es un 200, y un fallo del modelo solo puede llegar como evento `error`.

Si el cliente corta la conexión, la regla es que **el turno se guarda si, y solo si, la estimación había terminado**:

- Corte durante los fragmentos: el servicio abandona la llamada al proveedor, registra `estimation_cancelled`, no guarda el turno ni la respuesta en la caché, no extrae la memoria y libera la sesión. El mensaje se puede reenviar.
- Corte con la estimación completa, mientras se extrae la memoria: el turno se guarda igual, con su memoria, porque el cliente ya tiene el texto entero. Como no ha recibido `done`, no sabe si se guardó: lo dice `turn_count` en `GET /api/v1/sessions/{session_id}`.

El corte no es instantáneo. Cada fragmento se lee en un hilo, que no se puede interrumpir, así que el servicio lo atiende cuando el proveedor entrega el siguiente fragmento, normalmente en milisegundos, o cuando vence su plazo (`LLM_TIMEOUT_S`). Hasta entonces la sesión sigue ocupada y un reenvío inmediato recibe 409.

**Errores de un turno**, en el orden en que se comprueban:

| Código | Cuándo | Cuerpo |
|---|---|---|
| 413 | El cuerpo declara más de 32 MiB, o el formulario los supera al leerlo | Texto o JSON, según quién lo detecte: no forma parte del contrato |
| 400 | El cuerpo no es un formulario (JSON, texto o vacío), está mal formado o lleva un campo de texto de más de 1 MiB | `{"detail": "…"}`: un mensaje, sin el texto enviado |
| 404 | La sesión no existe o ha caducado (también en `GET`) | `{"detail": {"error_type": "session_not_found", "message"}}` |
| 422 | Un fichero en un campo que no es `attachments` (`attachment_misplaced`) | El de validación de FastAPI, sin el nombre del fichero |
| 422 | Falta un campo, un parámetro no está en su lista o el mensaje está fuera de límites: mínimo 50 caracteres en el primer turno sin adjuntos y 1 en los demás, máximo `ESTIMATION_MAX_TRANSCRIPTION_CHARS` en todos | El de validación de FastAPI, sin el texto del mensaje |
| 422 | Un adjunto no válido (ver debajo) | El de validación de FastAPI, con un solo error |
| 409 | La sesión ya tiene un turno en curso; el segundo no se encola | `{"detail": {"error_type": "session_busy", "message"}}` |

Los rechazos de los adjuntos llevan un único error, el primero de esta lista:

1. `attachment_not_a_file`: el campo `attachments` lleva texto. Un valor vacío, como el que envía `/docs` cuando no se elige fichero, se ignora.
2. `too_many_attachments`: más ficheros que `ATTACHMENTS_MAX_FILES`.
3. Por cada fichero, en orden y sin leerlo: `attachment_empty`, `attachment_too_large` y `attachment_unsupported_type` por su extensión.
4. `attachment_unsupported_type` por la firma de cualquiera de los ficheros.
5. Al extraer, fichero a fichero: `attachment_encrypted`, `attachment_too_many_pages`, `attachment_package_too_large`, `attachment_unreadable`, `attachment_no_text`, `attachments_too_long` y `attachment_timeout`.

```json
{"detail": [{"type": "attachment_too_many_pages", "loc": ["body", "attachments", 1], "msg": "…", "ctx": {"max_pages": 100}}]}
```

`loc` señala el fichero por su posición entre los adjuntos del turno, desde 0, y nunca por su nombre, que puede ser un dato personal. `ctx` lleva el límite superado (`max_files`, `max_bytes`, `max_pages`, `max_length` o `timeout_s`) y `msg`, en español, dice qué hacer. Los adjuntos se validan y se extraen antes de reservar el turno: un adjunto no válido enviado a una sesión ocupada da 422, no 409.

Un identificador que no es un UUID da 422, salvo que el cuerpo supere el máximo o no se pueda leer como formulario: el 413 y el 400 se comprueban antes que nada. Los fallos del modelo son los de `POST /api/v1/estimate` (422 por negativa, 502, 503 y 504); en el turno en streaming llegan como evento `error`. Un turno que falla no modifica la sesión, ni el historial ni la memoria ni el contador, así que se puede reenviar el mismo mensaje. Una estimación cortada por el límite de tokens (`finish_reason: length`) sí se guarda: el historial refleja lo que el cliente ha recibido.

**Privacidad.**

- No hay autenticación: el `session_id` (UUID v4) es la única credencial de la sesión. Quien lo conoce puede leer la memoria y continuar la conversación.
- Los registros solo muestran sus 8 primeros caracteres, también en la URL que registra uvicorn, y nunca el contenido de la conversación ni de la memoria. No lo envíes como `X-Request-ID`: el servicio descarta el que repite un identificador de la URL de esa misma petición, pero en cualquier otra esa cabecera se registra tal cual.
- La conversación vive en la memoria del proceso. Una sesión caducada deja de ser accesible al instante, pero su texto no se borra de la memoria hasta que el almacén la descarta: al crear otra sesión, al consultar su identificador o al reiniciar el servicio. `GET` devuelve la memoria, pero ningún endpoint devuelve el texto de los mensajes ni de las estimaciones anteriores.
- Cada turno envía al proveedor el historial conservado y la memoria; con fallback, también a Google.
- El texto de un adjunto recibe el mismo trato que el mensaje: se envía al proveedor y queda en el historial, en la memoria del proceso, hasta que la ventana descarta su turno o la sesión caduca. Los ficheros no se guardan: se leen de la subida temporal, que se cierra al terminar la petición, se acepte o se rechace el turno. La respuesta devuelve el nombre saneado de cada adjunto y sus recuentos, nunca su texto. En la memoria del proyecto, un documento solo puede añadir hechos: no sustituye ni retira los ya fijados.
- La caché de respuestas sigue activa para todas las consultas del turno. Su clave incluye el system prompt (con la memoria) y todos los mensajes, así que solo acierta cuando se repite exactamente la misma conversación.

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

`project_memory/v1` tiene un system prompt que no depende de la petición (tarea, campos con sus límites, reglas y cinco ejemplos, entre ellos una rectificación y un mensaje con un documento adjunto) y un mensaje de usuario con el bloque `<adjuntos>` del turno, si los lleva, la memoria vigente en JSON y el mensaje del usuario dentro de `<transcripcion>`. El bloque es el mismo que el de la estimación, y sin adjuntos el mensaje no cambia.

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
- **Terceros:** los registros de uvicorn, LiteLLM y httpx salen con el mismo formato. La excepción son las dos líneas que uvicorn escribe antes de arrancar la aplicación. Los de los SDK y LiteLLM nunca bajan de WARNING, porque en DEBUG incluirían el cuerpo de las peticiones. Los del analizador de formularios (`python_multipart`) solo pasan desde ERROR: sus avisos citan bytes del cuerpo recibido. Los de `pypdf` no pasan nunca, tampoco sus errores: todos citan valores del documento que analiza, y lo que hace falta para operar lo dice `session_attachments_rejected`.

**Identificador de petición:** cada petición HTTP lleva un `request_id`, que aparece en todos sus eventos y se devuelve en la cabecera `X-Request-ID`. Se toma el de la petición si es válido (hasta 64 caracteres alfanuméricos, `-`, `_` o `.`) y no repite un identificador con forma de UUID de su propia URL; si no, se genera uno. La interfaz de Streamlit envía uno nuevo con cada turno y lo muestra en la barra lateral.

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
| `session_memory_extracted` | Extracción de la memoria obtenida y válida | `source` (`message`, o `attachments` si la consulta lleva los documentos del turno), métricas de esa consulta (`provider`, `model`, tokens, `latency_ms`, `cost_usd`, `cache_hit`) y `prompt_version` |
| `session_memory_extraction_failed` (WARNING) | La extracción falla; el turno continúa | `source`, `reason` (`provider_error`, `truncated` o `invalid_output`) y `error_type` o las métricas |
| `session_attachments_extracted` | Texto de los adjuntos de un turno extraído | `files`, `types`, `bytes`, `pages`, `chars` y `duration_ms` (la extracción en su hilo, sin la espera por un hueco) |
| `session_attachments_rejected` (WARNING) | Un adjunto invalida el turno (422) | `reason` (el tipo del error), `index` (posición del fichero, o nulo si el rechazo no es de un fichero concreto) y, en `attachment_unreadable`, `error` (la clase del error de la biblioteca, nunca su mensaje) |
| `session_turn_completed` | Turno guardado en la sesión | `turn`, `history_turns`, `history_chars`, `memory_updated`, `changed_fields` (nombres de los campos, nunca sus valores) |

Ejemplo: seguir una petición de principio a fin.

```bash
APP_ENV=production uv run uvicorn app.main:app 2> app.log
curl -s -X POST http://127.0.0.1:8000/api/v1/estimate -H "X-Request-ID: demo-1" \
  -H "Content-Type: application/json" \
  -d '{"transcription": "...", "project_type": "web_saas", "detail_level": "medium", "output_format": "line_items"}'
jq -c 'select(.request_id == "demo-1") | {event, provider, model, latency_ms, cost_usd, cache_hit}' app.log
```

**Privacidad:** los eventos nunca incluyen transcripciones, mensajes, prompts, respuestas, la memoria del proyecto, el nombre ni el texto de los ficheros adjuntos, ni claves. De un adjunto solo se registran recuentos: el nombre de un fichero puede ser un dato personal. Un turno sin adjuntos no emite ninguno de los dos eventos de adjuntos. Como segunda barrera, cualquier campo llamado `api_key`, `messages`, `content`, `transcription`, `transcript`, `prompt`, `system`, `estimation`, `history`, `project_metadata`, `session_id`, `attachments` o `filename` se sustituye por `[REDACTED]`.

### Interfaz de estimación (Streamlit)

La interfaz es un cliente más de la API: necesita el servicio levantado.

```bash
uv run uvicorn app.main:app                   # terminal 1: el servicio, con un solo worker
uv run streamlit run streamlit_app.py         # terminal 2: abre http://localhost:8501
```

Es una conversación sobre un mismo proyecto. Al abrirse crea una sesión en el servicio (`POST /api/v1/sessions`) y cada envío es un turno de esa sesión (`POST /api/v1/sessions/{session_id}/estimate/stream`): el mensaje, los adjuntos PDF o Word que quieras y el tipo de proyecto, el nivel de detalle y el formato de salida, que puedes cambiar de un turno a otro. En el primer mensaje va la transcripción de la reunión; en los siguientes, lo que quieras cambiar o añadir («Seremos tres personas», «Ya no usamos Rails»). La estimación se pinta a medida que llega y, cuando el servicio completa el turno, pasa a la conversación: el mensaje y los adjuntos del formulario se vacían y los selectores conservan su valor. Si el turno falla, la conversación no cambia y el formulario conserva lo escrito.

La barra lateral muestra:

- **Conversación:** los 8 primeros caracteres del identificador de la sesión (nunca completo, porque es su credencial) y el botón «Nueva conversación», que empieza otra sesión con la pantalla vacía y conserva lo escrito en el formulario.
- **Memoria del proyecto:** lo que el servicio recuerda tras cada turno (nombre, equipo, tecnologías, alcance, restricciones y opciones descartadas). Es la forma de ver qué hechos lleva el modelo de un turno al siguiente.
- **Última estimación:** número de turno, proveedor, modelo, uso de respaldo o de la caché, versión del prompt, motivo de finalización, tokens, latencia, coste y el `Request ID` para buscar el turno en los registros del servicio.

Qué pasa cuando algo se pierde:

- **Al recargar la página** se pierde la conversación mostrada, que vive en el estado de Streamlit, y se crea otra sesión. La anterior sigue en el servicio hasta que caduca, pero la interfaz ya no la conoce.
- **Al reiniciar el servicio** se pierden sus sesiones. El siguiente envío recibe un 404: la interfaz lo dice y pide pulsar «Nueva conversación». Los turnos ya mostrados siguen en pantalla y el mensaje queda en el formulario para reenviarlo.
- **Si un envío no termina** (el servicio falla a mitad, se agota el plazo o se detiene la ejecución), la interfaz consulta el estado de la sesión. Si el servicio ha guardado ese turno, avisa de que la conversación mostrada ya no coincide con la suya y recomienda empezar otra: el estado de la sesión no devuelve el contenido de los turnos, así que el que falta no se puede recuperar.

**Presentación segura:** el texto que no escribe la interfaz se muestra sin interpretarlo. El mensaje del usuario, los nombres de sus adjuntos y los valores de la memoria van como texto. La estimación, los avisos (que pueden citar el nombre de un adjunto rechazado) y los datos del panel de métricas van como Markdown sin HTML, sin imágenes y sin diagramas: cada `![` se muestra tal cual y los bloques de código se muestran sin lenguaje, porque Streamlit dibuja los de lenguaje `mermaid` y un diagrama puede llevar imágenes. Con adjuntos, un tercero puede escribir parte de lo que lee el modelo, y una imagen cuya URL llevara datos de la conversación los enviaría a ese tercero en cuanto se pintara, sin ningún clic. Los enlaces se conservan, porque exigen un clic. De un adjunto, la interfaz solo guarda el nombre.

La interfaz no importa la pasarela ni necesita API keys, y no valida tamaños ni tipos: las reglas son del servicio, y un adjunto rechazado se muestra con su nombre. Se configura con `ESTIMATION_API_URL` (por defecto `http://127.0.0.1:8000`) y `ESTIMATION_API_TIMEOUT_S` (180 s por turno completo). Si el servicio no responde, la interfaz dice cómo levantarlo; si se agota el plazo, corta la conexión y el servicio abandona la llamada al proveedor, salvo que la estimación ya hubiera terminado: entonces guarda el turno, y la interfaz lo detecta al consultar el estado de la sesión. Un turno cuesta unos 0,002 USD con Haiku, contando la extracción de la memoria (0,0025 USD con un adjunto), y el primer fragmento tarda entre 4 y 5 segundos.

La memoria de cada entrega indica cómo probar lo añadido en esa sesión.

## Seguridad

- Este repositorio es público: no se suben claves de API, archivos `.env`, credenciales ni datos de clientes.
- Las variables de entorno se documentan en un archivo `.env.example` sin valores reales.
