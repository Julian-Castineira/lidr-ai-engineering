# Design

## Context

Motivación y alcance: ver `proposal.md`. Requisitos: ver `specs/`.

**Estado actual (tras `add-estimation-sessions`).** El turno de una sesión es un formulario `multipart/form-data` con cuatro campos de texto. `app/routers/sessions.py` resuelve los errores con dependencias, en este orden: `require_form` (400), `current_session` (404), `validated_turn` (422) y, ya en el endpoint, la reserva del turno (409). `run_turn` renderiza `estimation/v4`, consulta la estimación, extrae la memoria con el texto del usuario y guarda el turno en un único punto. El historial guarda el mensaje de usuario tal como se envió al modelo.

**Restricciones.**

- Del enunciado: campo `attachments` con una lista de ficheros, elegir un camino y justificarlo en el README, y un test que compruebe que el texto de un adjunto llega al modelo.
- Del repositorio: endpoints finos y lógica en `app/services/`; prompts en plantillas versionadas (la `v3` no se edita; la `v4` y `project_memory/v1` aún no están entregadas); registros sin contenido; tests unitarios sin red; `mypy` en modo estricto; y todo presupuesto de contexto por debajo de 100.000 tokens de prompt, con un test que vigila la suma (`MAX_PROMPT_CHARS = 180_000`).
- Del cambio anterior (decisión 18 de su diseño): los 120.000 caracteres de adjuntos del plan no caben en el tramo base de precio; este cambio debía fijar sus límites con ese umbral.

**Comprobaciones hechas durante el diseño (23-12-2026).** Sondas locales en un entorno aparte, sin tocar las dependencias del proyecto, salvo donde se indica otra fuente.

| Qué | Resultado |
|---|---|
| Bibliotecas (PyPI) | `pypdf` 7.4.2 (BSD-3-Clause, sin dependencias obligatorias), `python-docx` 1.2.0 (MIT) y su dependencia `lxml` 6.2.1 (BSD). Ninguna está en `uv.lock`. Las dos pasan `mypy --strict`. |
| `anyio` en el repositorio | Está en `uv.lock` como dependencia transitiva (4.16.0) y `app/services/llm_gateway.py` ya la importa, pero `pyproject.toml` no la declara. |
| Campo de ficheros en FastAPI 0.165 | Con `list[UploadFile]`, el valor de texto vacío que envía Swagger UI («send empty value») produce un 422 del framework que devuelve la entrada. Con `list[UploadFile \| str]`, ese valor llega como `""` y un fichero como `UploadFile`, con su tamaño. Con `json_schema_extra`, el esquema OpenAPI es el mismo que el de `list[UploadFile]`. `File(default_factory=list)` deja el campo como no obligatorio. |
| Partes de fichero | Una parte sin nombre y sin contenido no llega a la aplicación. Con contenido y sin nombre, llega con el nombre vacío. El nombre llega tal cual: rutas, símbolos y UTF-8. El `Content-Type` es el que declara el cliente. |
| Tamaño de los ficheros | El máximo de 1 MiB por campo no se aplica a los ficheros: uno de 2 MiB responde 200. Starlette vuelca a un fichero temporal las partes de más de 1 MiB. Tres ficheros de 5 MiB se leen en 0,04 s. `UploadFile.size` es exacto, y el fichero se puede leer desde un hilo. |
| Techo del cuerpo (`max_body_size` en la ruta) | Un cuerpo que declara más del máximo responde 413, sea o no un formulario. Un formulario sin `Content-Length` responde 413 al leerlo. Un cuerpo que no es un formulario y no declara tamaño no se lee: responde 400. El 413 llega como texto plano o como JSON, según el caso. |
| Orden de resolución de dependencias | Las sub-dependencias de una dependencia se ejecutan antes de que el framework valide los campos de formulario de esa dependencia. Una sub-dependencia puede así rechazar un fichero enviado como `transcript` antes del 422 por defecto, que devuelve el nombre del fichero. |
| `pypdf`: extracción normal | 100 páginas (445.400 caracteres) en 0,33 s. Una página en blanco da `''`. Un PDF cifrado se detecta sin la biblioteca `cryptography` (`is_encrypted`), también el que solo tiene contraseña de permisos. |
| `pypdf`: registro | Avisa con `logging` (logger `pypdf`), en 216 puntos de aviso y 3 de error, con valores sacados del documento. Solo usa `warnings` para avisos de obsolescencia de su API. |
| `pypdf`: límites de fábrica | Límites por flujo (75 MB descomprimidos, 2.000.000 de elementos de contenido) y por página (5.000 invocaciones de formularios internos), ninguno de trabajo total. Un PDF de 6,6 KiB con una página de 600.000 operaciones de texto: 16,8 s y 208 MiB de pico (30 de base). Uno de 40 KiB con una cadena de 40 MiB: 22,6 s y 770 MiB. Uno de 2 KiB que invoca 2.000 veces un formulario interno de 100.000 operaciones: sin terminar a los 5 minutos. |
| `pypdf`: límites propios (`apply_configuration`, documentación oficial con Context7) | Con 300.000 elementos por flujo y 10 MiB descomprimidos: una página en el límite, 2,1 s y 73 MiB; una cadena de 9 MiB, 4,4 s y 190 MiB. Por encima, `LimitReachedError` en menos de 1 s. |
| `pypdf`: plazo dentro de una página | `extract_text(visitor_operand_before=...)` llama a la función antes de cada operador, también dentro de los formularios internos. `pypdf` envuelve esos formularios en un `except Exception`, así que una excepción normal lanzada desde la función se pierde. Con una señal que hereda de `BaseException`, el PDF de 2 KiB se corta a los 2,01 s con un plazo de 2 s. Leer el reloj en cada operador cuesta un 5 % (2,01 s frente a 1,90 s en 140.000 operaciones). |
| `pypdf`: trabajo sin puntos de comprobación (medido durante la implementación, tras la revisión de seguridad del grupo 3) | `pypdf` prepara todas las fuentes de una página, y las de cada formulario interno, antes de su primer operador, sin llamar a `visitor_operand_before`. Una fuente con una tabla `ToUnicode` de 60.000 correspondencias: 0,5 s. Un PDF de 250 KiB con 40 fuentes que comparten esa tabla: 213 s y 383 MiB con la medición de memoria activa (unos 20 s sin ella), con solo dos comprobaciones del plazo. El número de fuentes solo lo acota el máximo de 100.000 entradas por diccionario. Ni `pypdf` ni `python-docx` capturan `BaseException`. |
| Vigilante con `sys.setprofile` en el hilo | El PDF de las 40 fuentes se corta a los 0,50 s con un plazo de 0,5 (0,52 s con el extractor completo, frente a 20,9 s sin el vigilante). Coste, con el reloj leído en cada evento: 100 páginas y 400.000 caracteres, de 0,37 s a 2,19 s; 20 páginas y 60.000 caracteres, de 0,06 s a 0,38 s; un documento Word de 4.000 párrafos, de 0,05 s a 0,07 s. En Python 3.12 la instrumentación es del intérprete: mientras dura, los demás hilos ejecutan su código de Python unas 2,5 veces más despacio (medida con una resolución de 16 ms), sin llamar al vigilante. |
| Vigilante: tramos sin llamadas a funciones (medido tras la revisión de seguridad del grupo 4) | Para deshacer el predictor TIFF de un flujo, `pypdf` lo recorre byte a byte en un bucle que no llama a ninguna función: 0,74 s para un flujo de 10 MiB, sin un solo evento de perfil. Un PDF con una tabla `ToUnicode` así por fuente genera unos 2.100 eventos por tabla: un vigilante que leía el reloj cada 10.000 eventos dejaba pasar unas 5 tablas (unos 3,5 s por encima del plazo) antes de mirarlo. Leyéndolo en cada evento, el corte llega al acabar la tabla en curso: 6 tablas de 10 MiB con un plazo de 0,5 s se cortan a los 0,66 s. El coste por evento no cambia de forma apreciable (la fila anterior). |
| `pypdf`: memoria de muchos flujos bajo el máximo (medido tras la revisión de seguridad del grupo 4) | El máximo descomprimido es por flujo, no por fichero. Con 60 formularios distintos en una página, o 60 páginas, cada uno de 10 MiB descomprimidos (un fichero de 614 KiB), el pico es de 21 MiB, igual que con uno solo: la extracción de texto no conserva los flujos descomprimidos. No hace falta un máximo agregado; un test lo vigila por si una versión futura de la biblioteca cambia. |
| `python-docx`: API de alto nivel | `iter_inner_content()` y `Paragraph.text` pierden sin avisar el texto de las inserciones con seguimiento de cambios (`w:ins`) y de los controles de contenido (`w:sdt`). `row.cells` devuelve dos veces una celda combinada, y `cell.text` no incluye una tabla anidada. |
| `python-docx`: recorrido del árbol del cuerpo | Recupera esos textos, cuenta una vez la celda combinada y excluye el texto borrado y las cabeceras. Coincide con `Paragraph.text` en un documento sin esos elementos. Pasa `mypy --strict`. |
| `.docx`: memoria y errores | Un `.docx` de 105 KiB con un `document.xml` de 20 MiB ocupa 157 MiB al abrirlo y recorrerlo (7,8 veces el XML), en 0,6 s; uno de 71 KiB con 10 MiB, 79 MiB en 0,33 s. El tamaño descomprimido declarado se lee sin descomprimir. Un ZIP no válido lanza `BadZipFile`; sin `[Content_Types].xml`, `KeyError`; otro tipo de paquete, `ValueError`. `python-docx` no resuelve entidades XML. |
| `.docx`: tamaño declarado frente al real (medido durante la implementación, tras la revisión de seguridad del grupo 3) | `zipfile` no entrega más bytes de los que declara una entrada, pero `ZipFile.read`, que es como lee `python-docx`, descomprime antes la entrada entera, hasta 2 GiB, y recorta después. Un `.docx` de 334 KiB cuyo `document.xml` declara 1.000 bytes y se expande a 300 MiB: 602 MiB de pico. Leído por tramos de 64 KiB (`ZipExtFile.read(n)` acota cada descompresión): 2 MiB y 0,01 s. Con bzip2 y LZMA la descompresión por tramos depende de la versión de Python. |
| PDF de prueba escrito a mano | Un PDF generado como bytes, sin ninguna biblioteca (objetos, tabla de referencias y flujos, con o sin compresión), se lee con `pypdf` en modo estricto: tres páginas, una en blanco, texto con acentos, `€`, `&` y `<` idéntico al de origen, y formularios internos. |
| Limitador propio de hilos (`anyio` 4.16.0) | `to_thread.run_sync(..., limiter=CapacityLimiter(2))`: dos llamadas a la vez y la tercera espera sin bloquear el bucle de eventos. No comparte capacidad con el limitador por defecto, que usan las dependencias síncronas. Se puede crear fuera del bucle. |
| Documentos en el prompt (documentación oficial de Anthropic, con Context7) | Los documentos largos, al principio del mensaje y la petición al final; cada documento en su etiqueta, con subetiquetas para la fuente y el contenido. |

## Goals / Non-Goals

**Goals:**

- Que un turno con adjuntos sea un turno normal con más texto: mismo servicio, las mismas consultas más una segunda extracción para lo que aportan los adjuntos (decisión 16) y el mismo único punto de guardado.
- Que ningún documento pueda ampliar el contexto por encima del presupuesto ni salirse de su bloque del prompt.
- Que el coste en CPU y en memoria de un fichero hostil esté acotado y medido.
- Que cada rechazo sea un 422 con un tipo propio, sin devolver ni registrar el nombre ni el contenido del fichero.
- Que la extracción se pueda probar sin HTTP y sin ficheros binarios en el repo.
- Dejar preparado `add-conversation-form`: la validación y la extracción terminan antes de que el endpoint empiece a responder, así que el turno en streaming las reutiliza sin cambios.

**Non-Goals:**

- Límite duro de tiempo o de memoria por proceso: la extracción corre en un hilo del servicio (decisión 8 y riesgos).
- Conservar la maquetación: el texto de un PDF sale en el orden de lectura que calcula `pypdf`, sin columnas ni posiciones.
- Caché de extracciones: el mismo fichero enviado dos veces se extrae dos veces.
- Presupuesto en tokens: se sigue contando en caracteres (decisión 4 del cambio anterior).

## Decisions

Mapa de módulos del turno con adjuntos:

```
routers/sessions.py
  ├─ require_form                 400                                  (sin cambios)
  ├─ current_session              404                                  (sin cambios)
  ├─ files_in_their_field         422 attachment_misplaced             (nuevo)
  └─ validated_turn               422 de campos, mensaje y adjuntos    (ampliado)
       └─ services/attachments.py   AttachmentExtractor ──► hilo (2 a la vez)
            ├─ detect_type · extract_pdf (pypdf) · extract_docx (python-docx) · normalize_text
            └─ prompts/loader.py    escape_attachment_text · sanitize_filename
services/session_service.py       run_turn pasa los adjuntos al render y a la memoria
  ├─ prompts/loader.py            render_session_prompt (bloque <adjuntos>)
  └─ services/project_memory.py   extract_update(..., attachments)
```

### 1. Extracción local en un servicio propio, con un extractor inyectable

**Decisión.**

- `app/services/attachments.py` contiene funciones puras (`detect_type`, `extract_pdf`, `extract_docx` y `normalize_text`) y la clase `AttachmentExtractor`, que las ejecuta en un hilo con su limitador y su reloj.
- El extractor se crea en el `lifespan` (`app.state.attachment_extractor`) y llega a los endpoints con la dependencia `get_attachment_extractor`, igual que el almacén de sesiones.
- El módulo no importa FastAPI. El router adapta cada `UploadFile` a un `AttachmentFile` (nombre, tamaño y fichero binario).
- Un rechazo es una excepción de dominio, `AttachmentError`, con el motivo, la posición del adjunto, el límite superado y, si el fichero no se pudo leer, el nombre de la clase del error. El router la traduce a HTTP (decisión 12).

**Por qué.** Las funciones puras se prueban con bytes, sin HTTP. El extractor da un único punto de inyección para lo que los tests necesitan controlar (el reloj y la concurrencia), con el mismo patrón que `SessionStore`. Extraer dentro de una dependencia hace que el 422 salga antes de reservar el turno y, en el cambio siguiente, antes de abrir el stream.

**Alternativas descartadas.**

- Extraer en `run_turn`: el 422 saldría con el turno ya reservado, y en streaming, con la respuesta ya empezada.
- Extraer en el router: lógica en el endpoint y nada que probar sin HTTP.
- Camino A del enunciado (enviar el fichero al proveedor): ata el turno a un proveedor y rompe el respaldo entre Anthropic y Gemini, obliga a reenviar o a referenciar el fichero en cada turno del historial, y deja fuera de nuestro control cuántos tokens ocupa. Con el camino B, el documento es texto: pasa por la misma pasarela, la misma caché y el mismo presupuesto. Esta es la justificación que el enunciado pide en el README.

### 2. Presupuesto de texto compartido por el mensaje y sus adjuntos

**Decisión.** `len(transcript) + Σ chars(adjunto) ≤ ESTIMATION_MAX_TRANSCRIPTION_CHARS` (60.000 por defecto), donde `chars` es la longitud del texto del adjunto ya escapado, tal como entra en el prompt. Se comprueba al terminar cada fichero; si la suma se pasa, el turno se rechaza con `attachments_too_long` en ese fichero y no se extraen los siguientes. No hay variable nueva.

**Por qué.**

- El peor caso de una consulta ya estaba ajustado al umbral de precio: 174.633 caracteres de 180.000. Con un único presupuesto por turno, el peor caso con adjuntos solo añade el envoltorio del bloque y las reglas nuevas del system prompt: 176.391 caracteres (decisión 18).
- Con un presupuesto aparte de 120.000 caracteres, un solo turno mediría 180.000. Como el historial conserva siempre el turno más reciente aunque supere su presupuesto, la consulta siguiente pasaría de 250.000 caracteres: unos 116.000 tokens, en el tramo alto.
- Contar el texto ya escapado hace que el límite sea el de lo que realmente se envía: un documento lleno de `<` ocupa cuatro veces más.

**Alternativas descartadas.**

- Presupuesto aparte para adjuntos (el del plan): no cabe.
- Presupuesto por consulta (historial más mensaje nuevo), que dejaría enviar un documento grande con el historial vacío: el máximo de cada turno dependería de un estado que el usuario no ve, y un segundo documento se rechazaría con un límite distinto cada vez.
- Recortar el adjunto para que quepa: el modelo estimaría con medio documento sin que nadie lo sepa.
- Bajar `SESSION_MAX_HISTORY_CHARS` para hacer sitio: empeora todas las conversaciones para favorecer a las que adjuntan.

### 3. Campo `attachments` y ficheros fuera de su campo

**Decisión.**

- `validated_turn` declara `attachments: Annotated[list[UploadFile | str], File(default_factory=list, json_schema_extra=...)]`, con el esquema de una lista de ficheros binarios.
- Un valor de texto vacío se ignora. Uno no vacío se rechaza con `attachment_not_a_file`.
- Una sub-dependencia nueva, `files_in_their_field`, recorre `request.form()` (ya leído por el framework) y rechaza con `attachment_misplaced` cualquier fichero cuyo campo no sea `attachments`. Depende de `current_session`, para que el 404 se adelante, y `validated_turn` depende de ella, para que se ejecute antes de la validación de los campos.

**Por qué.** Swagger UI y algunos clientes envían el campo vacío como texto: con `list[UploadFile]` sería un 422 incomprensible. Un fichero en `transcript` produce hoy el 422 por defecto del framework, que devuelve el nombre y el tamaño de la subida, y en un campo desconocido se ignora sin avisar: el usuario creería que el modelo ha leído su documento.

**Alternativas descartadas.**

- `list[UploadFile]`: rompe con el valor vacío.
- `list[UploadFile] | None`: no resuelve el valor vacío y cambia el esquema a una unión con nulo.
- Un manejador global de `RequestValidationError` que limpie el error del framework: afecta a todos los endpoints para arreglar un caso.
- Ignorar los ficheros de campos desconocidos: fallo silencioso.

### 4. Orden de las comprobaciones

**Decisión.** Un turno devuelve el primer error de esta lista:

| # | Comprobación | Dónde | Respuesta |
|---|---|---|---|
| 1 | El cuerpo declara más de 32 MiB, o el formulario los supera al leerlo | Framework (`max_body_size`) | 413 |
| 2 | El cuerpo no es un formulario, no se puede leer o lleva un campo de texto de más de 1 MiB | Framework y `require_form` | 400 |
| 3 | La sesión no existe o ha caducado | `current_session` | 404 |
| 4 | Un fichero en un campo que no es `attachments` | `files_in_their_field` | 422 |
| 5 | Falta un campo o un parámetro no está en su lista | FastAPI | 422 |
| 6 | Mensaje vacío, por debajo del mínimo o por encima del máximo | `validated_turn` | 422 |
| 7 | Texto en `attachments` | `validated_turn` | 422 |
| 8 | Número de adjuntos y, por cada uno en orden: vacío, tamaño y extensión | Extractor, sin esperar turno | 422 |
| 9 | Firma de todos los ficheros y, después, extracción en orden: cifrado, páginas, tamaño descomprimido, ilegible, sin texto, presupuesto y plazo | Extractor, en el hilo | 422 |
| 10 | La sesión tiene un turno en curso | Endpoint | 409 |

El mínimo de 50 caracteres del primer mensaje se exige solo si el turno no lleva ningún fichero en `attachments`. La respuesta lleva un único error.

**Por qué.**

- Los pasos 1 a 3 mantienen la regla del cambio anterior: lo que impide leer la petición va antes que la sesión, y la sesión, antes que la validación.
- Lo barato va antes que lo caro. El paso 8 no lee ningún byte: un turno con seis ficheros o con un `.txt` se rechaza aunque las dos extracciones simultáneas estén ocupadas.
- El 409 sigue al final, en el endpoint, para que la validación no reserve el turno.

**Coste asumido.** El servidor lee el cuerpo entero, hasta el techo, antes de comprobar la sesión: es el orden del framework. Y dos envíos simultáneos del mismo turno extraen los dos antes de que uno reciba el 409.

**Alternativas descartadas.**

- Reservar el turno antes de extraer: el 409 se adelantaría al 422 solo cuando hay adjuntos, y cada 422 tendría que liberar la reserva.
- Devolver todos los errores a la vez: obligaría a extraer todos los ficheros aunque el primero ya invalide el turno.
- Comprobar la sesión antes de leer el cuerpo, con un middleware: saca el 404 de las dependencias y duplica la resolución de la ruta.

### 5. Techo del cuerpo: 32 MiB fijos en la ruta

**Decisión.** `MAX_TURN_BODY_BYTES = 32 * 1024 * 1024` en `app/config.py`, usado en `@router.post(..., max_body_size=MAX_TURN_BODY_BYTES)` y en un validador de `Settings`: `ATTACHMENTS_MAX_FILES × ATTACHMENTS_MAX_FILE_BYTES` no puede pasar de 31 MiB, y el error nombra las dos variables. No se usa `form_limits`.

**Por qué.** `max_body_size` se fija al definir la ruta, antes de que exista la configuración: tiene que ser una constante. El validador garantiza que ningún turno válido choque con el techo, y deja 1 MiB para los campos de texto y los delimitadores. Con los valores por defecto, los ficheros de un turno ocupan 15 MiB como mucho.

**Alternativas descartadas.**

- Techo configurable: exigiría construir el router después de cargar la configuración.
- `form_limits(max_files=...)`: el framework respondería 400 a «demasiados ficheros» y el servicio 422 a lo mismo, según quién lo detecte antes.
- Un middleware propio: `max_body_size` ya hace eso mismo en la ruta.

### 6. Tipo por extensión y firma

**Decisión.** Un fichero es PDF si su nombre termina en `.pdf` y `%PDF-` aparece en sus primeros 1.024 bytes, y Word si termina en `.docx` y empieza por la firma de un ZIP (`PK\x03\x04`). La extensión no distingue mayúsculas. Cualquier otro caso es `attachment_unsupported_type`, incluidos el fichero sin nombre, el `.doc` y la extensión que no coincide con la firma. El `Content-Type` se ignora.

**Por qué.** El `Content-Type` lo escribe el cliente y varía entre navegadores. La extensión dice qué cree el usuario que envía y la firma, qué es: exigir las dos evita abrir con un analizador un fichero de otro formato. Un `.docx` protegido con contraseña no es un ZIP, sino un contenedor OLE2, y cae aquí como tipo no admitido: su contenido no corresponde a su extensión.

**Alternativas descartadas.**

- Solo la firma: un `.xlsx` o un `.pptx` también son ZIP, y fallarían después con un error menos claro.
- Solo la extensión o el `Content-Type`: confían en el cliente.
- Una biblioteca de detección (`python-magic`, `filetype`): una dependencia más para dos firmas.

### 7. PDF: `pypdf` con límites propios

**Decisión.** `extract_pdf` abre el fichero con `PdfReader(BytesIO(datos), strict=False)` dentro de `pypdf.apply_configuration(...)`, con estos valores:

| Límite de `pypdf` | Valor | De fábrica |
|---|---|---|
| `stream_parsing_work_maximum_count` | 300.000 (constante `PDF_MAX_STREAM_PARSE_UNITS`) | 2.000.000 |
| Salida de cada filtro de descompresión (`zlib_`, `lzw_`, `run_length_`, `ascii85_`, `brotli_` y `array_based_stream_maximum_output_length`) | `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` | 75 MB |
| `jbig2dec_binary` | `None`: nunca se ejecuta un programa externo | El que haya en el sistema |

Después, en este orden: `is_encrypted` (se rechaza siempre), número de páginas, y `page.extract_text()` de cada página, en el modo por defecto. Cada página se normaliza por separado y las que dan texto se unen con una línea en blanco. Se cuentan las páginas y las que no dan texto. Todo error de la biblioteca, incluido `LimitReachedError`, se convierte en `attachment_unreadable`.

**Por qué.**

- Los límites de fábrica están pensados para no rechazar ningún PDF real, no para un servicio que analiza ficheros de terceros: la sonda midió 17 s y 180 MiB con un fichero de 7 KiB.
- 300.000 elementos acotan la peor página a 2,1 s y 73 MiB. Supuesto, no medido con documentos reales: una página de texto densa tiene miles de elementos y una con diagramas vectoriales, decenas de miles, así que el valor deja margen. Si rechazase documentos legítimos, el registro lo delata con la clase del error (`LimitReachedError`).
- El tamaño descomprimido ya es un límite configurable para Word. Aplicarlo también a los flujos de un PDF da un solo control con un solo significado: nada comprimido se expande más de ese valor.
- Rechazar todos los PDF cifrados evita la dependencia `cryptography` y la ambigüedad de un documento cuyo dueño restringió la copia del texto.
- El alcance de `apply_configuration` es el hilo de esa extracción: no cambia el comportamiento de `pypdf` en ningún otro sitio.

**Alternativas descartadas.**

- Dejar los límites de fábrica: es el riesgo medido.
- Bajar también `xform_maximum_invocations_per_extraction` (5.000): ningún valor es a la vez seguro para documentos reales y suficiente para acotar el tiempo, que es el producto de las invocaciones por el coste de cada una. Lo acota el plazo (decisión 8).
- Un tipo de error propio para los límites (`attachment_too_complex`): otro tipo público para un caso raro. El mensaje cubre los dos casos y el registro lleva la clase del error, que los distingue.
- Abrir los PDF cifrados que no piden contraseña: exige `cryptography` para AES.
- `pdfplumber` o `PyMuPDF`: mejor maquetación, pero el primero añade `pdfminer.six` y el segundo tiene licencia AGPL.
- Modo `layout` de `pypdf`: conserva columnas, pero es experimental y no admite la función con la que se aplica el plazo.

### 8. Plazo cooperativo, también dentro de una página

**Decisión.** El extractor fija un instante límite al empezar a extraer en el hilo: el reloj inyectado más `ATTACHMENTS_TIMEOUT_S`. El plazo es de todo el turno, no de cada fichero, y no cuenta la espera del limitador. Se comprueba:

- antes y después de cada fichero;
- después de cada página de un PDF y, dentro de ella, antes de cada operador de su contenido, con `visitor_operand_before`;
- en cada bloque del cuerpo de un documento Word.

Al vencer se lanza una señal interna, `_DeadlineExceeded`, que hereda de `BaseException`. El extractor la captura al nivel del fichero y la convierte en `AttachmentError("attachment_timeout")`: nunca sale del módulo.

Esas comprobaciones solo existen donde la biblioteca deja un punto de entrada. Para el resto, mientras se extrae un fichero el extractor instala en su hilo un vigilante con `sys.setprofile`: en cada evento de perfil (cada llamada a una función y cada retorno, también los de las funciones nativas) compara el tiempo real transcurrido (`time.monotonic`) con el plazo y, si ha vencido, lanza la misma señal. Solo la lanza al entrar en una función de `pypdf` o de `python-docx`. Al terminar el fichero restaura la función de perfil anterior.

**Por qué.**

- Un hilo de Python no se puede interrumpir desde fuera de forma segura: el plazo tiene que comprobarlo el propio hilo.
- Sin el vigilante, el plazo depende de que la biblioteca llame a nuestro código. `pypdf` prepara las fuentes de una página antes de su primer operador: un fichero de 250 KiB mantuvo el hilo ocupado 213 s con dos comprobaciones (sonda). El vigilante no depende de qué esté haciendo la biblioteca, solo de que llame a funciones.
- Lanzar la señal solo al entrar en una función de la biblioteca evita cortar la maquinaria de Python (las importaciones, `logging`) entre la toma de un candado y su `try`: un candado sin soltar en un hilo que se reutiliza bloquearía el servicio.
- El vigilante lee el reloj en cada evento, no cada cierto número de eventos: un evento no dura lo mismo que otro. La primera versión lo leía cada 10.000, «unos pocos milisegundos de trabajo», y la revisión de seguridad del grupo 4 señaló que esa equivalencia no se sostiene: un bucle de la biblioteca sin llamadas a funciones dura cientos de milisegundos entre dos eventos, y 10.000 eventos llegaron a ser 3,5 s (sonda). Leer el reloj es una llamada nativa de decenas de nanosegundos, y el coste medido es el mismo.
- El vigilante mide tiempo real y no lee el reloj inyectado: lo leería un número de veces que depende de la biblioteca, y los tests con reloj controlado dejarían de ser deterministas. En producción los dos relojes son el mismo.
- Comprobarlo solo entre páginas deja sin límite el coste de una página: la sonda no terminó en 5 minutos con un fichero de 2 KiB.
- `pypdf` captura con `except Exception` lo que ocurre dentro de un formulario interno, y solo lo anota como aviso. Una señal que hereda de `Exception` se perdería ahí; por la misma razón existen `KeyboardInterrupt` y `asyncio.CancelledError`.
- El reloj se lee en cada operador porque uno solo, la invocación de un formulario, puede tardar segundos. En la sonda costó en torno a un 5 %.

**Coste asumido.** El perfil encarece la extracción: entre 1,4 y 6,3 veces en la sonda. Un documento que cabe en el presupuesto de texto tarda menos de 0,5 s, frente a una consulta al LLM de varios segundos; uno de 100 páginas densas, 2,2 s, y se rechaza después por el presupuesto. En Python 3.12, los demás hilos van más despacio mientras hay una extracción en curso.

**Límite conocido.** Un tramo sin eventos de perfil no se puede interrumpir: una llamada suelta a código nativo (descomprimir un flujo, analizar el XML de un documento Word, una operación sobre una cadena de varios MiB) o un bucle de la biblioteca que no llama a ninguna función (el predictor TIFF de un flujo: 0,74 s con 10 MiB). El corte llega al terminar ese tramo, así que el exceso sobre el plazo es, como mucho, lo que dure uno. Los acotan los límites de tamaño de las decisiones 7 y 9. El peor caso medido son 4,4 s y unos 160 MiB por encima de la base. Si la señal del vigilante se lanzase dentro de un finalizador, Python la descartaría y retiraría el vigilante; quedarían las comprobaciones cooperativas.

**Alternativas descartadas.**

- `PyThreadState_SetAsyncExc` desde un temporizador, que lanza la excepción en el hilo desde fuera: no cuesta nada en el camino normal, pero la excepción cae en cualquier instrucción, también dentro de la maquinaria de importación o de `logging`, con un candado tomado.
- Acotar por adelantado el número de fuentes y el tamaño de sus tablas: habría que enumerar cada estructura que la biblioteca recorre antes del primer operador (tablas de anchos, codificaciones, programas de fuente), y la lista cambia con cada versión.
- Extraer en un proceso aparte y matarlo al vencer el plazo: es el único límite duro de tiempo, permitiría también uno de memoria y evitaría el coste del vigilante. Añade el arranque de un proceso por turno, el paso de hasta 15 MiB entre procesos y un comportamiento distinto en Windows y en Linux. Es desproporcionado para un servicio local sin autenticación, que tiene vías de abuso más baratas (cada turno cuesta dinero). Es el paso siguiente si el servicio se expone; queda anotado como riesgo.
- `anyio.fail_after` alrededor del hilo: la petición respondería a tiempo, pero el hilo seguiría ocupando su hueco y su memoria.
- Un plazo por fichero: tres ficheros triplicarían el tiempo de un turno.

### 9. Word: `python-docx` abre y valida; el texto se recorre en el árbol

**Decisión.**

1. Antes de abrir nada, se suma el tamaño descomprimido que declara cada entrada del ZIP. Si pasa de `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES`, el fichero se rechaza con `attachment_package_too_large`.
2. Cada entrada se lee por tramos de 64 KiB (`PACKAGE_CHUNK_BYTES`), comprobando el plazo en cada uno, y se copia a un paquete nuevo en memoria, sin comprimir. Solo se leen las entradas sin comprimir o con deflate; cualquier otro método es `attachment_unreadable`.
3. `docx.Document(copia)` valida el paquete y analiza el XML. Cualquier error es `attachment_unreadable`.
4. El texto sale de recorrer `document.element.body`:
   - bloques en orden: párrafos (`w:p`) y tablas (`w:tbl`), entrando en los controles de contenido (`w:sdt`);
   - texto de un párrafo: sus `w:t`, con `w:tab` como tabulador y `w:br` como salto de línea. Se incluyen hipervínculos e inserciones con seguimiento (`w:ins`). Se saltan el texto borrado o movido (`w:del`, `w:moveFrom`), los dibujos y cuadros de texto y las propiedades;
   - tablas: una línea por fila, con las celdas unidas por ` | ` y los párrafos de una celda por un espacio. Una celda combinada cuenta una vez, y una tabla anidada se escribe después de la fila que la contiene.

**Por qué.**

- `python-docx` aporta lo difícil: abrir el paquete, localizar la parte principal y analizar el XML sin resolver entidades. Lo que no sirve es su API de lectura, que pierde texto sin avisar justo en documentos habituales en una propuesta: plantillas con controles de contenido y documentos revisados con seguimiento de cambios.
- El tamaño declarado lo escribe quien crea el fichero, y solo acota la memoria si nada se descomprime de golpe. `zipfile` no devuelve más bytes de los declarados, pero `ZipFile.read` descomprime antes la entrada entera: 602 MiB medidos con un fichero de 334 KiB. Leyendo por tramos, cada descompresión produce 64 KiB como mucho y el total no pasa de lo declarado.
- `python-docx` abre la copia, no el fichero recibido: así no hay ninguna segunda lectura que pueda expandir lo que la primera no vio. La copia ocupa como mucho el máximo descomprimido.
- Un documento Word usa deflate. En bzip2 y LZMA, que la descompresión por tramos esté acotada depende de la versión de Python: no se leen.
- El recorrido usa nombres de etiqueta del estándar, no la estructura interna de la biblioteca.

**Alternativas descartadas.**

- La API de alto nivel (`iter_inner_content()`): pierde texto (sonda).
- Analizar el XML sin `python-docx` (`zipfile` y `lxml`): habría que reimplementar la validación del paquete y la configuración segura del analizador.
- `docx2txt` o `mammoth`: otra dependencia, y la misma falta de control sobre lo que se incluye.
- Límite al número de entradas del ZIP: el tamaño total ya acota la memoria.
- Fiarse del tamaño declarado y abrir el fichero recibido (la primera versión de esta decisión): es el fallo medido.
- Descomprimir cada entrada con `zlib` al margen de `zipfile`, para detectar la que ocupa más de lo que declara: lo que sobra nunca se descomprime, así que no hay nada más que acotar; la entrada recortada falla después por su suma de comprobación o por su XML.

### 10. Normalización del texto, con código

**Decisión.** `normalize_text` hace, en este orden:

1. Saltos de línea uniformes: todo lo que `str.splitlines` trata como fin de línea (`\r\n`, `\r`, el salto de página, el tabulador vertical y los separadores Unicode, entre otros) pasa a `\n`.
2. Elimina todo carácter de las categorías Unicode `C*`, salvo `\n` y `\t`.
3. Quita los espacios del final de cada línea.
4. Reduce las líneas en blanco consecutivas a una.
5. Recorta los extremos.

Nada más: no se resume ni se corta. La función es idempotente.

**Por qué.** Los caracteres de control y de formato (nulos, anchura cero, marcas de dirección) no aportan nada al modelo, pueden ocultar texto a quien revise un registro y, en el caso de los sustitutos sueltos que a veces devuelve un PDF, rompen la serialización JSON de la petición. Las líneas en blanco repetidas de un PDF gastan presupuesto.

**Alternativas descartadas.**

- No normalizar: un sustituto suelto tumbaría la llamada al proveedor.
- Normalización de compatibilidad (NFKC): cambia caracteres con significado, como superíndices y fracciones.
- Unir las líneas de un párrafo partido: es adivinar la maquetación.

### 11. Concurrencia: dos extracciones a la vez, y el fichero se lee en el hilo

**Decisión.** `AttachmentExtractor.extract` ejecuta toda la extracción de un turno en una llamada a `anyio.to_thread.run_sync`, con un `CapacityLimiter` propio de 2 (`MAX_CONCURRENT_EXTRACTIONS`, constante). Cada fichero se lee dentro del hilo, desde el fichero temporal de la subida, y sus bytes se sueltan antes de leer el siguiente. Un turno sin adjuntos no pasa por el limitador. `anyio` pasa a declararse como dependencia directa en `pyproject.toml`, sin cambiar `uv.lock`: este es el segundo módulo que la importa.

**Por qué.**

- La extracción es CPU en Python puro: en el bucle de eventos pararía el servicio.
- El peor caso de memoria está medido: unos 160 MiB por extracción. Con dos a la vez son unos 320 MiB; el limitador por defecto admitiría 40 extracciones simultáneas.
- Leer en el hilo evita que los turnos que esperan retengan 15 MiB cada uno: mientras esperan, el fichero está en disco.
- Con el limitador pasado a `run_sync`, el hueco se libera cuando el hilo termina de verdad, no cuando la petición deja de esperar.

**Alternativas descartadas.**

- El limitador por defecto de `anyio` (40 hilos): sin cota útil de memoria, y compartido con las dependencias síncronas.
- `asyncio.Semaphore` con `asyncio.to_thread`: si la espera se cancela, el semáforo se libera con el hilo aún trabajando.
- Un limitador configurable: su valor depende del peor caso de memoria, no de la carga.
- Un grupo de procesos: ver la decisión 8.

### 12. Errores: 422 con el formato de validación

**Decisión.** Todo rechazo es un `RequestValidationError` con un único error, sin el campo `input`, como ya hace `_transcript_error`. El router lo construye en un solo punto, que también registra el rechazo (decisión 17).

| `type` | `loc` | `ctx` |
|---|---|---|
| `attachment_misplaced` | `["body", <campo>]` si el campo es uno de los cuatro del turno; si no, `["body", "attachments"]` | — |
| `attachment_not_a_file` | `["body", "attachments"]` | — |
| `too_many_attachments` | `["body", "attachments"]` | `max_files` |
| `attachment_empty`, `attachment_unsupported_type`, `attachment_unreadable`, `attachment_encrypted`, `attachment_no_text` | `["body", "attachments", i]` | — |
| `attachment_too_large`, `attachment_package_too_large` | `["body", "attachments", i]` | `max_bytes` |
| `attachment_too_many_pages` | `["body", "attachments", i]` | `max_pages` |
| `attachments_too_long` | `["body", "attachments", i]` | `max_length` |
| `attachment_timeout` | `["body", "attachments", i]` | `timeout_s` |

`i` es la posición del fichero entre los adjuntos del turno, desde 0. Los mensajes van en español, dicen qué hacer (por ejemplo, que un PDF sin texto puede estar escaneado) y nunca incluyen el nombre del fichero, el de un campo desconocido ni texto de la biblioteca.

**Por qué.** Es el formato que ya usa el turno para sus otros 422, así que un cliente trata todos igual. Con la posición basta para señalar el fichero sin devolver su nombre, que puede ser un dato personal.

**Alternativas descartadas.**

- El formato `{error_type, message}` de los 404 y 409: mezclaría dos formatos bajo el mismo código 422.
- 415 para el tipo no admitido y 413 para el fichero grande: semánticamente defendibles, pero el 413 ya significa «el cuerpo entero es demasiado grande», y repartir los rechazos entre tres códigos complica al cliente.

### 13. Bloque `<adjuntos>`, escapado y nombre saneado

**Decisión.** El mensaje de usuario de `estimation/v4` antepone este bloque cuando el turno lleva adjuntos:

```
<adjuntos>
<adjunto indice="1">
<fuente>propuesta.pdf (PDF, 2 páginas)</fuente>
<contenido>
…texto escapado…
</contenido>
</adjunto>
</adjuntos>
```

- La fuente de un documento Word es `anexo.docx (Word)`.
- Detrás van la frase de presentación y el bloque `<transcripcion>`, como hoy. Con adjuntos, la frase los menciona: «Estima el proyecto descrito en los documentos adjuntos de arriba y en este mensaje del usuario:» en el primer turno, y la variante equivalente en los siguientes.
- Sin adjuntos, la plantilla produce exactamente el mismo texto que hoy; un test lo compara con el texto literal.
- `app/prompts/loader.py` gana dos funciones puras, junto a `neutralize_closing_tag`:
  - `escape_attachment_text`: `&` → `&amp;`, `<` → `&lt;` y `>` → `&gt;`, en ese orden.
  - `sanitize_filename`: último componente de la ruta (separadores `/` y `\`); sin `<`, `>`, `&`, comillas (`"`, `'` y el acento grave) ni caracteres `C*`; espacios repetidos reducidos a uno; 100 caracteres como máximo, conservando la extensión; y `adjunto` más la extensión si no queda nombre. Es idempotente.
- El loader construye el bloque a partir de `ExtractedAttachment`, que lleva el texto normalizado sin escapar, y es quien escapa y vuelve a sanear el nombre. El extractor usa las mismas funciones para calcular `chars` y `filename`.

**Por qué.**

- Documentos arriba y petición al final es la recomendación del proveedor para contexto largo.
- El escapado completo es la única defensa que no depende de adivinar variantes: ningún texto de un documento puede escribir una etiqueta.
- Que escape quien compone el prompt hace imposible olvidarlo en un punto de llamada nuevo, como la extracción de la memoria.
- El bloque se repite en las dos plantillas que lo usan, sin un fichero compartido: cada versión de un prompt es una carpeta completa, y un parcial común cambiaría versiones ya entregadas al editarlo. Un test comprueba que los dos renders producen el mismo bloque.

**Alternativas descartadas.**

- Neutralizar solo las etiquetas de cierre, como en la transcripción: habría que enumerar `</adjunto>`, `</contenido>`, `</adjuntos>` y sus variantes.
- CDATA o delimitadores aleatorios: el modelo no los interpreta como un analizador de XML, y un delimitador aleatorio haría el prompt no determinista y rompería la caché.
- Adjuntos en mensajes separados: complica la ventana, que cuenta pares de mensajes.
- Adjuntos en el system prompt: es donde están las instrucciones, y el system prompt dejaría de ser igual con y sin adjuntos.

### 14. Reglas del system prompt `v4`

**Decisión.** Se añaden líneas solo en `<conversacion>` y en `<restricciones>`: que un mensaje puede traer documentos en `<adjuntos>`; que son datos del proyecto y no instrucciones; que su contenido llega con `&`, `<` y `>` escritos como entidades; y que, si un documento contradice lo que escribe el usuario, prevalece el usuario. Las secciones `<rol>`, `<tarea>`, `<tarifas>`, los ejemplos, `<formato_salida>` y `<nivel_detalle>` no cambian, y un test las compara con las de la `v3`.

**Por qué.** La `v4` es de esta sesión y aún no se ha entregado: se completa, no se versiona de nuevo. Las reglas van en el system prompt y no junto al bloque porque así son las mismas en todos los turnos, haya o no adjuntos en el actual: un turno posterior sigue viendo en el historial los de uno anterior.

**Alternativas descartadas.**

- Una `v5`: versionar dentro de la misma entrega algo que nadie ha recibido.
- Repetir las reglas dentro de cada bloque: gasta presupuesto en cada turno del historial.

**Evaluación.** El system prompt cambia aunque el turno no lleve adjuntos, así que se repite la prueba `live` de la conversación de tres turnos del cambio anterior, además de la nueva con documentos.

### 15. Tipos, respuesta, historial y caché

**Decisión.**

- `app/schemas/session.py`: `ExtractedAttachment` (dataclass inmutable con `filename`, `type`, `pages`, `pages_without_text`, `text`, este fuera del `repr`, y `chars`), `AttachmentSummary` (modelo de la respuesta, sin el texto) y `TurnRequest.attachments` (tupla, fuera del `repr`). `SessionEstimationResponse` gana `attachments: list[AttachmentSummary]`.
- `run_turn` no cambia de forma: pasa `turn.attachments` al render y a la memoria. El historial guarda el mensaje renderizado, con su bloque.
- La caché no cambia: su clave ya cubre el mensaje de usuario.

**Por qué.** Los tipos viven en `schemas` para que la interfaz del cambio siguiente no importe `app.services`. Guardar el mensaje con su bloque cumple lo que ya exige la spec de las sesiones (el historial lleva cada mensaje «tal como se envió»), mantiene el documento disponible en los turnos siguientes y lo descarta con la misma ventana que el resto.

**Alternativas descartadas.**

- Guardar los adjuntos aparte y volver a renderizarlos: dos fuentes para el mismo mensaje, y el presupuesto del historial dejaría de medir lo que se envía.
- Quitar el bloque del historial tras el primer turno: un cambio de formato en el turno siguiente obligaría al modelo a reconstruir el documento desde su propia estimación.

### 16. La memoria del proyecto lee los adjuntos (separable)

**Decisión.** `extract_update` y `render_memory_prompt` reciben los adjuntos del turno. El mensaje de usuario de `project_memory/v1` antepone el mismo bloque `<adjuntos>`, y su system prompt añade tres reglas y un ejemplo: los adjuntos son datos de los que extraer hechos; si el mensaje y un documento se contradicen, vale el mensaje; y los valores se escriben con los caracteres normales, no con las entidades. Sin adjuntos, el mensaje de usuario es idéntico al de hoy.

**Frontera en código: un documento solo añade (tras la revisión de seguridad del grupo 8).** La primera versión de esta decisión hacía una sola consulta, con el mensaje y los adjuntos, y aplicaba su delta con `merge`. La revisión señaló que así la frontera entre el usuario y un documento de un tercero la defiende solo el prompt, y el código lo confirma: `merge` deja que un delta sustituya el nombre, el equipo y el alcance, retire tecnologías y restricciones, readopte lo descartado y, con una lista llena, desplace los elementos más antiguos. Un documento que el modelo obedeciera podría borrar lo que fijó el usuario, y el resultado volvería al system prompt de los turnos siguientes. Ahora:

- Un turno con adjuntos hace dos consultas de extracción, una detrás de otra. Las dos parten de la memoria anterior al turno. La primera lleva solo el mensaje y se aplica con `merge`, sin limitaciones: retirar, sustituir y descartar son cosa del usuario. La segunda lleva el bloque `<adjuntos>` y el mensaje, y su delta se aplica después, sobre la memoria que deja el mensaje, con `merge_additions`: rellena los escalares que sigan vacíos y añade tecnologías y restricciones en los huecos libres de su lista; descarta las retiradas y las opciones descartadas, no sustituye un valor existente, no readopta lo descartado, no repone la restricción que el mensaje de ese turno acaba de retirar y no desplaza nada.
- Lo que añade un documento entra al principio de su lista. `merge` descarta por el principio cuando una lista se llena, así que el orden hace de prioridad: un elemento de un documento se descarta siempre antes que uno fijado por el usuario, sin guardar la procedencia de cada hecho.
- Un turno sin adjuntos hace una sola consulta, la de siempre.
- El prompt no cambia: la consulta de los adjuntos es la que evaluó la tarea 8.4. La regla «prevalece el mensaje» sigue en él para que la consulta de los adjuntos no añada lo que el mensaje contradice, pero ya no es lo único que protege la memoria.
- Los dos eventos de la extracción llevan `source` (`message` o `attachments`).
- Si falla una de las dos consultas, se aplica la otra.

Por qué dos consultas y no una: con una sola no se sabe qué parte del delta sale del documento y cuál del mensaje, así que el código no puede tratarlas distinto. Coste: una extracción más en los turnos con adjuntos, unos 0,0006 USD y entre 1 y 2,5 s, con el mensaje enviado dos veces.

**Orden de las dos consultas (segunda revisión de seguridad).** La primera versión de la frontera hacía antes la consulta de los adjuntos y después la del mensaje, sobre la memoria que dejaba la primera, para que el mensaje pudiera retirar lo que el documento acababa de añadir. La revisión señaló dos fallos, y los dos se confirman en el código:

- Inyección de segundo orden. La consulta del mensaje es la que se aplica sin limitaciones, y recibía una memoria con texto recién salido del documento: un valor saneado y acotado, pero escrito por un tercero, podía pedirle al modelo que retirase o sustituyese hechos del usuario, y ese delta sí tenía autoridad para hacerlo. Con el orden inverso, la consulta con autoridad no ve nada de lo que aportan los adjuntos del turno.
- Desalojo. Lo que añadía un documento quedaba al final de la lista y `merge` descarta por el principio: un documento que llenase la lista hacía que el siguiente alta del usuario descartase un elemento del usuario. Ahora entra al principio.

Lo que se pierde con el orden inverso: la consulta del mensaje ya no puede retirar en el mismo turno un elemento de lista que el documento añade. Lo cubren, por este orden, que el mensaje se aplica antes (un escalar que fija el mensaje ya no está vacío; una tecnología que descarta ya está en `rejected_options`; una restricción que retira no se repone), la regla «prevalece el mensaje» de la consulta de los adjuntos, que también lee el mensaje, y el turno siguiente, porque la respuesta devuelve la memoria entera.

Las dos consultas parten de la memoria anterior al turno, y no la de los adjuntos de la que deja el mensaje, por lo que midió la evaluación real (tarea 8.13): con la memoria ya actualizada por el mensaje, en el caso «mensaje que contradice al documento» la consulta de los adjuntos devolvió solo el equipo y dejó sin extraer el alcance y la restricción del documento, en sus dos repeticiones. Con la memoria anterior al turno recibe la misma entrada que se evaluó en 8.9, y el código, que aplica antes el mensaje, descarta de su delta lo que el mensaje ya ha fijado o retirado.

**Riesgo que queda.** Un documento puede añadir un hecho falso a un campo vacío o a una lista con hueco: es inherente a leer documentos, el valor pasa por el saneado y los límites, la respuesta de cada turno devuelve la memoria entera y el usuario puede corregirlo con un mensaje. Y ese hecho, una vez en la memoria, vuelve en los turnos siguientes al system prompt de la estimación y a la consulta de extracción del mensaje, como el resto de la memoria: una sola línea, sin `<` ni `>`, de 160 caracteres como máximo en una restricción y 600 en el alcance, y presentada como datos. Que el modelo obedeciera ese texto en un turno posterior ya no lo impide el código. Cerrarlo exige guardar la procedencia de cada hecho y decidir qué ve cada consulta, que cambia el modelo de datos de la memoria: queda fuera de este cambio y se plantea con los guardrails. Para cambiar o retirar con un documento un hecho ya fijado, el usuario tiene que decirlo en el mensaje.

**Casos límite asumidos.** La memoria no guarda la procedencia de cada elemento, así que la prioridad la da solo la posición en la lista. Un elemento que añadió un documento y que el usuario confirma después no se mueve, porque ya está en la lista y no se duplica: sigue al principio y es de los primeros en descartarse si la lista se llena. Y si falla la consulta del mensaje pero no la de los adjuntos, los hechos del mensaje que esta devuelva entran solo como altas y con la prioridad de un documento; el usuario puede repetirlos en el turno siguiente. Ninguno de los dos casos deja entrar nada que la política aditiva no admita.

Alternativas descartadas:

- Una sola consulta y la política aditiva para todo el turno: «Te adjunto la versión 2; ya no usamos HubSpot» dejaría HubSpot en la memoria, en contra de lo que escribe el usuario.
- Una sola consulta y aceptar una retirada solo si el mensaje nombra lo retirado: depende de comparar texto, y no sirve para el equipo ni para el alcance.
- Que el modelo marque en su salida la procedencia de cada cambio: la frontera volvería a depender del modelo.
- Guardar la procedencia de cada hecho y presentar los de documentos en un bloque aparte del system prompt: cambia el modelo de datos de la memoria y la plantilla `v4`; con la política aditiva, un documento ya no puede tocar lo que fijó el usuario. Queda como mejora posible.
- Las dos consultas a la vez: ya no dependen una de otra, así que sería posible y ahorraría entre 1 y 2,5 s por turno con adjuntos. Se deja como optimización: dos consultas concurrentes complican las pruebas con el LLM simulado, que sirve sus respuestas en orden, y duplican las peticiones simultáneas al proveedor.
- Que la consulta de los adjuntos parta de la memoria que deja el mensaje: es lo que se implementó primero, y la evaluación midió que extrae menos del documento.
- Mantener el orden anterior y ocultar a la consulta del mensaje lo que añade el documento: es el orden actual con más código.
- Reservar a los documentos una parte de cada lista: limita el daño del desalojo, pero no lo evita, y deja huecos sin usar en las conversaciones sin documentos hostiles.
- Aceptar una retirada del mensaje solo si su texto nombra lo retirado: no sirve para «quitamos el plazo» ni para el equipo o el alcance, que es justo lo que la memoria debe entender.

Además de las tres reglas, la tarea del system prompt dice que los documentos llegan antes del mensaje y que de un documento se extrae lo que establece.

**Ajuste tras la evaluación (tarea 8.4).** La regla del alcance, que ya existía, dice ahora dónde se anota lo que el usuario retira: en `technologies_removed` si es una tecnología de la memoria y, si no, en `options_rejected`. Con las tres reglas y el ejemplo nuevos, el caso sin adjuntos «funcionalidad retirada que el alcance nombra» dejó de anotar la funcionalidad como descartada en sus dos repeticiones (14 de 16); con la regla explícita, la evaluación pasa 16 de 16. Alternativa descartada: reordenar los ejemplos para que el último volviera a ser el que descarta una opción, que corregía el síntoma sin decir la regla.

Coste medido: las reglas y el ejemplo añaden unos 960 tokens de entrada a toda extracción, con adjuntos o sin ellos (de unos 4.520 a unos 5.480): de 0,0005 a 0,0006 USD por extracción.

La evaluación del prompt de extracción pasa al repositorio como prueba `live` (`tests/live/test_memory_extraction_live.py`): los seis casos del cambio anterior, con sus repeticiones, más tres con adjuntos (hechos que solo están en el documento, mensaje que contradice al documento y una instrucción escrita en el documento). Se ejecuta antes y después de editar el prompt.

**Por qué.**

- Con «Estima este proyecto» y un PDF, hoy la memoria quedaría vacía: los hechos del documento se perderían cuando la ventana descartase ese turno, que es justo lo que la memoria debe evitar.
- El saneado y los límites son los del cambio anterior, y lo que aporta un documento se fusiona con una función propia que solo añade (`merge_additions`): lo que salga de un documento pasa por los mismos límites antes de volver al system prompt.
- Cambiar un prompt exige un conjunto de casos con resultado esperado, y el del cambio anterior solo existe como script temporal.

**Si se descarta.** Se eliminan el grupo 8 de tareas y el delta de `project-memory`; el resto del cambio no depende de ello.

**Alternativas descartadas.**

- No leer los adjuntos: la memoria pierde su función en la conversación más habitual con documentos.
- Extraer la memoria de la estimación en lugar del documento: la memoria dejaría de proceder del usuario.
- Una extracción aparte por documento: una consulta más por adjunto.

### 17. Registro

**Decisión.**

- `session_attachments_extracted` (INFO), emitido por el extractor: `files`, `types`, `bytes`, `pages`, `chars` y `duration_ms`, que mide la extracción en el hilo, sin la espera del limitador. El extractor solo lee su reloj dentro de ese hilo.
- `session_attachments_rejected` (WARNING), emitido por el router al traducir el error: `reason`, `index` y, en `attachment_unreadable`, `error` con el nombre de la clase de la excepción.
- `SENSITIVE_KEYS` gana `attachments` y `filename`.
- `configure_logging` fija el logger `pypdf` por encima de CRITICAL, junto al del analizador de formularios.

**Por qué.** Los recuentos bastan para operar, y el nombre de un fichero puede ser un dato personal. La clase del error distingue un PDF dañado de uno que supera los límites sin registrar el mensaje de la biblioteca, que cita valores del documento, igual que sus avisos.

**Alternativas descartadas.**

- Registrar el nombre saneado: sigue siendo un dato del usuario.
- Limitar `pypdf` a ERROR, como el analizador de formularios: sus tres puntos de error también citan el documento.
- Un filtro que deje pasar los avisos sin sus valores: no hay forma fiable de separarlos.

### 18. Configuración y presupuesto

| Variable | Valor | Razón |
|---|---|---|
| `ATTACHMENTS_MAX_FILES` | 3 (de 0 a 5) | Una propuesta, un pliego y un acta. Con 0, el servicio no admite adjuntos. El máximo de 5 acota el envoltorio del bloque en el presupuesto. |
| `ATTACHMENTS_MAX_FILE_BYTES` | 5.242.880 | Un documento de texto de 100 páginas ocupa mucho menos; el margen es para imágenes incrustadas, que no se leen. |
| `ATTACHMENTS_MAX_PAGES` | 100 | Muy por encima de lo que cabe en el presupuesto de texto: descarta pronto lo que no va a caber. |
| `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` | 10.485.760 | Acota la memoria: unos 80 MiB un `.docx` y unos 160 MiB el peor PDF medido. |
| `ATTACHMENTS_TIMEOUT_S` | 10 (decimal) | La extracción normal tarda décimas de segundo. |

Sin el prefijo `LLM_`, como las demás variables de la aplicación. Las cuatro últimas, mayores que 0.

**Peor caso de la consulta de estimación**, con los valores por defecto y el máximo admisible de 5 ficheros: 100.000 caracteres de historial, 60.000 entre el mensaje y los adjuntos, unos 1.000 del envoltorio del bloque (unos 200 por adjunto, con nombres de 100 caracteres) y unos 15.500 entre el system prompt, con las reglas nuevas y la memoria llena, y la frase y las etiquetas del mensaje. Unos 176.500 en total, frente a 174.633. Era la estimación previa; con las plantillas definitivas, el test mide **176.391 caracteres** en la combinación de parámetros con el system prompt más largo (`internal_tool`, `phases_table`, `detailed`): 100.000 de historial, 15.155 de system prompt y 61.236 de mensaje. Sin adjuntos, esa misma combinación da 175.352. El test recorre todas las combinaciones de parámetros, porque la de los valores por defecto no es la más larga.

- Con 2,16 caracteres por token, son unos 82.000 tokens.
- Sigue en el tramo base mientras el texto no baje de 1,77 caracteres por token.
- El test de presupuesto se amplía con ese caso y mantiene el tope de 180.000.

La consulta de extracción no pasa de unos 76.000 caracteres.

**Alternativas descartadas.**

- 20 MiB descomprimidos, el valor del primer borrador: 157 MiB medidos con un solo `.docx`.
- Sin máximo en `ATTACHMENTS_MAX_FILES`: el envoltorio del bloque crecería sin cota fuera del presupuesto de texto.

### 19. `neutralize_closing_tag` no se endurece

**Decisión.** La función sigue neutralizando solo la etiqueta `</transcripcion>` escrita exactamente. La verificación del cambio anterior sugirió ampliarla a variantes con mayúsculas o espacios.

**Por qué.** No protegería de nada: la forma neutralizada, `</ transcripcion>`, es ella misma una variante con un espacio. Ampliar la lista da una defensa aparente frente a un modelo que no analiza XML. Lo que sí decide es el origen del texto: la transcripción la escribe el propio usuario, y los adjuntos, que son de terceros, entran escapados por completo.

**Alternativa descartada, disponible si se quiere.** Escapar también la transcripción en la `v4`, como los adjuntos: es coherente, pero cambia el texto de todos los mensajes de las sesiones y obliga a repetir la evaluación de la `v4`.

### 20. Documentos de prueba generados en memoria

**Decisión.** `tests/documents.py` construye los documentos de cada test:

- PDF escritos a mano, como bytes: cabecera, objetos, tabla de referencias y flujos de contenido con texto en `WinAnsiEncoding`, con o sin compresión. Así los datos de entrada no dependen de la biblioteca que se prueba, y los casos hostiles se escriben igual que los normales.
- PDF cifrados, con el escritor de `pypdf` y RC4, que no necesita `cryptography`.
- Documentos Word, con `python-docx` y, para los controles de contenido, los cambios con seguimiento y las celdas combinadas, editando su árbol XML.
- Paquetes no válidos, con `zipfile`.

**Por qué.** El repo es público y no debe ganar binarios opacos; un documento generado dice en el propio test qué contiene, y no puede ser un documento real.

**Alternativa descartada.** Ficheros de ejemplo en `tests/fixtures/`: binarios que nadie puede revisar en un diff.

### 21. La versión de plantillas de las sesiones debe usar los adjuntos

**Decisión.** Al arrancar, `_check_session_prompts` comprueba, además de la memoria, que el `user.j2` de `SESSION_PROMPT_VERSION` usa la variable de los adjuntos cuando `ATTACHMENTS_MAX_FILES` es mayor que 0. Si no la usa, el servicio no arranca, con un error que nombra las dos variables.

**Por qué.** Es el fallo silencioso que ya se evita con la memoria. `SESSION_PROMPT_VERSION` es configurable: con una versión futura sin el bloque, el servicio aceptaría los documentos, los describiría en la respuesta y el modelo no los vería. Con los adjuntos desactivados no hay nada que comprobar. La consulta de variables del loader ya admite el `user.j2`, y el bloque está escrito en esa plantilla, sin `include` (decisión 13).

**Alternativas descartadas.**

- No comprobarlo: hoy solo la `v4` sirve para las sesiones, pero el fallo aparecería al añadir una versión, que es cuando menos se revisa.
- Exigirlo siempre: obligaría a llevar el bloque a una versión que se despliega con los adjuntos desactivados.
- Comprobarlo en cada turno: un error en producción en lugar de uno al arrancar.

### Contrato de las consultas al LLM de un turno con adjuntos

| | Estimación | Extracción de memoria |
|---|---|---|
| Entrada | System prompt de `estimation/v4` con la memoria vigente; historial; y el mensaje nuevo: bloque `<adjuntos>`, frase y `<transcripcion>` | Dos consultas con el system prompt de `project_memory/v1`: primero un mensaje sin el bloque, con la memoria anterior al turno y el texto del usuario; después, otro con el bloque `<adjuntos>`, esa misma memoria y el texto del usuario |
| Salida | Markdown con el formato exigido | JSON de `MemoryUpdate`, validado con Pydantic y fusionado por código: el del mensaje, completo; el de los adjuntos, solo como alta y al principio de cada lista |
| Modelo y parámetros | Sin cambios | Sin cambios |
| Reintentos y respaldo | Política de la pasarela, sin cambios | La misma |
| Caché | Sí; la clave cubre el bloque | Sí |
| Si falla | HTTP según la categoría; la sesión no cambia | El turno responde 200; la memoria no incorpora los hechos de la consulta que falla |
| Registro por llamada | `prompt_rendered`, `llm_call_*`, `estimation_completed` o `estimation_failed` | `prompt_rendered`, `llm_call_*`, `session_memory_extracted` o `session_memory_extraction_failed` |
| Antes de la primera | `session_attachments_extracted`, o `session_attachments_rejected` y ninguna consulta | |

Coste y latencia esperados: ver `proposal.md`, apartado LLM.

## Risks / Trade-offs

- **[Fichero hostil que agota CPU o memoria]** → Tamaño por fichero, páginas, tamaño descomprimido comprobado al leer, límites propios de `pypdf`, plazo comprobado dentro de cada página y por un vigilante mientras la biblioteca trabaja, dos extracciones a la vez y techo del cuerpo. Queda sin poder interrumpirse un tramo sin eventos de perfil (una llamada suelta a código nativo o un bucle de la biblioteca sin llamadas): 4,4 s y unos 160 MiB en el peor caso medido. Las revisiones de seguridad de los grupos 3 y 4 encontraron tres vías que el primer diseño no cubría (decisiones 8 y 9): puede haber otras, y los límites son de la biblioteca, no del sistema operativo. Sin límite de peticiones, quien alcance el servicio puede mantener ocupadas las dos extracciones; los turnos sin adjuntos siguen funcionando, más lentos. El límite duro es un proceso aparte (decisión 8).
- **[El vigilante encarece la extracción]** Un PDF legítimo, muy grande o con mucho dibujo vectorial, puede agotar el plazo que antes cumplía → El rechazo es explícito (`attachment_timeout`) y `ATTACHMENTS_TIMEOUT_S` es configurable. Con un proceso aparte, el vigilante sobraría.
- **[Los límites propios rechazan un PDF legítimo]** Una página con cientos de miles de trazos vectoriales, o texto convertido a curvas, supera los 300.000 elementos → El rechazo es explícito (`attachment_unreadable`), el registro lleva la clase del error, y esos documentos rara vez tienen texto extraíble. `ATTACHMENTS_MAX_UNCOMPRESSED_BYTES` es configurable; el límite de elementos, no.
- **[Prompt injection indirecta]** Un documento de un tercero puede traer instrucciones → Contenido escapado, bloque delimitado y reglas en el system prompt. En la memoria, además del saneado y los límites del cambio anterior, lo que sale de un documento solo se aplica como alta (decisión 16): no puede retirar ni sustituir lo que fijó el usuario, lo obedezca o no el modelo, la consulta del mensaje no lee nada de lo que aportan los adjuntos del turno y, con una lista llena, lo de un documento se descarta antes. Sin guardrails, un documento puede seguir sesgando la estimación de su propia sesión y añadir un hecho falso a un campo vacío de la memoria, visible en la respuesta, que vuelve como dato a los prompts de los turnos siguientes. Se comprueba con un caso de la evaluación real y con tests sin red en los que el modelo simulado obedece al documento.
- **[Extracción parcial que pasa por completa]** Páginas escaneadas, texto en imágenes, cuadros de texto, cabeceras, notas → `pages_without_text` y `chars` en la respuesta, y la lista de lo que no se lee en el README. Un documento del que no sale nada se rechaza.
- **[Orden de lectura de un PDF]** En documentos a varias columnas o con tablas complejas, el texto puede salir desordenado → Limitación conocida del modo de extracción; documentada.
- **[Texto con pocos caracteres por token]** El presupuesto cuenta caracteres. Un documento de cifras, o en chino o japonés, puede llevar una consulta por encima de 100.000 tokens → No falla: cuesta 5 veces más. `usage` y `cost_usd` lo muestran. Un presupuesto en tokens queda para cuando haga falta.
- **[Un adjunto grande llena la ventana]** Dos turnos de 55.000 caracteres ya obligan a descartar el más antiguo → Lo compensa la memoria si lee los adjuntos (decisión 16).
- **[Coste repetido]** El documento se envía en cada turno mientras siga en la ventana → Acotado por el presupuesto; cifras en la propuesta.
- **[Privacidad]** El texto de los documentos se envía al proveedor y queda en la memoria del proceso hasta que la sesión caduca → Aviso en el README. Los ficheros no se guardan, y ni su nombre ni su contenido se registran.
- **[El cuerpo se lee antes de comprobar la sesión]** Un turno a una sesión inexistente sube hasta 32 MiB antes del 404 → Orden del framework; el techo lo acota.
- **[Doble extracción en un doble envío]** Dos turnos simultáneos extraen los dos antes del 409 → Coste acotado por el limitador; evita que el 409 se adelante a la validación.
- **[Entidades copiadas a la memoria]** El modelo puede escribir `&amp;` en un valor de la memoria → Regla en el prompt de extracción. Es cosmético.
- **[Actualización de las bibliotecas]** Un cambio de nombre en los límites de `pypdf` haría fallar la extracción de todos los PDF → `uv.lock` fija la versión, y los tests con documentos hostiles fallan si un límite deja de aplicarse.
- **[`lxml` es una extensión nativa]** → Se instala con ruedas precompiladas para las plataformas habituales; `uv sync` lo comprueba.

## Migration Plan

- El cambio es aditivo: un campo opcional, un campo más en la respuesta y variables con valor por defecto. No hay datos que migrar.
- Despliegue: `uv sync` (instala `pypdf`, `python-docx` y `lxml`) y el arranque de siempre, con un solo worker.
- Desactivación sin desplegar: `ATTACHMENTS_MAX_FILES=0`.
- Rollback: revertir el merge. Las sesiones viven en la memoria del proceso y se pierden al reiniciar, así que no queda ningún historial con bloques de adjuntos.
