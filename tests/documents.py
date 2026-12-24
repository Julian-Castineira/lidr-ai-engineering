"""Documentos de prueba generados en memoria, todos con datos ficticios.

El repositorio no guarda ficheros binarios: cada test construye el documento que necesita y dice
qué contiene. Los PDF se escriben a mano, como bytes, para que los datos de entrada no dependan
de la biblioteca que se prueba y para escribir los casos hostiles igual que los normales.
"""

import io
import random
import struct
import zipfile
import zlib
from collections.abc import Mapping, Sequence

from docx import Document
from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from pypdf import PdfReader, PdfWriter

MIB = 1024 * 1024
PDF_HEADER = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
ZIP_SIGNATURE = b"PK\x03\x04"
WORD_NAMESPACE = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

# Un bloque de un documento Word de prueba: un párrafo, o una tabla como lista de filas.
WordBlock = str | Sequence[Sequence[str]]


def sample_text(length: int) -> str:
    """Texto ficticio de `length` caracteres exactos, en líneas, que la normalización no cambia."""
    lines: list[str] = []
    size = 0
    index = 0
    while size < length + 1:
        lines.append(f"Partida {index:05d} del alcance ficticio: 40 h de desarrollo.")
        size += len(lines[-1]) + 1
        index += 1
    text = "\n".join(lines)[:length]
    # El corte no puede dejar un final que la normalización recortaría.
    return text[:-1] + "." if text[-1].isspace() else text


# --- PDF ---------------------------------------------------------------------------------------


def _literal(text: str) -> bytes:
    """Cadena de un flujo de contenido, en WinAnsiEncoding y con sus caracteres escapados."""
    raw = text.encode("cp1252")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def page_content(text: str) -> bytes:
    """Flujo de contenido de una página con el texto dado, una operación por línea.

    Un texto vacío da una página en blanco.
    """
    if not text:
        return b""
    parts = [b"BT", b"/F1 12 Tf", b"72 760 Td", b"14 TL"]
    parts.extend(b"(" + _literal(line) + b") Tj T*" for line in text.split("\n"))
    parts.append(b"ET")
    return b"\n".join(parts)


def text_operations(count: int) -> bytes:
    """Flujo de contenido con `count` operaciones de texto (dos elementos cada una)."""
    return b"BT /F1 12 Tf " + b"(a) Tj " * count + b"ET"


def build_pdf(
    contents: Sequence[bytes],
    *,
    form: bytes | None = None,
    compress: bool = False,
    pad_to: int | None = None,
    to_unicode: Mapping[int, str] | None = None,
    fonts: int = 1,
) -> bytes:
    """PDF con una página por flujo de contenido, escrito objeto a objeto.

    `form` añade un formulario interno (`/Fm1`) disponible en todas las páginas. `pad_to`
    rellena el fichero con un objeto sin usar hasta ese tamaño exacto, en bytes. `to_unicode`
    asigna a códigos de la fuente un carácter Unicode cualquiera, para escribir los que
    WinAnsiEncoding no tiene (un espacio de anchura cero, por ejemplo). `fonts` declara en cada
    página ese número de fuentes (`/F1`, `/F2`...), todas con la misma definición.
    """

    def write(padding: int) -> bytes:
        return _write_pdf(
            contents,
            form=form,
            compress=compress,
            padding=padding,
            to_unicode=to_unicode,
            fonts=fonts,
        )

    if pad_to is None:
        return write(0)
    padding = 0
    for _ in range(6):
        size = len(write(padding))
        if size == pad_to:
            break
        padding = max(1, padding + pad_to - size)
    data = write(padding)
    if len(data) != pad_to:
        raise ValueError(f"No se puede rellenar el PDF hasta {pad_to} bytes exactos.")
    return data


def _to_unicode_cmap(mapping: Mapping[int, str]) -> bytes:
    """CMap `ToUnicode` mínimo, para códigos de un byte o, si alguno no cabe, de dos."""
    digits = 2 if max(mapping) <= 0xFF else 4
    entries = "\n".join(
        f"<{code:0{digits}X}> <{char.encode('utf-16-be').hex().upper()}>"
        for code, char in sorted(mapping.items())
    )
    return (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        "/CMapName /Prueba def\n/CMapType 2 def\n"
        f"1 begincodespacerange\n<{'0' * digits}> <{'F' * digits}>\nendcodespacerange\n"
        f"{len(mapping)} beginbfchar\n{entries}\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
    ).encode("ascii")


def _write_pdf(
    contents: Sequence[bytes],
    *,
    form: bytes | None,
    compress: bool,
    padding: int,
    to_unicode: Mapping[int, str] | None,
    fonts: int,
) -> bytes:
    # Objetos: 1 catálogo, 2 páginas, 3 fuente, 4 formulario, 5 relleno, 6 CMap de la fuente y,
    # desde el 7, una página y su flujo por cada contenido.
    first = 7
    font = b"<< /Font << /F1 3 0 R >> >>"

    def stream(data: bytes, extra: bytes = b"", *, deflate: bool = compress) -> bytes:
        if deflate:
            data = zlib.compress(data)
            extra += b" /Filter /FlateDecode"
        length = str(len(data)).encode()
        return b"<< /Length " + length + extra + b" >>\nstream\n" + data + b"\nendstream"

    kids = " ".join(f"{first + 2 * index} 0 R" for index in range(len(contents)))
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{kids}] /Count {len(contents)} >>".encode(),
        3: (
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding"
            + (b" /ToUnicode 6 0 R" if to_unicode else b"")
            + b" >>"
        ),
    }
    if to_unicode:
        objects[6] = stream(_to_unicode_cmap(to_unicode), deflate=False)
    names = " ".join(f"/F{number} 3 0 R" for number in range(1, fonts + 1))
    resources = f"<< /Font << {names} >>".encode()
    if form is not None:
        objects[4] = stream(
            form,
            b" /Type /XObject /Subtype /Form /BBox [0 0 595 842] /Resources " + font,
        )
        resources += b" /XObject << /Fm1 4 0 R >>"
    resources += b" >>"
    if padding:
        objects[5] = stream(b"0" * padding, deflate=False)
    for index, content in enumerate(contents):
        page, body = first + 2 * index, first + 2 * index + 1
        objects[page] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources "
            + resources
            + f" /Contents {body} 0 R >>".encode()
        )
        objects[body] = stream(content)

    return _write_objects(objects)


def _write_objects(objects: Mapping[int, bytes]) -> bytes:
    """Fichero PDF con esos objetos, su tabla de referencias y el catálogo en el objeto 1."""
    out = io.BytesIO()
    out.write(PDF_HEADER)
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = out.tell()
        out.write(f"{number} 0 obj\n".encode() + objects[number] + b"\nendobj\n")
    xref = out.tell()
    size = max(objects) + 1
    out.write(f"xref\n0 {size}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for number in range(1, size):
        entry = f"{offsets[number]:010d} 00000 n \n" if number in offsets else None
        out.write(entry.encode() if entry else b"0000000000 65535 f \n")
    out.write(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def _deflated_stream(data: bytes, extra: bytes = b"") -> bytes:
    """Objeto de flujo comprimido con zlib, con esas entradas de más en su diccionario."""
    packed = zlib.compress(data, 9)
    head = b"<< /Length " + str(len(packed)).encode() + extra + b" /Filter /FlateDecode >>"
    return head + b"\nstream\n" + packed + b"\nendstream"


def _one_page(resources: bytes, content: bytes) -> dict[int, bytes]:
    """Objetos de un PDF de una página: 1 catálogo, 2 páginas, 3 página y 4 su contenido."""
    return {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        3: (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << "
            + resources
            + b" >> /Contents 4 0 R >>"
        ),
        4: _deflated_stream(content),
    }


_HELVETICA = b"/Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding"


def text_pdf(*pages: str, compress: bool = True, pad_to: int | None = None) -> bytes:
    """PDF con una página por texto; un texto vacío es una página en blanco."""
    return build_pdf([page_content(page) for page in pages], compress=compress, pad_to=pad_to)


def pdf_with_text_operations(count: int) -> bytes:
    """PDF de una página con `count` operaciones de texto: `2 * count` elementos."""
    return build_pdf([text_operations(count)], compress=True)


def pdf_expanding_to(size: int) -> bytes:
    """PDF pequeño con una página cuyo contenido ocupa `size` bytes al descomprimirlo."""
    prefix, suffix = b"BT /F1 12 Tf (", b") Tj ET"
    return build_pdf([prefix + b"a" * (size - len(prefix) - len(suffix)) + suffix], compress=True)


def pdf_repeating_form(invocations: int, operations: int) -> bytes:
    """PDF de una página que invoca `invocations` veces un formulario de `operations`
    operaciones de texto: un fichero de pocos KiB que cuesta el producto de las dos."""
    return build_pdf([b"/Fm1 Do " * invocations], form=text_operations(operations), compress=True)


def pdf_with_shared_font_map(fonts: int, entries: int) -> bytes:
    """PDF de una página que declara `fonts` fuentes, todas con una tabla `ToUnicode` de
    `entries` correspondencias.

    La biblioteca prepara todas las fuentes de una página antes de leer su primer operador: el
    trabajo es el producto de las dos cifras, y el fichero solo lleva la tabla una vez. La
    fuente es simple, de códigos de un byte: la tabla no cambia el texto de la página, solo
    hay que analizarla.
    """
    mapping = {code: chr(0x4E00 + code % 20_000) for code in range(entries)}
    return build_pdf([page_content("Hola")], compress=True, to_unicode=mapping, fonts=fonts)


def pdf_with_predicted_font_maps(fonts: int, size: int) -> bytes:
    """PDF de una página con `fonts` fuentes, cada una con su propia tabla `ToUnicode` de
    `size` bytes comprimida con el predictor TIFF.

    Para deshacer ese predictor, la biblioteca recorre el flujo byte a byte en un bucle que no
    llama a ninguna función: el trabajo es el producto de las dos cifras, y mientras dura cada
    bucle no hay nada que observe el paso del tiempo. Las tablas son ceros: no cambian el texto
    de la página.
    """
    first = 10
    names = b" ".join(b"/F%d %d 0 R" % (index + 1, first + 2 * index) for index in range(fonts))
    objects = _one_page(b"/Font << " + names + b" >>", page_content("Hola"))
    for index in range(fonts):
        font, table = first + 2 * index, first + 2 * index + 1
        objects[font] = b"<< " + _HELVETICA + b" /ToUnicode %d 0 R >>" % table
        # El número distingue cada tabla de las demás: ninguna sale de una copia ya leída.
        objects[table] = _deflated_stream(
            (b"%d " % index).ljust(size, b"\x00"), b" /DecodeParms << /Predictor 2 /Columns 1 >>"
        )
    return _write_objects(objects)


def pdf_with_large_forms(forms: int, size: int) -> bytes:
    """PDF de una página que invoca `forms` formularios distintos, cada uno de `size` bytes
    una vez descomprimido.

    Cada formulario escribe su número y lleva una imagen en línea que ocupa el resto: la
    biblioteca la salta de una vez, así que el fichero cuesta poco tiempo y, si los flujos
    descomprimidos se quedasen en memoria, la suma de todos.
    """
    first = 10
    names = b" ".join(b"/Fm%d %d 0 R" % (index, first + index) for index in range(forms))
    invocations = b" ".join(b"/Fm%d Do" % index for index in range(forms))
    objects = _one_page(
        b"/Font << /F1 5 0 R >> /XObject << " + names + b" >>",
        page_content("Hola") + b" " + invocations,
    )
    objects[5] = b"<< " + _HELVETICA + b" >>"
    for index in range(forms):
        text = page_content(f"Formulario {index}") + b"\n"
        image_head, image_tail = b"BI /W 1 /H 1 /BPC 8 /CS /G ID ", b" EI\n"
        filler = size - len(text) - len(image_head) - len(image_tail)
        objects[first + index] = _deflated_stream(
            text + image_head + b"a" * filler + image_tail,
            b" /Type /XObject /Subtype /Form /BBox [0 0 595 842]"
            b" /Resources << /Font << /F1 5 0 R >> >>",
        )
    return _write_objects(objects)


def pdf_with_form(text: str, invocations: int = 1) -> bytes:
    """PDF de una página cuyo texto está dentro de un formulario interno."""
    return build_pdf([b"/Fm1 Do " * invocations], form=page_content(text), compress=True)


def encrypted_pdf(*, user_password: str, owner_password: str, text: str = "Texto") -> bytes:
    """PDF cifrado con RC4, que no necesita la biblioteca `cryptography`.

    Con `user_password` vacía, el documento se abre sin contraseña y solo restringe permisos.
    """
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(text_pdf(text))))
    writer.encrypt(user_password=user_password, owner_password=owner_password, algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_with_open_password() -> bytes:
    return encrypted_pdf(user_password="abrir-ficticia", owner_password="duenio-ficticia")


def pdf_with_permissions_password() -> bytes:
    return encrypted_pdf(user_password="", owner_password="duenio-ficticia")


def signature_with_random_bytes(signature: bytes, size: int = 4096, seed: int = 7) -> bytes:
    """La firma de un formato seguida de bytes que no forman un fichero de ese formato."""
    return signature + random.Random(seed).randbytes(size - len(signature))


def damaged_pdf(size: int = 4096) -> bytes:
    return signature_with_random_bytes(PDF_HEADER, size)


# --- Word --------------------------------------------------------------------------------------


def new_document() -> WordDocument:
    return Document()


def docx_bytes(document: WordDocument) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def add_table(document: WordDocument, rows: Sequence[Sequence[str]]) -> None:
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for row_index, row in enumerate(rows):
        for column_index, text in enumerate(row):
            table.cell(row_index, column_index).text = text


def word_document(*blocks: WordBlock) -> bytes:
    """Documento Word con párrafos (cadenas) y tablas (listas de filas), en ese orden."""
    document = new_document()
    for block in blocks:
        if isinstance(block, str):
            document.add_paragraph(block)
        else:
            add_table(document, block)
    return docx_bytes(document)


def _run(text: str, text_tag: str = "w:t") -> OxmlElement:
    run = OxmlElement("w:r")
    node = OxmlElement(text_tag)
    node.text = text
    node.set(qn("xml:space"), "preserve")
    run.append(node)
    return run


def _wrapped_run(wrapper_tag: str, text: str, text_tag: str = "w:t") -> OxmlElement:
    wrapper = OxmlElement(wrapper_tag)
    wrapper.append(_run(text, text_tag))
    return wrapper


def append_insertion(paragraph: Paragraph, text: str) -> None:
    """Texto insertado con seguimiento de cambios (`w:ins`)."""
    paragraph._p.append(_wrapped_run("w:ins", text))


def append_deletion(paragraph: Paragraph, text: str) -> None:
    """Texto borrado con seguimiento de cambios (`w:del`)."""
    paragraph._p.append(_wrapped_run("w:del", text, "w:delText"))


def append_move(origin: Paragraph, destination: Paragraph, text: str) -> None:
    """Texto movido con seguimiento: sigue en el origen (`w:moveFrom`) y ya está en el destino."""
    origin._p.append(_wrapped_run("w:moveFrom", text))
    destination._p.append(_wrapped_run("w:moveTo", text))


def append_hyperlink(paragraph: Paragraph, text: str) -> None:
    paragraph._p.append(_wrapped_run("w:hyperlink", text))


def append_inline_control(paragraph: Paragraph, text: str) -> None:
    """Control de contenido dentro de un párrafo (`w:sdt` con un `w:r`)."""
    control = OxmlElement("w:sdt")
    content = OxmlElement("w:sdtContent")
    content.append(_run(text))
    control.append(content)
    paragraph._p.append(control)


def append_block_control(document: WordDocument, text: str) -> None:
    """Control de contenido que envuelve un párrafo entero, al final del cuerpo."""
    paragraph = document.add_paragraph(text)._p
    paragraph.getparent().remove(paragraph)
    control = OxmlElement("w:sdt")
    content = OxmlElement("w:sdtContent")
    content.append(paragraph)
    control.append(content)
    body = document.element.body
    # Antes de las propiedades de la sección, que cierran el cuerpo.
    body.insert(len(body) - 1, control)


def append_tab_and_break(paragraph: Paragraph, before: str, middle: str, after: str) -> None:
    """Tres textos separados por un tabulador (`w:tab`) y un salto de línea (`w:br`)."""
    run = OxmlElement("w:r")
    for index, text in enumerate((before, middle, after)):
        if index:
            run.append(OxmlElement("w:tab" if index == 1 else "w:br"))
        node = OxmlElement("w:t")
        node.text = text
        run.append(node)
    paragraph._p.append(run)


def set_header(document: WordDocument, text: str) -> None:
    document.sections[0].header.paragraphs[0].text = text


# --- Paquetes no válidos -----------------------------------------------------------------------


def zip_with_text_file() -> bytes:
    """Un ZIP válido que no es un documento Word."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("notas.txt", "Acta ficticia de una reunión de seguimiento.")
    return out.getvalue()


def damaged_zip(size: int = 4096) -> bytes:
    return signature_with_random_bytes(ZIP_SIGNATURE, size)


def docx_declaring(uncompressed_bytes: int, *, valid_xml: bool = True) -> bytes:
    """`.docx` pequeño cuyo `word/document.xml` ocupa `uncompressed_bytes` descomprimido.

    Con `valid_xml` falso, esa parte no es XML: sirve para comprobar que el tamaño se mira antes
    de analizar nada.
    """
    if valid_xml:
        opening = f'<w:document xmlns:w="{WORD_NAMESPACE}"><w:body>'.encode()
        closing = b"</w:body></w:document>"
        paragraph = b"<w:p><w:r><w:t>Alcance ficticio del proyecto</w:t></w:r></w:p>"
        room = uncompressed_bytes - len(opening) - len(closing)
        repeated = paragraph * (room // len(paragraph))
        # Espacios entre elementos: completan el tamaño sin cambiar el documento.
        body = opening + repeated + b" " * (room - len(repeated)) + closing
    else:
        body = b"\x00" * uncompressed_bytes
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(word_document("Texto"))) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            data = body if entry.filename == "word/document.xml" else source.read(entry)
            target.writestr(entry.filename, data)
    return out.getvalue()


def docx_expanding_beyond_declared(
    real_bytes: int, *, declared_bytes: int = 1000, matching_checksum: bool = True
) -> bytes:
    """`.docx` cuyo `word/document.xml` declara `declared_bytes` y se expande a `real_bytes`.

    El tamaño que declara una entrada lo escribe quien crea el fichero, y nada obliga a que sea
    el de su contenido. Con `matching_checksum`, la suma de comprobación declarada es la de los
    primeros `declared_bytes`: una lectura recortada a lo declarado no detecta nada.
    """
    name = "word/document.xml"
    body = b" " * real_bytes
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(word_document("Texto"))) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            target.writestr(entry.filename, body if entry.filename == name else source.read(entry))
    raw = bytearray(out.getvalue())
    checksum = zlib.crc32(body[:declared_bytes]) if matching_checksum else None
    # La cabecera local de la entrada y su ficha en el directorio central repiten los dos datos,
    # cada una con su firma y sus posiciones (suma, tamaño, longitud del nombre y nombre).
    for signature, at_checksum, at_size, at_name_length, at_name in (
        (b"PK\x03\x04", 14, 22, 26, 30),
        (b"PK\x01\x02", 16, 24, 28, 46),
    ):
        start = raw.find(signature)
        while start >= 0:
            (name_length,) = struct.unpack_from("<H", raw, start + at_name_length)
            if raw[start + at_name : start + at_name + name_length] == name.encode():
                struct.pack_into("<I", raw, start + at_size, declared_bytes)
                if checksum is not None:
                    struct.pack_into("<I", raw, start + at_checksum, checksum)
            start = raw.find(signature, start + 4)
    return bytes(raw)


def docx_compressed_with(method: int) -> bytes:
    """Documento Word válido cuyas entradas usan otro método de compresión de `zipfile`."""
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(word_document("Texto"))) as source,
        zipfile.ZipFile(out, "w", method) as target,
    ):
        for entry in source.infolist():
            target.writestr(entry.filename, source.read(entry))
    return out.getvalue()


def spreadsheet_package() -> bytes:
    """Paquete de Office válido cuya parte principal se declara como hoja de cálculo."""
    word, sheet = b"wordprocessingml.document.main+xml", b"spreadsheetml.sheet.main+xml"
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(word_document("Texto"))) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            target.writestr(entry.filename, source.read(entry).replace(word, sheet))
    return out.getvalue()
