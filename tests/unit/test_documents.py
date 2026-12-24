"""Los constructores de documentos de prueba generan lo que dicen.

Si uno de ellos dejase de producir el caso que anuncia, los tests de la extracción pasarían por
la razón equivocada.
"""

import io
import struct
import zipfile
import zlib

import pytest
from docx import Document
from pypdf import PdfReader

from app.services.attachments import normalize_text
from tests import documents
from tests.documents import MIB

PAGES = (
    "Integración con el ERP Hermes\nAlcance: migración (fase 1) & pruebas <QA>",
    "",
    "Página tres: año 2027, 12.500 € y una barra \\ invertida",
)


def read_pdf(data: bytes) -> list[str]:
    reader = PdfReader(io.BytesIO(data), strict=True)
    return [page.extract_text() for page in reader.pages]


@pytest.mark.parametrize("compress", [False, True])
def test_handmade_pdf_round_trips_its_text(compress: bool) -> None:
    data = documents.text_pdf(*PAGES, compress=compress)

    assert data.startswith(b"%PDF-")
    assert read_pdf(data) == list(PAGES)


def test_compressed_pdf_does_not_contain_its_text_in_clear() -> None:
    assert b"Hermes" in documents.text_pdf(*PAGES, compress=False)
    assert b"Hermes" not in documents.text_pdf(*PAGES, compress=True)


def test_blank_page_has_no_text() -> None:
    assert read_pdf(documents.text_pdf("")) == [""]


def test_long_text_round_trips_in_one_page() -> None:
    text = documents.sample_text(20_000)

    assert len(text) == 20_000
    assert read_pdf(documents.text_pdf(text)) == [text]


@pytest.mark.parametrize("length", [1, 49, 50, 51, 1_000, 20_000, 45_000])
def test_sample_text_has_the_exact_length_and_survives_normalization(length: int) -> None:
    text = documents.sample_text(length)

    assert len(text) == length
    assert normalize_text(text) == text


def test_pdf_is_padded_to_an_exact_size() -> None:
    data = documents.text_pdf("Texto de un documento de 2 MiB", pad_to=2 * MIB)

    assert len(data) == 2 * MIB
    assert read_pdf(data) == ["Texto de un documento de 2 MiB"]


def test_pdf_with_form_keeps_its_text_inside_the_form() -> None:
    data = documents.pdf_with_form("dentro del formulario", invocations=3)

    assert read_pdf(data)[0].count("dentro del formulario") == 3


def content_of_first_page(data: bytes) -> bytes:
    reader = PdfReader(io.BytesIO(data), strict=True)
    return bytes(reader.pages[0].get_contents().get_data())


def test_page_with_n_text_operations() -> None:
    data = documents.pdf_with_text_operations(5_000)

    assert content_of_first_page(data).count(b" Tj") == 5_000
    assert len(data) < 10_000


def test_page_expanding_to_n_bytes() -> None:
    data = documents.pdf_expanding_to(2 * MIB)

    assert len(data) < 100 * 1024
    assert len(content_of_first_page(data)) == 2 * MIB


def test_page_repeating_a_form() -> None:
    data = documents.pdf_repeating_form(invocations=40, operations=500)
    reader = PdfReader(io.BytesIO(data), strict=True)
    form = reader.pages[0]["/Resources"]["/XObject"]["/Fm1"]

    assert content_of_first_page(data).count(b"/Fm1 Do") == 40
    assert bytes(form.get_data()).count(b" Tj") == 500
    assert len(data) < 10_000


def test_hostile_pdf_stays_tiny() -> None:
    # El de la spec: 2.000 invocaciones de un formulario de 100.000 operaciones.
    assert len(documents.pdf_repeating_form(2_000, 100_000)) < 10 * 1024


def test_encrypted_pdfs_are_encrypted() -> None:
    with_open = PdfReader(io.BytesIO(documents.pdf_with_open_password()))
    with_permissions = PdfReader(io.BytesIO(documents.pdf_with_permissions_password()))

    assert with_open.is_encrypted
    assert with_permissions.is_encrypted
    # El segundo se abre sin contraseña: solo restringe permisos.
    assert with_permissions.pages[0].extract_text() == "Texto"


def test_damaged_pdf_has_the_signature_and_is_deterministic() -> None:
    data = documents.damaged_pdf()

    assert data.startswith(b"%PDF-")
    assert len(data) == 4096
    assert data == documents.damaged_pdf()


def test_word_document_has_its_paragraphs_and_tables() -> None:
    data = documents.word_document("Alcance", [["Módulo", "Horas"], ["Diseño", "40"]], "Fin")
    document = Document(io.BytesIO(data))

    assert data.startswith(b"PK\x03\x04")
    assert [paragraph.text for paragraph in document.paragraphs] == ["Alcance", "Fin"]
    assert [[cell.text for cell in row.cells] for row in document.tables[0].rows] == [
        ["Módulo", "Horas"],
        ["Diseño", "40"],
    ]


def test_word_variants_open_and_contain_their_elements() -> None:
    document = documents.new_document()
    paragraph = document.add_paragraph("Antes ")
    documents.append_insertion(paragraph, "insertado")
    documents.append_deletion(paragraph, "borrado")
    documents.append_inline_control(paragraph, "control en línea")
    documents.append_hyperlink(paragraph, "enlace")
    documents.append_block_control(document, "control de bloque")
    origin = document.add_paragraph("Origen: ")
    destination = document.add_paragraph("Destino: ")
    documents.append_move(origin, destination, "movido")
    documents.append_tab_and_break(document.add_paragraph(), "uno", "dos", "tres")
    table = document.add_table(rows=1, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Total"
    table.cell(0, 2).add_table(rows=1, cols=1).cell(0, 0).text = "anidada"
    documents.set_header(document, "Confidencial")
    data = documents.docx_bytes(document)

    reopened = Document(io.BytesIO(data))
    xml = reopened.element.xml
    for tag in ("w:ins", "w:del", "w:delText", "w:sdt", "w:hyperlink", "w:moveFrom", "w:moveTo"):
        assert f"<{tag}" in xml, tag
    assert "<w:tab/>" in xml
    assert "<w:br/>" in xml
    assert "w:gridSpan" in xml
    assert reopened.sections[0].header.paragraphs[0].text == "Confidencial"
    assert "Confidencial" not in xml
    # La API de alto nivel pierde lo que el extractor debe recuperar.
    assert "insertado" not in reopened.paragraphs[0].text
    assert "control en línea" not in reopened.paragraphs[0].text


def test_zip_with_text_file_is_a_valid_zip_without_a_document() -> None:
    with zipfile.ZipFile(io.BytesIO(documents.zip_with_text_file())) as package:
        assert package.namelist() == ["notas.txt"]


def test_damaged_zip_has_the_signature_and_is_not_a_zip() -> None:
    data = documents.damaged_zip()

    assert data.startswith(b"PK\x03\x04")
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(io.BytesIO(data))


@pytest.mark.parametrize("valid_xml", [True, False])
def test_docx_declares_its_uncompressed_size(valid_xml: bool) -> None:
    data = documents.docx_declaring(20 * MIB, valid_xml=valid_xml)

    assert len(data) < 200 * 1024
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        assert package.getinfo("word/document.xml").file_size == 20 * MIB
        assert sum(entry.file_size for entry in package.infolist()) > 20 * MIB


@pytest.mark.parametrize("matching_checksum", [True, False])
def test_docx_expands_beyond_what_it_declares(matching_checksum: bool) -> None:
    data = documents.docx_expanding_beyond_declared(
        8 * MIB, declared_bytes=1000, matching_checksum=matching_checksum
    )

    assert len(data) < 200 * 1024
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        entry = package.getinfo("word/document.xml")
        assert entry.file_size == 1000
        assert sum(item.file_size for item in package.infolist()) < 1 * MIB
        # El contenido real de la entrada, descomprimido sin fiarse de lo que declara.
        raw = data[entry.header_offset :]
        name_length, extra_length = struct.unpack_from("<HH", raw, 26)
        stream = raw[30 + name_length + extra_length :][: entry.compress_size]
        assert len(zlib.decompressobj(-zlib.MAX_WBITS).decompress(stream)) == 8 * MIB
        if matching_checksum:
            # Una lectura por tramos entrega lo declarado y no detecta nada.
            with package.open(entry) as part:
                assert part.read(4096) == b" " * 1000
        else:
            with pytest.raises(zipfile.BadZipFile), package.open(entry) as part:
                part.read(4096)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_docx_compressed_with_another_method_is_a_real_document(method: int) -> None:
    data = documents.docx_compressed_with(method)

    with zipfile.ZipFile(io.BytesIO(data)) as package:
        assert {entry.compress_type for entry in package.infolist()} == {method}
    assert Document(io.BytesIO(data)).paragraphs[0].text == "Texto"


def test_big_docx_with_valid_xml_is_a_real_document() -> None:
    document = Document(io.BytesIO(documents.docx_declaring(1 * MIB)))

    assert document.paragraphs[0].text == "Alcance ficticio del proyecto"
    assert len(document.paragraphs) > 10_000


def test_pdf_declares_many_fonts_sharing_one_character_map() -> None:
    data = documents.pdf_with_shared_font_map(40, 60_000)

    assert len(data) < 2 * MIB
    page = PdfReader(io.BytesIO(data), strict=True).pages[0]
    declared = page["/Resources"]["/Font"]
    assert len(declared) == 40
    # Una sola definición, con una sola tabla, para todas.
    assert len({declared.raw_get(name).idnum for name in declared}) == 1
    table = declared["/F1"]["/ToUnicode"].get_data()
    assert table.count(b"\n<") == 60_000 + 1
    assert b"60000 beginbfchar" in table


def test_pdf_declares_fonts_with_their_own_predicted_character_maps() -> None:
    data = documents.pdf_with_predicted_font_maps(4, 64 * 1024)

    assert len(data) < 8 * 1024
    page = PdfReader(io.BytesIO(data), strict=True).pages[0]
    declared = page["/Resources"]["/Font"]
    assert len(declared) == 4
    tables = [declared[name].raw_get("/ToUnicode").idnum for name in declared]
    # Una tabla por fuente, todas distintas y todas con el predictor TIFF.
    assert len(set(tables)) == 4
    for index, name in enumerate(sorted(declared)):
        table = declared[name]["/ToUnicode"]
        assert table["/DecodeParms"] == {"/Predictor": 2, "/Columns": 1}
        assert len(table.get_data()) == 64 * 1024
        # El predictor suma cada byte al anterior: se comprueba solo que es la suya.
        assert table.get_data().startswith(b"%d" % index)
    assert page.extract_text() == "Hola"


def test_pdf_invokes_many_large_forms() -> None:
    data = documents.pdf_with_large_forms(3, 256 * 1024)

    assert len(data) < 8 * 1024
    page = PdfReader(io.BytesIO(data), strict=True).pages[0]
    forms = page["/Resources"]["/XObject"]
    assert len({forms.raw_get(name).idnum for name in forms}) == 3
    assert all(len(forms[name].get_data()) == 256 * 1024 for name in forms)
    text = page.extract_text()
    assert [line.strip() for line in text.splitlines() if line.strip()] == [
        "Hola",
        "Formulario 0",
        "Formulario 1",
        "Formulario 2",
    ]


def test_zlib_is_what_compresses_the_streams() -> None:
    data = documents.build_pdf([b"BT ET"], compress=True)

    assert zlib.compress(b"BT ET") in data


def test_spreadsheet_package_is_a_valid_zip_that_is_not_a_word_document() -> None:
    data = documents.spreadsheet_package()

    with zipfile.ZipFile(io.BytesIO(data)) as package:
        assert b"spreadsheetml" in package.read("[Content_Types].xml")
    with pytest.raises(ValueError, match="not a Word file"):
        Document(io.BytesIO(data))
