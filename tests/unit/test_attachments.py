"""Piezas puras de los adjuntos: normalización del texto, detección del tipo y tipos."""

import dataclasses

import pytest

from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import AttachmentSummary, ExtractedAttachment, TurnRequest
from app.services.attachments import detect_type, normalize_text

PDF_HEAD = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"
ZIP_HEAD = b"PK\x03\x04\x14\x00\x00\x00\x08\x00"
OLE2_HEAD = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@pytest.mark.parametrize(
    "line_end",
    ["\r\n", "\r", "\f", "\v", "\u2028", "\u2029", "\x85", "\x1c"],
    ids=["crlf", "cr", "salto de página", "tabulador vertical", "u2028", "u2029", "nel", "fs"],
)
def test_every_line_end_becomes_a_newline(line_end: str) -> None:
    assert normalize_text(f"uno{line_end}dos") == "uno\ndos"


def test_invisible_and_control_characters_are_removed() -> None:
    text = "Al\x00can\u200bce\u202e del\ufeff pro\u00adyec\ud800to"

    assert normalize_text(text) == "Alcance del proyecto"


def test_newlines_tabs_accents_and_symbols_are_kept() -> None:
    text = "Módulo\tHoras\nDiseño\t40\nPresupuesto: 12.500 € «cerrado»"

    assert normalize_text(text) == text


def test_trailing_spaces_of_each_line_are_removed() -> None:
    assert normalize_text("uno   \ndos\t \ntres") == "uno\ndos\ntres"


def test_repeated_blank_lines_become_one() -> None:
    assert normalize_text("uno\n\n\n\n\n\ndos") == "uno\n\ndos"


def test_blank_lines_with_spaces_also_collapse() -> None:
    assert normalize_text("uno\n  \n\t\n \n\n   \ndos") == "uno\n\ndos"


def test_lines_left_blank_by_the_removal_also_collapse() -> None:
    assert normalize_text("uno\n\u200b\n\x00\n\ufeff\ndos") == "uno\n\ndos"


def test_both_ends_are_trimmed() -> None:
    assert normalize_text("\n\n  uno\ndos  \n\n") == "uno\ndos"


def test_a_single_blank_line_between_paragraphs_is_kept() -> None:
    assert normalize_text("uno\n\ndos") == "uno\n\ndos"


def test_clean_text_comes_out_identical() -> None:
    text = ("Línea de alcance número 7 con importe de 1.250 €.\n" * 400)[:20_000].strip()

    assert len(text) > 19_900
    assert normalize_text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "uno\r\n\r\n\r\ndos   \n\x00\u200btres\ud800",
        "\ufeff  \n\n uno \u2028\u2029 dos\f\ftres \t",
        "a\x0b\x0c\x1c\x1d\x1e\x85b",
        "",
        "   \n \n",
        "sin nada que normalizar",
    ],
)
def test_normalization_is_idempotent_and_encodable(text: str) -> None:
    once = normalize_text(text)

    assert normalize_text(once) == once
    assert once.encode("utf-8").decode("utf-8") == once


def test_text_without_content_normalizes_to_nothing() -> None:
    assert normalize_text(" \n\x00\u200b\n\t ") == ""


def test_pdf_by_extension_and_signature() -> None:
    assert detect_type("propuesta.PDF", PDF_HEAD) == "pdf"
    assert detect_type("propuesta.pdf", PDF_HEAD) == "pdf"


def test_pdf_signature_may_follow_up_to_1019_bytes() -> None:
    assert detect_type("propuesta.pdf", b"\n" * 1_019 + b"%PDF-1.7") == "pdf"


def test_pdf_signature_beyond_the_first_1024_bytes_does_not_count() -> None:
    assert detect_type("propuesta.pdf", b"\n" * 1_020 + b"%PDF-1.7") is None
    assert detect_type("propuesta.pdf", b"\n" * 5_000 + b"%PDF-1.7") is None


def test_docx_by_extension_and_signature() -> None:
    assert detect_type("anexo.DOCX", ZIP_HEAD) == "docx"
    assert detect_type("anexo.docx", ZIP_HEAD) == "docx"


def test_docx_signature_must_be_at_the_start() -> None:
    assert detect_type("anexo.docx", b"\n" + ZIP_HEAD) is None


@pytest.mark.parametrize(
    ("filename", "head"),
    [
        ("notas.txt", b"Acta de la reunion"),
        ("notas.txt", PDF_HEAD),
        ("informe.doc", OLE2_HEAD),
        ("informe", PDF_HEAD),
        ("", PDF_HEAD),
        ("propuesta.pdf", b"Esto es un texto, no un PDF"),
        ("propuesta.docx", PDF_HEAD),
        ("informe.pdf", ZIP_HEAD),
        ("protegido.docx", OLE2_HEAD),
        ("propuesta.pdf", b""),
        ("hoja.xlsx", ZIP_HEAD),
        ("propuesta.pdf.txt", PDF_HEAD),
        ("pdf", PDF_HEAD),
    ],
)
def test_unsupported_files_have_no_type(filename: str, head: bytes) -> None:
    assert detect_type(filename, head) is None


def make_attachment(**changes: object) -> ExtractedAttachment:
    values: dict[str, object] = {
        "filename": "propuesta.pdf",
        "type": "pdf",
        "pages": 2,
        "pages_without_text": 0,
        "text": "Integración con el ERP Hermes",
        "chars": 29,
    }
    return ExtractedAttachment(**{**values, **changes})  # type: ignore[arg-type]


def test_extracted_attachment_is_immutable() -> None:
    attachment = make_attachment()

    with pytest.raises(dataclasses.FrozenInstanceError):
        attachment.text = "otro"  # type: ignore[misc]


def test_extracted_attachment_repr_has_no_text() -> None:
    assert "Hermes" not in repr(make_attachment())
    assert "Hermes" not in str(make_attachment())


def make_turn(**changes: object) -> TurnRequest:
    values: dict[str, object] = {
        "transcript": "Estima este proyecto",
        "project_type": ProjectType.WEB_SAAS,
        "detail_level": DetailLevel.MEDIUM,
        "output_format": OutputFormat.LINE_ITEMS,
    }
    return TurnRequest(**{**values, **changes})  # type: ignore[arg-type]


def test_turn_has_no_attachments_by_default() -> None:
    assert make_turn().attachments == ()


def test_turn_repr_shows_neither_the_message_nor_the_attachments() -> None:
    turn = make_turn(attachments=(make_attachment(),))

    assert turn.attachments[0].filename == "propuesta.pdf"
    assert "Hermes" not in repr(turn)
    assert "propuesta.pdf" not in repr(turn)
    assert "Estima este proyecto" not in repr(turn)


def test_summary_of_a_pdf_has_no_text() -> None:
    summary = make_attachment().summary()

    assert isinstance(summary, AttachmentSummary)
    assert summary.model_dump() == {
        "filename": "propuesta.pdf",
        "type": "pdf",
        "pages": 2,
        "pages_without_text": 0,
        "chars": 29,
    }


def test_summary_of_a_word_document_has_null_pages() -> None:
    attachment = make_attachment(
        filename="anexo.docx", type="docx", pages=None, pages_without_text=None
    )

    assert attachment.summary().model_dump() == {
        "filename": "anexo.docx",
        "type": "docx",
        "pages": None,
        "pages_without_text": None,
        "chars": 29,
    }
