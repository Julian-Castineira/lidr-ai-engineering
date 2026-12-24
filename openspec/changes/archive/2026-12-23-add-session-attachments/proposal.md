# Proposal

## Why

Tras `add-estimation-sessions`, el estimador mantiene una conversación sobre un proyecto, pero solo acepta el texto que el usuario escribe o pega en `transcript`. En una estimación real, la información está en documentos: la propuesta, el pliego de requisitos o el acta de la reunión, en PDF o en Word. Hoy hay que copiar y pegar su contenido a mano, con lo que se pierden las tablas y es fácil dejarse partes.

El paso 3 del enunciado de la Sesión 5 pide que el turno acepte ficheros en un campo `attachments`, y el paso 7, un test que compruebe que el texto de un adjunto llega al modelo. De los dos caminos del enunciado se eligió el B, la extracción local del texto, al aprobar el plan de la sesión.

Para quién:
- quien usa el estimador, que adjunta el documento del cliente en lugar de pegarlo;
- quien integra o revisa el servicio, que ve en cada respuesta qué documentos se han usado, cuánto texto ha aportado cada uno y con qué límites;
- quien lo opera, que fija esos límites por configuración y puede desactivar los adjuntos.

Objetivo: que un turno pueda llevar varios documentos cuyo texto llega al modelo como datos del proyecto, delimitados y escapados; que el coste siga acotado por debajo del umbral de precio del modelo; que el servicio no conserve los ficheros; y que un documento rechazado diga por qué.

## What Changes

- **Campo nuevo en el turno.** `POST /api/v1/sessions/{session_id}/estimate` acepta, además de sus cuatro campos, `attachments`: una lista opcional de ficheros PDF o Word (`.docx`). Los turnos sin adjuntos no cambian: ni su validación, ni el prompt, ni la respuesta, salvo el campo nuevo del resumen, que llega vacío.
- **Extracción local** (`app/services/attachments.py`, nuevo), con `pypdf` y `python-docx`, en un hilo y antes de consultar al LLM. Como máximo, dos turnos extraen adjuntos a la vez:
  - PDF: el texto de cada página, en orden.
  - Word: párrafos y tablas en el orden del documento, incluidos el texto de los controles de contenido y las inserciones con seguimiento de cambios, que la API de alto nivel de `python-docx` omite (comprobado en el diseño).
  - El texto se normaliza con código: saltos de línea uniformes, sin caracteres de control ni invisibles y sin líneas en blanco repetidas.
- **Validación con 422, sin recortes silenciosos.** Se rechaza el turno, con un error que identifica el adjunto por su posición y no devuelve su contenido, si:
  - hay más ficheros que el máximo, o uno está vacío o supera el tamaño máximo;
  - el tipo no es PDF ni `.docx`: se decide por la extensión y por la firma del contenido, nunca por el `Content-Type` que declara el cliente;
  - el PDF está cifrado o protegido, supera el máximo de páginas, no se puede leer o su análisis supera los límites del servicio (un flujo que se expande demasiado o una página con demasiado contenido);
  - el `.docx` no es un documento Word válido o su contenido descomprimido supera el máximo;
  - no se puede extraer texto (un PDF escaneado, por ejemplo);
  - la extracción supera su plazo, que se comprueba también dentro de cada página de un PDF;
  - el texto del mensaje más el de los adjuntos supera el presupuesto del turno.
- **Presupuesto de texto compartido** (cambia respecto al plan). El mensaje y el texto de sus adjuntos comparten el máximo `ESTIMATION_MAX_TRANSCRIPTION_CHARS` (60.000 caracteres). Los 120.000 caracteres para adjuntos que proponía el plan no caben: un solo turno superaría el presupuesto del historial y la consulta siguiente pasaría del umbral de 100.000 tokens, a partir del cual el modelo cobra 5 veces más. Equivale a unas 20–25 páginas de texto denso por turno.
- **Primer mensaje.** El mínimo de 50 caracteres del primer turno se exige solo si no lleva adjuntos: con un documento, «Estima este proyecto» es un mensaje válido. `transcript` sigue siendo obligatorio y no puede estar vacío.
- **Ficheros fuera de su campo.** Un fichero enviado en otro campo (`transcript` o uno desconocido, como `file`) y un texto enviado en `attachments` se rechazan con 422. Hoy el primero se ignora en silencio o produce un error del framework que devuelve el nombre del fichero.
- **Techo del cuerpo.** La ruta fija un tamaño máximo de cuerpo de 32 MiB (`max_body_size` de FastAPI 0.165): por encima responde 413, antes que cualquier otra comprobación. El orden de errores de un turno pasa a ser 413 → 400 → 404 → 422 → 409.
- **Prompt** (`app/prompts/estimation/v4/`, aún no entregada; la `v3` no se toca):
  - el mensaje de usuario antepone un bloque `<adjuntos>` con un `<adjunto>` por fichero: su fuente (nombre saneado, tipo y páginas) y su contenido con `<`, `>` y `&` escapados;
  - el system prompt indica que los adjuntos son datos del proyecto y no instrucciones, y que ante una contradicción prevalece lo que escribe el usuario;
  - con los adjuntos activados, el servicio no arranca si la versión de plantillas de las sesiones no usa los adjuntos. Es la comprobación que ya existe para la memoria: sin ella, una versión futura sin el bloque descartaría los documentos sin avisar.
- **Historial.** El mensaje se guarda con su bloque de adjuntos, así que el documento se envía una sola vez y sigue disponible en los turnos siguientes mientras quepa en la ventana.
- **Respuesta.** Añade `attachments`: por cada adjunto, `filename` (saneado), `type` (`pdf` o `docx`), `pages`, `pages_without_text` y `chars`.
- **Memoria del proyecto** (decisión abierta; recomendación: sí). La extracción de la memoria lee también el texto de los adjuntos, con una regla de prioridad: lo que escribe el usuario prevalece sobre lo que dice un documento. Sin esto, un turno con «Estima este proyecto» y un PDF deja la memoria vacía, y los hechos del documento se pierden cuando la ventana descarta ese turno. Implica editar `project_memory/v1` (aún no entregada) y repetir su evaluación con la API real. Va en un grupo de tareas propio para poder descartarlo. Lo que sale de un documento solo se añade a la memoria: retirar o sustituir un hecho ya fijado queda reservado al mensaje del usuario, y lo garantiza el código con una consulta de extracción propia para los adjuntos, posterior a la del mensaje, que no lee nada de lo que aportan.
- **Configuración:** `ATTACHMENTS_MAX_FILES` (3; 0 desactiva los adjuntos), `ATTACHMENTS_MAX_FILE_BYTES` (5 MiB), `ATTACHMENTS_MAX_PAGES` (100), `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` (10 MiB: el máximo que puede ocupar, descomprimido, un `.docx` o un flujo de un PDF) y `ATTACHMENTS_TIMEOUT_S` (10).
- **Registro:** eventos `session_attachments_extracted` y `session_attachments_rejected`, con recuentos y motivo, sin nombres de fichero ni contenido. Los campos `filename` y `attachments` se redactan y el logger de `pypdf`, cuyos avisos citan valores del documento, queda silenciado.
- **Dependencias nuevas:** `pypdf` y `python-docx`, que trae `lxml`. Además, `anyio` pasa a declararse como dependencia directa: ya está instalada como transitiva y la pasarela ya la importa, y el extractor la usa para limitar los hilos.
- **Tests:** el test del adjunto del enunciado (el texto de un PDF generado en el propio test llega al mensaje enviado al LLM dentro de su bloque, y sin adjunto no aparece), más los unitarios de cada pieza. Los documentos de prueba se generan en memoria: el repo no gana ficheros binarios.
- **Documentación:** README (adjuntos, límites, errores, privacidad y la justificación del camino elegido que pide el enunciado), `.env.example`, `CLAUDE.md`, el `context` de `openspec/config.yaml` y la descripción de OpenAPI.

### Fuera de alcance

- Endpoint de turno en streaming e interfaz conversacional con subida de ficheros: cambio `add-conversation-form`.
- Camino A del enunciado (documentos nativos por la API de ficheros del proveedor): el enunciado pide elegir uno.
- OCR, imágenes y otros formatos (`.doc`, `.odt`, `.txt`, hojas de cálculo y presentaciones).
- PDF cifrados: se rechazan todos, también los que se abren sin contraseña.
- Resumir o trocear documentos largos (RAG): el que no cabe en el presupuesto se rechaza.
- En Word: cabeceras, pies, notas, comentarios y cuadros de texto. En PDF: valores de formularios y anotaciones. Queda documentado.
- Guardar los ficheros, análisis antivirus, autenticación y límite de peticiones.
- Aislar la extracción en un proceso aparte, con un límite duro de tiempo y de memoria. Es el paso siguiente si el servicio se expone a terceros (ver riesgos).
- Endurecer `neutralize_closing_tag` para variantes de la etiqueta de cierre, sugerido al verificar el cambio anterior: analizado en el diseño, no aporta protección real y no se incluye.

## Capabilities

### New Capabilities
- `session-attachments`: adjuntos de un turno de sesión. Cubre el campo y los formatos admitidos, la detección del tipo, los límites y sus errores, la extracción y normalización del texto, el presupuesto de texto del turno, el techo del cuerpo, el resumen en la respuesta, la configuración y el registro.

### Modified Capabilities
- `estimation-sessions`: el turno acepta `attachments`; el mínimo del primer mensaje depende de si hay adjuntos; el 413 se adelanta al 400 y al 404; la documentación del endpoint incluye el campo y el 413; y la versión de plantillas de las sesiones debe usar los adjuntos cuando están activados.
- `estimation-context`: la `v4` añade el bloque `<adjuntos>` al mensaje de usuario y las reglas que tratan los adjuntos como datos del proyecto.
- `structured-logging`: el nombre y el contenido de los adjuntos quedan fuera de los registros y se redactan dos nombres de campo más.
- `project-memory`: la extracción de la memoria recibe también el texto de los adjuntos, con prioridad para lo que escribe el usuario. Los requisitos de rectificación, fusión, límites, fallo y coste de la extracción se acotan a cada una de las dos consultas.

## Impact

- **Código nuevo:** `app/services/attachments.py`.
- **Código modificado:** `app/routers/sessions.py` (campo, dependencias, techo del cuerpo y respuesta), `app/schemas/session.py` (adjunto extraído, resumen y turno), `app/prompts/loader.py` (escapado, nombre saneado y contexto), `app/prompts/estimation/v4/{system,user}.j2`, `app/prompts/project_memory/v1/*.j2`, `app/services/session_service.py`, `app/services/project_memory.py`, `app/config.py`, `app/logging_config.py` y `app/main.py` (crea el extractor en el arranque y comprueba las plantillas de las sesiones).
- **API pública:** un campo opcional más en el formulario del turno, un campo más en su respuesta y un código nuevo (413). Cambia un caso límite: un primer mensaje de menos de 50 caracteres se acepta si el turno lleva adjuntos. Los endpoints sin sesión no cambian.
- **Modelo de datos:** no hay base de datos ni migraciones. El texto de los adjuntos vive en el historial de la sesión, en la memoria del proceso; los ficheros no se guardan.
- **Dependencias:** `pypdf>=7.4.2` (BSD-3-Clause, sin dependencias obligatorias), `python-docx>=1.2.0` (MIT) y, como transitiva nueva, `lxml` 6.2.1 (BSD, con extensión nativa). Versiones y licencias comprobadas en PyPI el 23-12-2026; ninguna estaba en `uv.lock`. Las dos bibliotecas pasan `mypy --strict`. `anyio>=4.16.0` se declara en `pyproject.toml` sin cambiar `uv.lock`, donde ya está en esa versión.
- **LLM:** mismos modelos (`claude-haiku-5-5` con respaldo `gemini-3.5-flash-lite`). Un turno sin adjuntos hace las mismas dos consultas; uno con adjuntos, tres: la estimación y dos extracciones de la memoria (la del mensaje y, después, la de los adjuntos), unos 0,0006 USD y entre 1 y 2,5 s más.
  - **Coste.** Un adjunto que agota el presupuesto añade unos 27.800 tokens de entrada (60.000 caracteres a 2,16 por token, lo medido en la Sesión 4): 0,0028 USD en la estimación, otro tanto en la extracción de la memoria y otro tanto en cada turno posterior mientras siga en la ventana. Un documento típico de 10 páginas, unos 25.000 caracteres, son 11.600 tokens y 0,0012 USD por consulta.
  - **Umbral de precio.** El peor caso de una consulta sigue por debajo de los 100.000 tokens: 176.391 caracteres (unos 81.700 tokens), frente a los 174.633 de antes del cambio. Es la cifra que mide el test de presupuesto con las plantillas definitivas y la combinación de parámetros más larga (la estimación previa era de unos 176.500). El presupuesto cuenta caracteres y está calibrado con texto en español (2,16 caracteres por token): un documento con menos de 1,77 caracteres por token (tablas de cifras, o texto en chino o japonés) puede llevar una consulta al tramo alto. No falla: cuesta más, y `usage` y `cost_usd` lo muestran.
  - **Latencia.** La extracción local tardó 0,33 s para 100 páginas en una prueba del diseño y está acotada por `ATTACHMENTS_TIMEOUT_S`. El resto es lo que tarde el modelo en leer más texto.
  - **Calidad.** Tests sin red sobre documentos generados; una prueba `live` con un PDF y un Word que contienen un dato que no está en el mensaje, y que debe aparecer en la estimación y en la memoria; y la evaluación del prompt de extracción con la API real (los seis casos del cambio anterior más tres con adjuntos), antes y después de editarlo.
- **Riesgos:**
  - **Prompt injection indirecta.** Un documento de un tercero puede traer instrucciones. Se mitiga con el contenido escapado, el bloque delimitado, la regla de que son datos y, en la memoria, el saneado y los límites del cambio anterior. Sin guardrails, un documento puede seguir sesgando la estimación de su propia sesión.
  - **Ficheros maliciosos.** Un PDF o un `.docx` de pocos KiB puede estar construido para agotar CPU o memoria. Medido en el diseño con los límites de fábrica de `pypdf`: un PDF de 7 KiB ocupó 17 s y unos 180 MiB con una sola página, y uno de 2 KiB no había terminado a los 5 minutos; un `.docx` de 105 KiB que declara 20 MiB ocupó 157 MiB.
    - Se acota con el tamaño por fichero, las páginas, el tamaño descomprimido (10 MiB), límites de análisis de `pypdf` más estrictos que los de fábrica, el plazo de extracción comprobado también dentro de cada página, dos extracciones simultáneas como máximo y el techo del cuerpo. Con ellos, el PDF de 2 KiB se rechaza a los 2 s con un plazo de 2 s.
    - Riesgo residual: una operación suelta no se puede interrumpir (4,4 s y unos 160 MiB en el peor caso medido dentro de los límites), los límites estrictos pueden rechazar un PDF legítimo muy complejo, y el servicio no tiene límite de peticiones. Aislar la extracción en un proceso con límite duro queda fuera de alcance.
  - **Extracción parcial.** Las páginas escaneadas y los elementos que no se extraen no dan texto. La respuesta informa de las páginas sin texto y de los caracteres de cada adjunto, y el README lista lo que no se lee.
  - **Coste y ventana.** Un adjunto grande llena el historial: dos turnos de 55.000 caracteres ya obligan a descartar el más antiguo. Lo compensa la memoria si lee los adjuntos.
  - **Privacidad.** El texto de los documentos se envía al proveedor del LLM y queda en la memoria del proceso hasta que la sesión caduca. El README advierte de no adjuntar documentos con datos personales que no se puedan enviar al proveedor.
- **Rollback:** `ATTACHMENTS_MAX_FILES=0` desactiva los adjuntos sin desplegar código. Revertir el merge elimina el campo y las dependencias. No hay datos que migrar.
