"""Extracción del texto de un PDF y de un documento Word, con bytes generados en el test."""

import dataclasses
import io
import time
import tracemalloc
import zipfile
from collections.abc import Callable

import pypdf
import pytest
from docx import Document

from app.services.attachments import (
    PDF_MAX_STREAM_PARSE_UNITS,
    AttachmentError,
    ExtractedText,
    _DeadlineExceeded,
    extract_docx,
    extract_pdf,
    normalize_text,
    pdf_limits,
)
from tests import documents
from tests.documents import MIB

MAX_PAGES = 100
MAX_UNCOMPRESSED = 10 * MIB


def pdf(data: bytes, *, check_deadline: Callable[[], None] | None = None) -> ExtractedText:
    if check_deadline is None:
        return extract_pdf(data, max_pages=MAX_PAGES, max_uncompressed_bytes=MAX_UNCOMPRESSED)
    return extract_pdf(
        data,
        max_pages=MAX_PAGES,
        max_uncompressed_bytes=MAX_UNCOMPRESSED,
        check_deadline=check_deadline,
    )


def docx(data: bytes, *, check_deadline: Callable[[], None] | None = None) -> ExtractedText:
    if check_deadline is None:
        return extract_docx(data, max_uncompressed_bytes=MAX_UNCOMPRESSED)
    return extract_docx(
        data, max_uncompressed_bytes=MAX_UNCOMPRESSED, check_deadline=check_deadline
    )


class FailingAfter:
    """Comprobación del plazo que vence en la llamada número `calls`."""

    def __init__(self, calls: int) -> None:
        self.limit = calls
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1
        if self.calls >= self.limit:
            raise _DeadlineExceeded


# --- PDF ---------------------------------------------------------------------------------------


def test_pdf_pages_come_in_order_separated_by_a_blank_line() -> None:
    result = pdf(documents.text_pdf("Alcance del portal", "Integración con el ERP Hermes", "Fin"))

    assert result.text == "Alcance del portal\n\nIntegración con el ERP Hermes\n\nFin"
    assert result.pages == 3
    assert result.pages_without_text == 0


def test_pdf_counts_its_blank_pages() -> None:
    result = pdf(documents.text_pdf("Primera", "", "Tercera"))

    assert result.text == "Primera\n\nTercera"
    assert result.pages == 3
    assert result.pages_without_text == 1


def test_pdf_text_is_complete() -> None:
    text = documents.sample_text(20_000)

    result = pdf(documents.text_pdf(text))

    assert len(result.text) == 20_000
    assert result.text == text


def test_pdf_text_keeps_accents_and_symbols() -> None:
    text = "Presupuesto: 12.500 € para I+D & pruebas <QA> del año 2027"

    assert pdf(documents.text_pdf(text)).text == text


def test_each_pdf_page_is_normalized() -> None:
    result = pdf(documents.text_pdf("uno   \ndos  ", "  tres  "))

    assert result.text == "uno\ndos\n\ntres"
    assert result.text == normalize_text(result.text)


def test_pdf_invisible_characters_are_removed() -> None:
    # Códigos 1 y 2 de la fuente: espacio de anchura cero y cambio de dirección de escritura.
    content = b"BT /F1 12 Tf 72 760 Td (Al\x00can\x01ce\x02 del a\xf1o: 12 \x80) Tj ET"
    data = documents.build_pdf([content], to_unicode={1: "\u200b", 2: "\u202e"}, compress=True)

    assert pdf(data).text == "Alcance del año: 12 €"


def test_pdf_text_inside_a_form_is_extracted() -> None:
    assert pdf(documents.pdf_with_form("Dentro del formulario")).text == "Dentro del formulario"


def test_extracted_text_is_immutable_and_hides_its_text() -> None:
    result = pdf(documents.text_pdf("Integración con el ERP Hermes"))

    assert "Hermes" not in repr(result)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.text = "otro"  # type: ignore[misc]


@pytest.mark.parametrize(
    "build", [documents.pdf_with_open_password, documents.pdf_with_permissions_password]
)
def test_encrypted_pdf_is_rejected(build: Callable[[], bytes]) -> None:
    with pytest.raises(AttachmentError) as exc_info:
        pdf(build())

    assert exc_info.value.reason == "attachment_encrypted"
    assert exc_info.value.limit is None
    assert exc_info.value.cause is None


def test_pdf_with_too_many_pages_is_rejected() -> None:
    with pytest.raises(AttachmentError) as exc_info:
        pdf(documents.text_pdf(*["Página"] * 101))

    assert exc_info.value.reason == "attachment_too_many_pages"
    assert exc_info.value.limit == 100


def test_pdf_with_the_maximum_of_pages_is_accepted() -> None:
    result = pdf(documents.text_pdf(*["Página"] * 100))

    assert result.pages == 100
    assert result.text.count("Página") == 100


def test_damaged_pdf_is_unreadable_and_keeps_only_the_error_class() -> None:
    with pytest.raises(AttachmentError) as exc_info:
        pdf(documents.damaged_pdf())

    error = exc_info.value
    assert error.reason == "attachment_unreadable"
    assert error.cause is not None
    assert error.cause.isidentifier()
    # Ni el mensaje ni la excepción de la biblioteca viajan con el error.
    assert error.args == ("attachment_unreadable",)
    assert str(error) == "attachment_unreadable"
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_pdf_stream_expanding_beyond_the_maximum_is_unreadable() -> None:
    data = documents.pdf_expanding_to(12 * MIB)
    assert len(data) < 100 * 1024

    with pytest.raises(AttachmentError) as exc_info:
        pdf(data)

    assert exc_info.value.reason == "attachment_unreadable"
    assert exc_info.value.cause == "LimitReachedError"


def test_pdf_stream_within_the_maximum_is_read() -> None:
    # El mismo documento, con un flujo de 1 MiB: el límite es el tamaño, no la forma.
    assert len(pdf(documents.pdf_expanding_to(1 * MIB)).text) > 1_000_000


def test_pdf_page_with_too_many_elements_is_unreadable() -> None:
    # 200.000 operaciones de texto son 400.000 elementos: más de los 300.000 admitidos.
    with pytest.raises(AttachmentError) as exc_info:
        pdf(documents.pdf_with_text_operations(200_000))

    assert exc_info.value.reason == "attachment_unreadable"
    assert exc_info.value.cause == "LimitReachedError"


def test_pdf_page_within_the_element_limit_is_read() -> None:
    assert pdf(documents.pdf_with_text_operations(20_000)).text == "a" * 20_000


def test_pdf_without_text_is_rejected() -> None:
    with pytest.raises(AttachmentError) as exc_info:
        pdf(documents.text_pdf("", "", ""))

    assert exc_info.value.reason == "attachment_no_text"


def test_pdf_with_only_invisible_text_is_rejected() -> None:
    with pytest.raises(AttachmentError) as exc_info:
        pdf(documents.build_pdf([b"BT /F1 12 Tf 72 760 Td (\x00 \x00) Tj ET"]))

    assert exc_info.value.reason == "attachment_no_text"


def test_deadline_cuts_the_extraction_inside_a_page() -> None:
    check = FailingAfter(50)

    with pytest.raises(_DeadlineExceeded):
        pdf(documents.pdf_with_text_operations(5_000), check_deadline=check)

    # Se corta en la llamada 50, mucho antes de recorrer las 5.000 operaciones de la página.
    assert check.calls == 50


def test_deadline_cuts_the_extraction_inside_a_form() -> None:
    # El contenido de la página es una sola operación: lo demás está dentro del formulario.
    data = documents.pdf_repeating_form(invocations=1, operations=5_000)
    check = FailingAfter(50)

    with pytest.raises(_DeadlineExceeded):
        pdf(data, check_deadline=check)

    assert check.calls == 50


def test_deadline_is_checked_on_every_operator_and_between_pages() -> None:
    check = FailingAfter(10**9)

    pdf(documents.text_pdf("uno\ndos", "tres"), check_deadline=check)

    # Dos páginas: antes y después de cada una, más cada operador de su contenido.
    assert check.calls > 4 + 2 * 3


def test_deadline_signal_is_not_an_ordinary_exception() -> None:
    # pypdf captura `Exception` dentro de los formularios: la señal debe atravesarlo.
    assert not issubclass(_DeadlineExceeded, Exception)
    assert issubclass(_DeadlineExceeded, BaseException)


def test_form_fan_out_is_cut_by_a_real_deadline() -> None:
    # 2 KiB que sin plazo no terminan en minutos: 2.000 formularios de 100.000 operaciones.
    data = documents.pdf_repeating_form(2_000, 100_000)
    limit = time.monotonic() + 0.5

    def check() -> None:
        if time.monotonic() > limit:
            raise _DeadlineExceeded

    started = time.monotonic()
    with pytest.raises(_DeadlineExceeded):
        pdf(data, check_deadline=check)

    assert time.monotonic() - started < 10


def test_pdf_limits_use_existing_pypdf_names() -> None:
    limits = pdf_limits(MAX_UNCOMPRESSED)
    known = {field.name for field in dataclasses.fields(pypdf.Configuration)}

    assert set(limits) <= known
    assert PDF_MAX_STREAM_PARSE_UNITS == 300_000
    assert limits == {
        "stream_parsing_work_maximum_count": 300_000,
        "zlib_maximum_output_length": MAX_UNCOMPRESSED,
        "lzw_maximum_output_length": MAX_UNCOMPRESSED,
        "run_length_maximum_output_length": MAX_UNCOMPRESSED,
        "ascii85_maximum_output_length": MAX_UNCOMPRESSED,
        "brotli_maximum_output_length": MAX_UNCOMPRESSED,
        "array_based_stream_maximum_output_length": MAX_UNCOMPRESSED,
        "jbig2dec_binary": None,
    }


def test_pdf_limits_apply_only_during_the_extraction() -> None:
    factory = pypdf.get_configuration()
    seen: list[pypdf.Configuration] = []

    pdf(documents.text_pdf("Texto"), check_deadline=lambda: seen.append(pypdf.get_configuration()))

    inside = seen[-1]
    assert inside.stream_parsing_work_maximum_count == 300_000
    assert inside.zlib_maximum_output_length == MAX_UNCOMPRESSED
    assert inside.jbig2dec_binary is None
    # Fuera, pypdf conserva sus límites de fábrica.
    assert pypdf.get_configuration() == factory
    assert factory.stream_parsing_work_maximum_count == 2_000_000
    assert factory.zlib_maximum_output_length == 75_000_000


def test_pdf_limits_are_restored_after_a_rejection() -> None:
    factory = pypdf.get_configuration()

    with pytest.raises(AttachmentError):
        pdf(documents.pdf_with_text_operations(200_000))
    with pytest.raises(_DeadlineExceeded):
        pdf(documents.text_pdf("Texto"), check_deadline=FailingAfter(1))

    assert pypdf.get_configuration() == factory


# --- Word --------------------------------------------------------------------------------------


def test_word_paragraphs_and_tables_come_in_document_order() -> None:
    result = docx(documents.word_document("Alcance", [["Módulo", "Horas"]], "Fin"))

    assert result.text == "Alcance\nMódulo | Horas\nFin"
    assert result.pages is None
    assert result.pages_without_text is None


def test_word_table_has_one_line_per_row() -> None:
    rows = [["Módulo", "Horas", "Coste"], ["Diseño", "40", "2.000 €"], ["Pruebas", "16", "720 €"]]

    result = docx(documents.word_document(rows))

    assert result.text == "Módulo | Horas | Coste\nDiseño | 40 | 2.000 €\nPruebas | 16 | 720 €"


def test_horizontally_merged_cells_count_once() -> None:
    document = documents.new_document()
    table = document.add_table(rows=1, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Total"
    table.cell(0, 2).text = "1.200 h"

    result = docx(documents.docx_bytes(document))

    assert result.text == "Total | 1.200 h"
    assert result.text.count("Total") == 1


def test_vertically_merged_cells_count_once() -> None:
    document = documents.new_document()
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(1, 0)).text = "Total"
    table.cell(0, 1).text = "Fase 1"
    table.cell(1, 1).text = "Fase 2"

    result = docx(documents.docx_bytes(document))

    assert result.text.count("Total") == 1
    assert "Fase 1" in result.text
    assert "Fase 2" in result.text


def test_content_controls_and_tracked_changes() -> None:
    document = documents.new_document()
    paragraph = document.add_paragraph("Cliente: ")
    documents.append_inline_control(paragraph, "Naviera ficticia")
    revised = document.add_paragraph("Plazo: ")
    documents.append_insertion(revised, "seis meses")
    documents.append_deletion(revised, "tres meses")
    documents.append_block_control(document, "Cláusula dentro de un control de bloque")

    result = docx(documents.docx_bytes(document))

    assert result.text == (
        "Cliente: Naviera ficticia\nPlazo: seis meses\nCláusula dentro de un control de bloque"
    )
    assert "tres meses" not in result.text


def test_nested_table_follows_the_row_that_contains_it() -> None:
    document = documents.new_document()
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Fase 1"
    table.cell(0, 1).text = "Desglose"
    nested = table.cell(0, 1).add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "Detalle"
    nested.cell(0, 1).text = "8 h"
    table.cell(1, 0).text = "Fase 2"
    table.cell(1, 1).text = "Sin desglose"

    result = docx(documents.docx_bytes(document))

    assert result.text == "Fase 1 | Desglose\nDetalle | 8 h\nFase 2 | Sin desglose"


def test_header_text_is_not_extracted() -> None:
    document = documents.new_document()
    document.add_paragraph("Cuerpo del documento")
    documents.set_header(document, "Confidencial")

    result = docx(documents.docx_bytes(document))

    assert result.text == "Cuerpo del documento"
    assert "Confidencial" not in result.text


def test_hyperlink_text_is_included() -> None:
    document = documents.new_document()
    documents.append_hyperlink(document.add_paragraph("Ver "), "el anexo técnico")

    assert docx(documents.docx_bytes(document)).text == "Ver el anexo técnico"


def test_tab_and_line_break_inside_a_paragraph() -> None:
    document = documents.new_document()
    documents.append_tab_and_break(document.add_paragraph(), "Módulo", "40 h", "Segunda línea")

    assert docx(documents.docx_bytes(document)).text == "Módulo\t40 h\nSegunda línea"


def test_paragraphs_of_a_cell_are_joined_by_a_space() -> None:
    document = documents.new_document()
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Módulo de pagos"
    table.cell(0, 0).add_paragraph("con pasarela ficticia")
    table.cell(0, 1).text = "80 h"

    assert docx(documents.docx_bytes(document)).text == (
        "Módulo de pagos con pasarela ficticia | 80 h"
    )


def test_moved_text_appears_once_at_its_destination() -> None:
    document = documents.new_document()
    origin = document.add_paragraph("Origen:")
    destination = document.add_paragraph("Destino: ")
    documents.append_move(origin, destination, "párrafo movido")

    result = docx(documents.docx_bytes(document))

    assert result.text == "Origen:\nDestino: párrafo movido"


def test_plain_document_matches_the_library_paragraph_text() -> None:
    paragraphs = [f"Párrafo {index} con\ttabulador y 12.500 €" for index in range(20)]
    data = documents.word_document(*paragraphs)

    expected = [paragraph.text for paragraph in Document(io.BytesIO(data)).paragraphs]

    assert expected == paragraphs
    assert docx(data).text == "\n".join(expected)


def test_word_blank_paragraphs_collapse_to_one_blank_line() -> None:
    result = docx(documents.word_document("Primer párrafo", "", "", " ", "", "", "Segundo párrafo"))

    assert result.text == "Primer párrafo\n\nSegundo párrafo"


def test_word_invisible_characters_are_removed() -> None:
    result = docx(documents.word_document("Al\u200bcance\u202e del\ufeff proyecto"))

    assert result.text == "Alcance del proyecto"


def test_word_text_is_complete() -> None:
    text = documents.sample_text(20_000)

    assert docx(documents.word_document(*text.split("\n"))).text == text


@pytest.mark.parametrize(
    ("build", "error_class"),
    [(documents.zip_with_text_file, "KeyError"), (documents.damaged_zip, "BadZipFile")],
)
def test_invalid_package_is_unreadable_and_keeps_only_the_error_class(
    build: Callable[[], bytes], error_class: str
) -> None:
    with pytest.raises(AttachmentError) as exc_info:
        docx(build())

    error = exc_info.value
    assert error.reason == "attachment_unreadable"
    assert error.cause == error_class
    assert error.args == ("attachment_unreadable",)
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_other_office_package_is_unreadable() -> None:
    # Un paquete OPC válido cuya parte principal no es un documento Word.
    with pytest.raises(AttachmentError) as exc_info:
        docx(documents.spreadsheet_package())

    assert exc_info.value.reason == "attachment_unreadable"
    assert exc_info.value.cause == "ValueError"


@pytest.mark.parametrize("valid_xml", [True, False])
def test_package_declaring_too_much_content_is_rejected_before_opening_it(
    valid_xml: bool,
) -> None:
    data = documents.docx_declaring(20 * MIB, valid_xml=valid_xml)
    assert len(data) < 200 * 1024

    started = time.monotonic()
    with pytest.raises(AttachmentError) as exc_info:
        docx(data)

    assert exc_info.value.reason == "attachment_package_too_large"
    assert exc_info.value.limit == MAX_UNCOMPRESSED
    # Solo se lee el índice del paquete: no se descomprime ni se analiza nada.
    assert time.monotonic() - started < 0.5


def test_package_within_the_uncompressed_maximum_is_read() -> None:
    result = docx(documents.docx_declaring(1 * MIB))

    assert result.text.startswith("Alcance ficticio del proyecto\nAlcance ficticio")


def test_pdf_streams_under_the_limit_do_not_add_up_in_memory() -> None:
    # 12 formularios distintos, cada uno justo por debajo del máximo por flujo (4 MiB): si la
    # biblioteca conservase cada flujo descomprimido, el pico pasaría de 48 MiB con un fichero
    # de pocos KiB, y el máximo por flujo no acotaría nada.
    limit = 4 * MIB
    data = documents.pdf_with_large_forms(12, limit - 1024)
    assert len(data) < 128 * 1024

    tracemalloc.start()
    try:
        result = extract_pdf(data, max_pages=10, max_uncompressed_bytes=limit)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert "Formulario 0" in result.text
    assert "Formulario 11" in result.text
    # Medido: unos 8 MiB, dos veces el flujo que se está leyendo.
    assert peak < 16 * MIB


@pytest.mark.parametrize(
    ("matching_checksum", "error_class"), [(True, "XMLSyntaxError"), (False, "BadZipFile")]
)
def test_package_expanding_beyond_what_it_declares_is_never_expanded(
    matching_checksum: bool, error_class: str
) -> None:
    # 64 MiB reales tras 1.000 bytes declarados: la suma de lo declarado queda bajo el máximo.
    data = documents.docx_expanding_beyond_declared(
        64 * MIB, declared_bytes=1000, matching_checksum=matching_checksum
    )
    assert len(data) < 200 * 1024

    tracemalloc.start()
    try:
        with pytest.raises(AttachmentError) as exc_info:
            docx(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert exc_info.value.reason == "attachment_unreadable"
    assert exc_info.value.cause == error_class
    # `ZipFile.read` descomprime la entrada entera antes de recortarla a lo declarado: con ella,
    # el pico pasa de 128 MiB.
    assert peak < 16 * MIB


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_package_with_another_compression_method_is_unreadable(method: int) -> None:
    # Solo se leen los métodos cuya descompresión se puede acotar tramo a tramo.
    with pytest.raises(AttachmentError) as exc_info:
        docx(documents.docx_compressed_with(method))

    assert exc_info.value.reason == "attachment_unreadable"
    assert exc_info.value.cause == "UnsupportedCompressionError"


def test_word_document_is_opened_from_the_verified_copy_of_the_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = documents.word_document("Alcance del proyecto")
    opened: list[bytes] = []
    real_document = Document

    def spy(package: io.BytesIO) -> object:
        opened.append(package.getvalue())
        return real_document(package)

    monkeypatch.setattr("app.services.attachments.docx.Document", spy)

    assert docx(data).text == "Alcance del proyecto"
    (copy,) = opened
    assert copy != data
    with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(io.BytesIO(copy)) as kept:
        assert kept.namelist() == original.namelist()
        assert all(kept.read(name) == original.read(name) for name in original.namelist())
        # Sin comprimir: lo que se abre es lo que se ha leído, byte a byte.
        assert {entry.compress_type for entry in kept.infolist()} == {zipfile.ZIP_STORED}


def test_word_deadline_is_checked_while_reading_the_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(_package: object) -> object:
        raise AssertionError("el paquete no debe abrirse: el plazo vence al leerlo")

    monkeypatch.setattr("app.services.attachments.docx.Document", never)
    check = FailingAfter(3)

    with pytest.raises(_DeadlineExceeded):
        docx(documents.docx_declaring(1 * MIB), check_deadline=check)

    assert check.calls == 3


def test_word_document_without_text_is_rejected() -> None:
    document = documents.new_document()
    documents.set_header(document, "Solo cabecera")
    document.add_paragraph("   ")

    with pytest.raises(AttachmentError) as exc_info:
        docx(documents.docx_bytes(document))

    assert exc_info.value.reason == "attachment_no_text"


def deadline_checks(data: bytes) -> int:
    """Veces que la extracción de un documento Word comprueba el plazo."""
    check = FailingAfter(10**9)
    docx(data, check_deadline=check)
    return check.calls


def test_word_deadline_is_checked_once_per_body_block() -> None:
    # Los dos paquetes se leen en los mismos tramos: la diferencia son los bloques del cuerpo.
    few = documents.word_document(*[f"Párrafo {index}" for index in range(10)])
    many = documents.word_document(*[f"Párrafo {index}" for index in range(210)])

    assert deadline_checks(many) - deadline_checks(few) == 200


def test_word_deadline_is_checked_once_per_table_row() -> None:
    table = [["a", "b"], ["c", "d"], ["e", "f"]]

    with_table = deadline_checks(documents.word_document("uno", table, "dos"))

    # Un bloque más (la tabla) y sus tres filas.
    assert with_table - deadline_checks(documents.word_document("uno", "dos")) == 4


def test_word_deadline_cuts_between_two_body_blocks() -> None:
    data = documents.word_document(*[f"Párrafo {index}" for index in range(200)])
    while_reading_the_package = deadline_checks(data) - 200
    check = FailingAfter(while_reading_the_package + 20)

    with pytest.raises(_DeadlineExceeded):
        docx(data, check_deadline=check)

    assert check.calls == while_reading_the_package + 20
