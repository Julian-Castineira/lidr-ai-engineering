"""Adjuntos de un turno de sesión: del fichero recibido al texto que entra en el prompt.

El módulo no conoce HTTP: recibe nombres y bytes y devuelve texto, o lanza un error de dominio
que el router traduce. El texto de un documento es un dato de un tercero: aquí se normaliza y se
acota, y quien compone el prompt lo escapa (`app/prompts/loader.py`).
"""

import contextlib
import io
import sys
import time
import unicodedata
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from types import FrameType
from typing import BinaryIO, Literal

import anyio
import anyio.to_thread
import docx
import pypdf
import structlog
from docx.oxml.ns import qn
from docx.oxml.xmlchemy import BaseOxmlElement

from app.config import Settings
from app.prompts.loader import escape_attachment_text, sanitize_filename
from app.schemas.session import AttachmentType, ExtractedAttachment

logger = structlog.get_logger(__name__)

# Turnos cuyos adjuntos se extraen a la vez. Lo fija el peor caso de memoria medido, unos
# 160 MiB por extracción, no la carga: por eso no es configurable.
MAX_CONCURRENT_EXTRACTIONS = 2

# Bibliotecas en cuyas funciones el vigilante puede lanzar la señal del plazo.
_WATCHED_PACKAGES = ("pypdf", "docx")

# Motivos por los que se rechaza un adjunto: el `type` del error 422 que recibe el cliente.
RejectionReason = Literal[
    "too_many_attachments",
    "attachment_empty",
    "attachment_too_large",
    "attachment_unsupported_type",
    "attachment_encrypted",
    "attachment_too_many_pages",
    "attachment_package_too_large",
    "attachment_unreadable",
    "attachment_no_text",
    "attachments_too_long",
    "attachment_timeout",
]

# Firma de un PDF y tramo inicial del fichero en el que puede aparecer: la norma admite bytes
# antes de la cabecera, y los lectores la buscan en los primeros 1.024.
PDF_SIGNATURE = b"%PDF-"
SIGNATURE_WINDOW_BYTES = 1024
# Firma de un ZIP, que es lo que es un .docx. Un .docx protegido con contraseña no la tiene: es
# un contenedor OLE2.
ZIP_SIGNATURE = b"PK\x03\x04"

# Elementos (operadores y operandos) que pypdf analiza como mucho en un flujo de contenido. De
# fábrica son 2.000.000, pensados para no rechazar ningún PDF real: con 300.000, la peor página
# medida cuesta 2,1 s y 73 MiB. Una página de texto densa tiene miles; una con diagramas
# vectoriales, decenas de miles.
PDF_MAX_STREAM_PARSE_UNITS = 300_000
# Filtros de descompresión de pypdf cuya salida se acota con el máximo descomprimido.
_PDF_OUTPUT_LIMITS = (
    "zlib_maximum_output_length",
    "lzw_maximum_output_length",
    "run_length_maximum_output_length",
    "ascii85_maximum_output_length",
    "brotli_maximum_output_length",
    "array_based_stream_maximum_output_length",
)

# Bytes que se piden de una entrada del paquete de un documento Word en cada lectura: es también
# lo máximo que se descomprime de una vez.
PACKAGE_CHUNK_BYTES = 64 * 1024
# Métodos de compresión de un paquete que se leen: los que `zipfile` descomprime por tramos con
# la salida acotada. Un documento Word usa el primero o ninguno.
_PACKAGE_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})

# Etiquetas de un documento Word (WordprocessingML) que intervienen en su texto.
_W_PARAGRAPH, _W_TABLE, _W_ROW, _W_CELL = qn("w:p"), qn("w:tbl"), qn("w:tr"), qn("w:tc")
_W_TEXT = qn("w:t")
_W_INLINE_TEXT = {
    qn("w:tab"): "\t",
    qn("w:ptab"): "\t",
    qn("w:br"): "\n",
    qn("w:cr"): "\n",
    qn("w:noBreakHyphen"): "-",
}
# Envoltorios que no son contenido: los controles de contenido, el marcado a medida y las
# inserciones y destinos de movimiento con seguimiento de cambios, cuando envuelven bloques.
_W_TRANSPARENT = frozenset(
    {
        qn("w:sdt"),
        qn("w:sdtContent"),
        qn("w:customXml"),
        qn("w:smartTag"),
        qn("w:ins"),
        qn("w:moveTo"),
    }
)
# Subárboles cuyo texto no forma parte del documento: lo borrado y lo movido a otro sitio con
# seguimiento de cambios, los dibujos y cuadros de texto (con su copia de compatibilidad) y las
# propiedades.
_W_SKIPPED = frozenset(
    {
        qn("w:del"),
        qn("w:moveFrom"),
        qn("w:drawing"),
        qn("w:pict"),
        qn("w:object"),
        "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent",
        qn("w:rPr"),
        qn("w:pPr"),
    }
)

_EXTENSIONS: dict[str, AttachmentType] = {".pdf": "pdf", ".docx": "docx"}
# Caracteres de las categorías C* que la normalización conserva.
_KEPT_CONTROLS = frozenset("\n\t")


class AttachmentError(Exception):
    """Un adjunto no se puede usar: el router lo traduce a un 422.

    Lleva el motivo, la posición del adjunto entre los del turno (la pone el extractor), el
    límite superado cuando lo hay y, si el fichero no se pudo leer, el nombre de la clase del
    error de la biblioteca. Nunca su mensaje, que cita valores del documento.
    """

    def __init__(
        self,
        reason: RejectionReason,
        *,
        index: int | None = None,
        limit: float | None = None,
        cause: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason: RejectionReason = reason
        self.index = index
        self.limit = limit
        self.cause = cause

    def at(self, index: int) -> "AttachmentError":
        """El mismo rechazo, referido al adjunto de esa posición."""
        return AttachmentError(self.reason, index=index, limit=self.limit, cause=self.cause)


class UnsupportedCompressionError(Exception):
    """Una entrada del paquete usa un método de compresión que no se lee."""


class _DeadlineExceeded(BaseException):
    """Señal interna: la extracción ha agotado su plazo.

    Hereda de `BaseException` porque pypdf captura `Exception` al extraer un formulario interno
    y solo lo anota como aviso: una excepción ordinaria se perdería ahí, igual que les ocurriría
    a `KeyboardInterrupt` o a `asyncio.CancelledError` si lo fuesen. El extractor la convierte
    en un `AttachmentError` y nunca sale de este módulo.
    """


@dataclass(frozen=True)
class ExtractedText:
    """Texto normalizado de un documento. Las páginas solo existen en un PDF."""

    # Fuera del repr: el texto de un documento no debe acabar en un registro ni en una traza.
    text: str = field(repr=False)
    pages: int | None = None
    pages_without_text: int | None = None


@dataclass(frozen=True)
class AttachmentFile:
    """Un fichero recibido en un turno: lo que el extractor necesita de la subida.

    `size` es el tamaño que anuncia quien lo recibió; `stream` se lee dentro del hilo de
    extracción, desde el principio.
    """

    filename: str
    size: int
    stream: BinaryIO = field(repr=False)


def _no_deadline() -> None:
    """Comprobación del plazo de quien extrae sin plazo."""


@contextlib.contextmanager
def _deadline_watchdog(real_limit: float) -> Iterator[None]:
    """Vigila el plazo del hilo actual mientras una biblioteca de extracción trabaja.

    Las comprobaciones cooperativas solo existen donde la biblioteca llama a nuestro código, y
    pypdf prepara todas las fuentes de una página antes de su primer operador: un PDF de 250 KiB
    ocupó el hilo más de tres minutos con dos comprobaciones. Con `sys.setprofile`, que solo
    afecta a este hilo, el vigilante compara el tiempo real (`time.monotonic`) con `real_limit`
    en cada evento de perfil: cada llamada a una función y cada retorno, también los de las
    funciones escritas en C.

    Mide tiempo y no cuenta eventos, porque un evento no dura lo mismo que otro: un bucle de la
    biblioteca que no llama a ninguna función (el predictor TIFF de un flujo, byte a byte) puede
    durar segundos entre dos eventos, y contar eventos dejaba pasar decenas de esos bucles. Ese
    bucle no se puede interrumpir: el corte llega cuando termina, así que el exceso sobre el
    plazo es, como mucho, lo que dure un tramo sin llamadas.

    La señal solo se lanza al entrar en una función de las bibliotecas vigiladas: nunca dentro
    de la maquinaria de Python (importaciones, `logging`), donde podría dejar un candado sin
    soltar. Al salir se restaura la función de perfil que tuviera el hilo.
    """
    monotonic = time.monotonic
    expired = False

    def on_event(frame: FrameType, event: str, _arg: object) -> None:
        nonlocal expired
        if not expired:
            if monotonic() <= real_limit:
                return
            expired = True
        if event != "call":
            return
        package = str(frame.f_globals.get("__name__", "")).partition(".")[0]
        if package in _WATCHED_PACKAGES:
            raise _DeadlineExceeded

    previous = sys.getprofile()
    sys.setprofile(on_event)
    try:
        yield
    finally:
        # También tras lanzar la señal: Python retira entonces la función de perfil, sin
        # devolver la anterior.
        sys.setprofile(previous)


def type_from_extension(filename: str) -> AttachmentType | None:
    """Formato que anuncia el nombre del fichero, sin distinguir mayúsculas, o `None`."""
    lowered = filename.lower()
    for extension, kind in _EXTENSIONS.items():
        if lowered.endswith(extension):
            return kind
    return None


def has_signature(kind: AttachmentType, head: bytes) -> bool:
    """Indica si el principio del fichero tiene la firma del formato."""
    if kind == "pdf":
        return PDF_SIGNATURE in head[:SIGNATURE_WINDOW_BYTES]
    return head.startswith(ZIP_SIGNATURE)


def detect_type(filename: str, head: bytes) -> AttachmentType | None:
    """Formato de un fichero, o `None` si no se admite.

    Exige las dos cosas: la extensión, que dice qué cree el usuario que envía, y la firma, que
    dice qué es. El `Content-Type` que declara el cliente no interviene.
    """
    kind = type_from_extension(filename)
    return kind if kind is not None and has_signature(kind, head) else None


def normalize_text(text: str) -> str:
    """Texto extraído de un documento, listo para contarlo y usarlo. Es idempotente.

    Saltos de línea uniformes, sin caracteres de control ni de formato invisibles (salvo el
    salto de línea y el tabulador), sin espacios al final de cada línea, con las líneas en
    blanco consecutivas reducidas a una y sin espacios en los extremos. No resume ni corta.
    """
    unified = "\n".join(text.splitlines())
    # Se decide por cada carácter distinto, no por cada carácter: el texto puede ser largo.
    removed = {
        ord(char): None
        for char in set(unified)
        if char not in _KEPT_CONTROLS and unicodedata.category(char).startswith("C")
    }
    if removed:
        unified = unified.translate(removed)
    lines: list[str] = []
    for line in unified.split("\n"):
        stripped = line.rstrip()
        if stripped or (lines and lines[-1]):
            lines.append(stripped)
    return "\n".join(lines).strip()


def pdf_limits(max_uncompressed_bytes: int) -> dict[str, int | None]:
    """Límites de pypdf con los que se analiza un adjunto, más estrictos que los de fábrica.

    Los de fábrica dejan que un PDF de pocos KiB ocupe decenas de segundos y cientos de MiB.
    `jbig2dec_binary` nulo impide que pypdf ejecute un programa externo.
    """
    limits: dict[str, int | None] = {
        "stream_parsing_work_maximum_count": PDF_MAX_STREAM_PARSE_UNITS,
        "jbig2dec_binary": None,
    }
    limits.update(dict.fromkeys(_PDF_OUTPUT_LIMITS, max_uncompressed_bytes))
    return limits


def extract_pdf(
    data: bytes,
    *,
    max_pages: int,
    max_uncompressed_bytes: int,
    check_deadline: Callable[[], None] = _no_deadline,
) -> ExtractedText:
    """Texto de todas las páginas de un PDF, en orden y separadas por una línea en blanco.

    Lanza `AttachmentError` si está cifrado (aunque se abra sin contraseña), si tiene más
    páginas que el máximo, si no se puede leer o supera los límites de análisis, o si no da
    texto. `check_deadline` se llama antes y después de cada página y antes de cada operador de
    su contenido, también dentro de los formularios internos: es lo que permite cortar una
    página que no termina.
    """

    def before_operator(_operator: object, _operands: object, _cm: object, _tm: object) -> None:
        check_deadline()

    texts: list[str] = []
    pages = 0
    try:
        # El cambio de límites solo vale dentro de este bloque y en el contexto de esta llamada.
        # (el primer argumento es una configuración completa de partida: no se usa).
        with pypdf.apply_configuration(None, **pdf_limits(max_uncompressed_bytes)):
            reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
            if reader.is_encrypted:
                raise AttachmentError("attachment_encrypted")
            pages = len(reader.pages)
            if pages > max_pages:
                raise AttachmentError("attachment_too_many_pages", limit=max_pages)
            for page in reader.pages:
                check_deadline()
                text = normalize_text(page.extract_text(visitor_operand_before=before_operator))
                if text:
                    texts.append(text)
                check_deadline()
    except AttachmentError:
        raise
    except Exception as exc:
        # Todo error de la biblioteca, incluido el de sus límites. `from None`: su mensaje cita
        # valores del documento y no debe viajar con el rechazo.
        raise AttachmentError("attachment_unreadable", cause=type(exc).__name__) from None
    if not texts:
        raise AttachmentError("attachment_no_text")
    return ExtractedText(
        text="\n\n".join(texts), pages=pages, pages_without_text=pages - len(texts)
    )


def extract_docx(
    data: bytes,
    *,
    max_uncompressed_bytes: int,
    check_deadline: Callable[[], None] = _no_deadline,
) -> ExtractedText:
    """Texto del cuerpo de un documento Word: párrafos y tablas, en el orden del documento.

    Lanza `AttachmentError` si el paquete declara más contenido descomprimido que el máximo (se
    comprueba antes de descomprimir nada), si no es un documento Word válido o si no da texto.
    `check_deadline` se llama en cada tramo leído del paquete y en cada bloque del cuerpo.

    python-docx abre el paquete y analiza el XML sin resolver entidades, pero el texto no sale
    de su API de lectura, que pierde sin avisar el de los controles de contenido y el de las
    inserciones con seguimiento de cambios: se recorre el árbol del cuerpo.
    """
    try:
        package = _verified_package(data, max_uncompressed_bytes, check_deadline)
        document = docx.Document(package)
        lines = list(_block_lines(document.element.body, check_deadline))
    except AttachmentError:
        raise
    except Exception as exc:
        raise AttachmentError("attachment_unreadable", cause=type(exc).__name__) from None
    text = normalize_text("\n".join(lines))
    if not text:
        raise AttachmentError("attachment_no_text")
    return ExtractedText(text=text)


def _verified_package(
    data: bytes, max_uncompressed_bytes: int, check_deadline: Callable[[], None]
) -> io.BytesIO:
    """Copia sin comprimir del paquete, con lo que de verdad se ha leído de cada entrada.

    El tamaño que declara una entrada lo escribe quien crea el fichero. `zipfile` no entrega más
    bytes de los declarados, pero `ZipFile.read`, que es como lee python-docx, descomprime antes
    la entrada entera, hasta 2 GiB, y recorta después: un `.docx` de 334 KiB que declaraba menos
    de 1 MiB ocupó 602 MiB. Leída por tramos, cada descompresión está acotada y el total no pasa
    de lo declarado, que ya se ha comparado con el máximo; python-docx abre después esta copia,
    donde no queda nada por descomprimir.
    """
    verified = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as package,
        zipfile.ZipFile(verified, "w", zipfile.ZIP_STORED) as copy,
    ):
        entries = package.infolist()
        if sum(entry.file_size for entry in entries) > max_uncompressed_bytes:
            raise AttachmentError("attachment_package_too_large", limit=max_uncompressed_bytes)
        total = 0
        # De dos entradas con el mismo nombre vale la última, como en `ZipFile.read`.
        for entry in {entry.filename: entry for entry in entries}.values():
            if entry.is_dir():
                continue
            if entry.compress_type not in _PACKAGE_COMPRESSIONS:
                raise UnsupportedCompressionError
            with package.open(entry) as source, copy.open(entry.filename, "w") as target:
                while chunk := source.read(PACKAGE_CHUNK_BYTES):
                    check_deadline()
                    # No debería ocurrir: es la garantía de `zipfile`, comprobada por si cambia.
                    total += len(chunk)
                    if total > max_uncompressed_bytes:
                        raise AttachmentError(
                            "attachment_package_too_large", limit=max_uncompressed_bytes
                        )
                    target.write(chunk)
    verified.seek(0)
    return verified


def _children(container: BaseOxmlElement) -> Iterator[BaseOxmlElement]:
    """Hijos de un contenedor de un documento Word, entrando en los envoltorios y sin lo que
    no forma parte del texto."""
    for child in container.iterchildren():
        if child.tag in _W_SKIPPED:
            continue
        if child.tag in _W_TRANSPARENT:
            yield from _children(child)
        else:
            yield child


def _block_lines(container: BaseOxmlElement, check_deadline: Callable[[], None]) -> Iterator[str]:
    """Líneas de un contenedor de bloques: el cuerpo, o el contenido de un control."""
    for block in _children(container):
        check_deadline()
        if block.tag == _W_PARAGRAPH:
            yield _paragraph_text(block)
        elif block.tag == _W_TABLE:
            yield from _table_lines(block, check_deadline)


def _table_lines(table: BaseOxmlElement, check_deadline: Callable[[], None]) -> Iterator[str]:
    """Una línea por fila, con las celdas separadas por ` | `.

    Una celda combinada es un solo elemento, así que cuenta una vez. Las tablas que contiene
    una fila se escriben después de ella.
    """
    for row in _children(table):
        if row.tag != _W_ROW:
            continue
        check_deadline()
        cells: list[str] = []
        nested: list[str] = []
        for cell in _children(row):
            if cell.tag != _W_CELL:
                continue
            paragraphs: list[str] = []
            for block in _children(cell):
                if block.tag == _W_PARAGRAPH:
                    paragraphs.append(_paragraph_text(block).strip())
                elif block.tag == _W_TABLE:
                    nested.extend(_table_lines(block, check_deadline))
            cells.append(" ".join(text for text in paragraphs if text))
        if any(cells):
            yield " | ".join(cells)
        yield from nested


def _paragraph_text(paragraph: BaseOxmlElement) -> str:
    """Texto de un párrafo, con sus tabuladores y saltos de línea.

    Incluye el de los hipervínculos, los controles de contenido y las inserciones con
    seguimiento de cambios, que están a cualquier profundidad dentro del párrafo.
    """
    parts: list[str] = []

    def walk(node: BaseOxmlElement) -> None:
        for child in node.iterchildren():
            if child.tag in _W_SKIPPED:
                continue
            if child.tag == _W_TEXT:
                parts.append(child.text or "")
            elif child.tag in _W_INLINE_TEXT:
                parts.append(_W_INLINE_TEXT[child.tag])
            else:
                walk(child)

    walk(paragraph)
    return "".join(parts)


class AttachmentExtractor:
    """Valida y extrae los adjuntos de un turno, en un hilo y con un máximo de turnos a la vez.

    Un turno devuelve el primer rechazo, en este orden: número de ficheros; por cada fichero,
    vacío, tamaño y extensión, sin leer ningún byte ni esperar turno; y ya en el hilo, la firma
    de todos y la extracción de cada uno, con el presupuesto de texto y el plazo.

    El plazo es de todo el turno y empieza cuando el hilo empieza a trabajar: no cuenta la
    espera de un hueco. Lo miden el reloj inyectado, en las comprobaciones cooperativas, y el
    reloj real, en el vigilante; en producción son el mismo.
    """

    def __init__(
        self,
        *,
        max_files: int,
        max_file_bytes: int,
        max_pages: int,
        max_uncompressed_bytes: int,
        max_chars: int,
        timeout_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes
        self.max_pages = max_pages
        self.max_uncompressed_bytes = max_uncompressed_bytes
        self.max_chars = max_chars
        self.timeout_s = timeout_s
        self._clock = clock
        # Propio: no comparte capacidad con el limitador por defecto de anyio, que usan las
        # dependencias síncronas, y libera el hueco cuando el hilo termina de verdad.
        self.limiter = anyio.CapacityLimiter(MAX_CONCURRENT_EXTRACTIONS)

    @classmethod
    def from_settings(
        cls, settings: Settings, *, clock: Callable[[], float] = time.monotonic
    ) -> "AttachmentExtractor":
        """Extractor con los límites de la configuración. El presupuesto de texto es el del
        mensaje del turno, que comparte con sus adjuntos."""
        return cls(
            max_files=settings.attachments_max_files,
            max_file_bytes=settings.attachments_max_file_bytes,
            max_pages=settings.attachments_max_pages,
            max_uncompressed_bytes=settings.attachments_max_uncompressed_bytes,
            max_chars=settings.estimation_max_transcription_chars,
            timeout_s=settings.attachments_timeout_s,
            clock=clock,
        )

    async def extract(
        self, files: Sequence[AttachmentFile], *, transcript_chars: int
    ) -> tuple[ExtractedAttachment, ...]:
        """Adjuntos del turno, extraídos y en su orden, o `AttachmentError` con el primer rechazo.

        `transcript_chars` es lo que ocupa el mensaje del usuario, que comparte presupuesto con
        el texto de los adjuntos. Un turno sin ficheros no espera ni registra nada.
        """
        if not files:
            return ()
        self._check_before_reading(files)
        extracted, size, duration_ms = await anyio.to_thread.run_sync(
            self._extract_all, tuple(files), transcript_chars, limiter=self.limiter
        )
        logger.info(
            "session_attachments_extracted",
            files=len(extracted),
            types=[attachment.type for attachment in extracted],
            bytes=size,
            pages=sum(attachment.pages or 0 for attachment in extracted),
            chars=sum(attachment.chars for attachment in extracted),
            duration_ms=duration_ms,
        )
        return extracted

    def _check_before_reading(self, files: Sequence[AttachmentFile]) -> None:
        """Lo que se sabe de un fichero sin leerlo: cuántos hay, cuánto ocupa y cómo se llama."""
        if len(files) > self.max_files:
            raise AttachmentError("too_many_attachments", limit=self.max_files)
        for index, file in enumerate(files):
            if file.size <= 0:
                raise AttachmentError("attachment_empty", index=index)
            if file.size > self.max_file_bytes:
                raise AttachmentError(
                    "attachment_too_large", index=index, limit=self.max_file_bytes
                )
            if type_from_extension(file.filename) is None:
                raise AttachmentError("attachment_unsupported_type", index=index)

    def _extract_all(
        self, files: tuple[AttachmentFile, ...], transcript_chars: int
    ) -> tuple[tuple[ExtractedAttachment, ...], int, float]:
        """Trabajo del hilo: adjuntos extraídos, bytes leídos y milisegundos empleados."""
        started = self._clock()
        limit = started + self.timeout_s
        real_limit = time.monotonic() + self.timeout_s

        def check_deadline() -> None:
            if self._clock() > limit:
                raise _DeadlineExceeded

        # La firma de todos antes de extraer ninguno: un fichero que no es lo que dice su
        # nombre se rechaza sin haber pagado la extracción de los anteriores.
        kinds: list[AttachmentType] = []
        for index, file in enumerate(files):
            file.stream.seek(0)
            kind = detect_type(file.filename, file.stream.read(SIGNATURE_WINDOW_BYTES))
            if kind is None:
                raise AttachmentError("attachment_unsupported_type", index=index)
            kinds.append(kind)

        extracted: list[ExtractedAttachment] = []
        size = 0
        used = transcript_chars
        for index, (file, kind) in enumerate(zip(files, kinds, strict=True)):
            try:
                check_deadline()
                file.stream.seek(0)
                # Un byte más que el máximo: basta para saber que la subida anunció de menos.
                data = file.stream.read(self.max_file_bytes + 1)
                if len(data) > self.max_file_bytes:
                    raise AttachmentError("attachment_too_large", limit=self.max_file_bytes)
                size += len(data)
                with _deadline_watchdog(real_limit):
                    text = self._extract_one(kind, data, check_deadline)
                # Los bytes del fichero se sueltan antes de leer el siguiente.
                del data
                chars = len(escape_attachment_text(text.text))
                used += chars
                if used > self.max_chars:
                    raise AttachmentError("attachments_too_long", limit=self.max_chars)
                check_deadline()
            except _DeadlineExceeded:
                # `from None`: la señal no sale del módulo ni como causa del rechazo.
                raise AttachmentError(
                    "attachment_timeout", index=index, limit=self.timeout_s
                ) from None
            except AttachmentError as exc:
                raise exc.at(index) from None
            extracted.append(
                ExtractedAttachment(
                    filename=sanitize_filename(file.filename),
                    type=kind,
                    pages=text.pages,
                    pages_without_text=text.pages_without_text,
                    text=text.text,
                    chars=chars,
                )
            )
        duration_ms = round((self._clock() - started) * 1000, 1)
        return tuple(extracted), size, duration_ms

    def _extract_one(
        self, kind: AttachmentType, data: bytes, check_deadline: Callable[[], None]
    ) -> ExtractedText:
        if kind == "pdf":
            return extract_pdf(
                data,
                max_pages=self.max_pages,
                max_uncompressed_bytes=self.max_uncompressed_bytes,
                check_deadline=check_deadline,
            )
        return extract_docx(
            data,
            max_uncompressed_bytes=self.max_uncompressed_bytes,
            check_deadline=check_deadline,
        )
