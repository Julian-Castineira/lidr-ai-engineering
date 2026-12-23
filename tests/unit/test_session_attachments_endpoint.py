"""Adjuntos en el turno de una sesión, con el LLM simulado y documentos generados en memoria.

Cada test envía ficheros reales por HTTP (un formulario multipart sobre `ASGITransport`) y la
extracción es la de verdad: solo se sustituyen el LLM y, donde hace falta controlarlo, el reloj
del extractor. El cliente de pruebas está en `tests/session_api.py`.
"""

import json
import threading
from collections.abc import AsyncIterator, Sequence
from typing import Any

import anyio
import httpx
import pytest
from structlog.testing import capture_logs

from app.config import MAX_TURN_BODY_BYTES, Settings
from app.services.attachments import AttachmentExtractor, AttachmentFile
from tests import documents
from tests.conftest import HeldCall, make_model_response
from tests.documents import MIB
from tests.session_api import (
    EMPTY_MEMORY,
    ESTIMATION,
    OTHER_TRANSCRIPT,
    PARAMS,
    SECOND_ESTIMATION,
    TRANSCRIPT,
    UNKNOWN_SESSION,
    Api,
    Serve,
    estimation,
    extraction,
    multipart_body,
    named,
)

pytestmark = pytest.mark.anyio

HERMES = "Integración con el ERP Hermes"
PDF = documents.text_pdf(HERMES)
SHORT = "Estima este proyecto"
PRIVATE_NAME = "ana-perez-contrato.pdf"
PRIVATE_TEXT = "Contrato de mantenimiento firmado por Ana Pérez"


def user_message(api: Api, query: int = 0) -> str:
    """Mensaje de usuario nuevo de una consulta de estimación."""
    content: str = api.estimation_queries()[query][-1]["content"]
    return content


def block(message: str) -> str:
    """Bloque de adjuntos de un mensaje de usuario."""
    assert message.startswith("<adjuntos>")
    return message[: message.index("</adjuntos>") + len("</adjuntos>")]


def contents(message: str) -> list[str]:
    """Texto de cada adjunto del bloque, tal como va en el prompt."""
    parts = block(message).split("<contenido>\n")[1:]
    return [part[: part.index("\n</contenido>")] for part in parts]


def rejection(response: httpx.Response) -> dict[str, Any]:
    """El único error de un 422 de adjuntos."""
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    assert len(detail) == 1
    error: dict[str, Any] = detail[0]
    assert "input" not in error
    assert error["msg"]
    return error


async def answered(api: Api, attachments: Sequence[tuple[str, bytes]], text: str = SHORT) -> Any:
    """Cuerpo de la respuesta 200 de un primer turno con esos adjuntos."""
    response = await api.turn(await api.create(), text, attachments=attachments)
    assert response.status_code == 200, response.text
    return response.json()


async def rejected(
    api: Api, attachments: Sequence[tuple[str, bytes]], text: str = SHORT
) -> dict[str, Any]:
    """Error de un primer turno rechazado por sus adjuntos, sin llamadas al LLM."""
    session_id = await api.create()
    error = rejection(await api.turn(session_id, text, attachments=attachments))
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0
    return error


class SteppingClock:
    """Reloj de prueba que avanza una cantidad fija en cada lectura."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class HeldClock:
    """Reloj que detiene cada extracción, dentro de su hilo, hasta que el test la suelta."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self._lock = threading.Lock()
        self._waiting: set[int] = set()

    def __call__(self) -> float:
        with self._lock:
            self._waiting.add(threading.get_ident())
        assert self.release.wait(timeout=10), "el test no soltó la extracción"
        return 0.0

    def held(self) -> int:
        with self._lock:
            return len(self._waiting)

    async def wait_held(self, count: int) -> None:
        with anyio.fail_after(10):
            while self.held() < count:
                await anyio.sleep(0.005)


class RecordingExtractor(AttachmentExtractor):
    """Extractor que anota los ficheros que recibe, para comprobar qué pasa con ellos después."""

    def __init__(self, settings: Settings) -> None:
        source = AttachmentExtractor.from_settings(settings)
        super().__init__(
            max_files=source.max_files,
            max_file_bytes=source.max_file_bytes,
            max_pages=source.max_pages,
            max_uncompressed_bytes=source.max_uncompressed_bytes,
            max_chars=source.max_chars,
            timeout_s=source.timeout_s,
        )
        self.received: list[AttachmentFile] = []

    async def extract(self, files: Sequence[AttachmentFile], *, transcript_chars: int) -> Any:
        self.received.extend(files)
        return await super().extract(files, transcript_chars=transcript_chars)


# --- Adjuntos opcionales en el turno -----------------------------------------------------------


async def test_turn_with_a_pdf_sends_its_text_and_the_transcript(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    session_id = await api.create()

    response = await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])

    assert (response.status_code, response.json()["turn"]) == (200, 1)
    assert response.json()["estimation"] == ESTIMATION
    (query,) = api.estimation_queries()
    # Un system prompt y un único mensaje de usuario, con el texto del PDF y la transcripción.
    assert [message["role"] for message in query] == ["system", "user"]
    message = query[1]["content"]
    assert HERMES in block(message)
    assert message.endswith(f"<transcripcion>\n{TRANSCRIPT}\n</transcripcion>")
    assert HERMES not in query[0]["content"]


async def test_turn_without_attachments_has_no_block(serve: Serve) -> None:
    api = serve(estimation(), extraction())

    response = await api.turn(await api.create())

    assert response.status_code == 200
    assert "adjunt" not in user_message(api)
    assert response.json()["attachments"] == []


async def test_several_attachments_keep_their_order(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    annex = documents.word_document("Anexo técnico: tres entornos")

    await answered(api, [("propuesta.pdf", PDF), ("anexo.docx", annex)])

    assert contents(user_message(api)) == [HERMES, "Anexo técnico: tres entornos"]
    assert '<adjunto indice="1">\n<fuente>propuesta.pdf (PDF, 1 página)</fuente>' in block(
        user_message(api)
    )
    assert '<adjunto indice="2">\n<fuente>anexo.docx (Word)</fuente>' in block(user_message(api))


@pytest.mark.parametrize("value", ["", "  \n "], ids=["vacío", "solo espacios"])
async def test_empty_text_value_in_the_field_is_a_turn_without_attachments(
    serve: Serve, value: str
) -> None:
    # Así envían el campo vacío Swagger UI y algunos clientes.
    api = serve(estimation(), extraction())

    response = await api.turn(await api.create(), parts=[("attachments", (None, value))])

    assert response.status_code == 200
    assert response.json()["attachments"] == []
    assert "adjunt" not in user_message(api)


async def test_file_part_without_name_or_content_is_a_turn_without_attachments(
    serve: Serve,
) -> None:
    # Así envía un navegador un campo de fichero sin seleccionar.
    api = serve(estimation(), extraction())

    response = await api.raw_turn(await api.create(), [("attachments", "", b"")])

    assert response.status_code == 200
    assert response.json()["attachments"] == []
    assert "adjunt" not in user_message(api)


async def test_attachment_is_still_in_the_history_on_the_next_turn(serve: Serve) -> None:
    api = serve(
        estimation(), extraction(), extraction(), estimation(SECOND_ESTIMATION), extraction()
    )
    session_id = await api.create()

    await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])
    second = await api.turn(session_id, "Seremos tres personas")

    assert (second.status_code, second.json()["attachments"]) == (200, [])
    first_query, second_query = api.estimation_queries()
    # El mensaje del primer turno viaja tal como se envió, con su bloque.
    assert second_query[1] == first_query[1]
    assert HERMES in block(second_query[1]["content"])
    assert "<adjuntos>" not in second_query[3]["content"]


# --- Texto de un PDF y de un documento Word ----------------------------------------------------


async def test_pdf_pages_come_in_order_with_their_counts(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())

    body = await answered(api, [("p.pdf", documents.text_pdf("Uno", "Dos", "Tres"))])

    assert contents(user_message(api)) == ["Uno\n\nDos\n\nTres"]
    (summary,) = body["attachments"]
    assert (summary["pages"], summary["pages_without_text"]) == (3, 0)


async def test_pdf_with_a_blank_page_reports_it(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())

    body = await answered(api, [("p.pdf", documents.text_pdf("Uno", "", "Tres"))])

    (summary,) = body["attachments"]
    assert (summary["pages"], summary["pages_without_text"]) == (3, 1)
    assert contents(user_message(api)) == ["Uno\n\nTres"]


async def test_word_paragraphs_and_tables_come_in_order(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    document = documents.word_document("Alcance", [["Módulo", "Horas"]], "Fin")

    await answered(api, [("anexo.docx", document)])

    assert contents(user_message(api)) == ["Alcance\nMódulo | Horas\nFin"]


async def test_whole_text_reaches_the_prompt(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    text = documents.sample_text(20_000)

    body = await answered(api, [("largo.pdf", documents.text_pdf(text))])

    assert contents(user_message(api)) == [text]
    assert body["attachments"][0]["chars"] == 20_000


# --- Mensaje del turno con adjuntos ------------------------------------------------------------


async def test_short_first_message_is_enough_with_an_attachment(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())

    response = await api.turn(await api.create(), SHORT, attachments=[("propuesta.pdf", PDF)])

    assert response.status_code == 200
    assert user_message(api).endswith(f"<transcripcion>\n{SHORT}\n</transcripcion>")


@pytest.mark.parametrize("transcript", ["", "   \n "], ids=["vacío", "solo espacios"])
async def test_empty_message_with_an_attachment_is_422_on_the_transcript(
    serve: Serve, transcript: str
) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, transcript, attachments=[("propuesta.pdf", PDF)])

    # El campo vacío lo rechaza el framework como ausente; el de espacios, el propio turno.
    assert response.status_code == 422
    (error,) = response.json()["detail"]
    assert error["loc"] == ["body", "transcript"]
    assert error.get("input") is None
    assert api.fake.calls == []


async def test_short_first_message_with_the_empty_field_needs_the_minimum(serve: Serve) -> None:
    api = serve()

    response = await api.turn(await api.create(), "a" * 49, parts=[("attachments", (None, ""))])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("string_too_short", ["body", "transcript"])
    assert error["ctx"] == {"min_length": 50}
    assert "50" in error["msg"]


# --- Tipo por extensión y firma ----------------------------------------------------------------


async def test_pdf_is_recognised_whatever_its_content_type(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())

    response = await api.turn(
        await api.create(), attachments=[("propuesta.PDF", PDF, "text/plain")]
    )

    assert response.status_code == 200
    (summary,) = response.json()["attachments"]
    assert (summary["filename"], summary["type"]) == ("propuesta.PDF", "pdf")


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("notas.txt", b"Notas de la reunion con el cliente"),
        ("informe.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64),
        ("propuesta.pdf", b"Esto es un fichero de texto, no un PDF"),
        ("propuesta.docx", PDF),
    ],
    ids=["txt", "doc", "texto llamado pdf", "pdf llamado docx"],
)
async def test_other_files_are_an_unsupported_type(
    serve: Serve, filename: str, content: bytes
) -> None:
    error = await rejected(serve(), [(filename, content)])

    assert (error["type"], error["loc"]) == (
        "attachment_unsupported_type",
        ["body", "attachments", 0],
    )
    assert "PDF" in error["msg"]
    assert ".docx" in error["msg"]
    assert "ctx" not in error


async def test_file_with_content_and_without_name_is_an_unsupported_type(serve: Serve) -> None:
    api = serve()

    response = await api.raw_turn(await api.create(), [("attachments", "", PDF)])

    error = rejection(response)
    assert (error["type"], error["loc"]) == (
        "attachment_unsupported_type",
        ["body", "attachments", 0],
    )
    assert api.fake.calls == []


# --- Número y tamaño ---------------------------------------------------------------------------


async def test_more_attachments_than_the_maximum_are_rejected(serve: Serve) -> None:
    error = await rejected(serve(), [(f"documento-{index}.pdf", PDF) for index in range(4)])

    assert (error["type"], error["loc"]) == ("too_many_attachments", ["body", "attachments"])
    assert error["ctx"] == {"max_files": 3}
    assert "3" in error["msg"]


async def test_attachment_over_the_maximum_size_is_rejected(serve: Serve) -> None:
    too_large = documents.text_pdf(HERMES, pad_to=5 * MIB + 1)

    error = await rejected(serve(), [("grande.pdf", too_large)])

    assert (error["type"], error["loc"]) == ("attachment_too_large", ["body", "attachments", 0])
    assert error["ctx"] == {"max_bytes": 5 * MIB}
    assert "5 MiB" in error["msg"]


async def test_attachment_over_one_mebibyte_is_not_a_field_too_large(serve: Serve) -> None:
    # El máximo de 1 MiB por campo del formulario no se aplica a los ficheros.
    api = serve(estimation(), extraction(), extraction())

    body = await answered(api, [("anexos.pdf", documents.text_pdf(HERMES, pad_to=2 * MIB))])

    assert contents(user_message(api)) == [HERMES]
    assert body["attachments"][0]["chars"] == len(HERMES)


async def test_empty_attachment_is_rejected(serve: Serve) -> None:
    error = await rejected(serve(), [("vacio.pdf", b"")])

    assert (error["type"], error["loc"]) == ("attachment_empty", ["body", "attachments", 0])


async def test_service_without_attachments_says_so_and_still_takes_turns(
    serve: Serve, settings: Settings
) -> None:
    api = serve(
        estimation(), extraction(), config=settings.model_copy(update={"attachments_max_files": 0})
    )
    session_id = await api.create()

    with_pdf = await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])
    without = await api.turn(session_id)

    error = rejection(with_pdf)
    assert (error["type"], error["loc"]) == ("too_many_attachments", ["body", "attachments"])
    assert error["ctx"] == {"max_files": 0}
    assert "no admite adjuntos" in error["msg"]
    assert (without.status_code, without.json()["turn"]) == (200, 1)


# --- Un caso por cada rechazo de la extracción -------------------------------------------------


async def test_encrypted_pdf_is_rejected(serve: Serve) -> None:
    for protected in (
        documents.pdf_with_open_password(),
        documents.pdf_with_permissions_password(),
    ):
        error = await rejected(serve(), [("protegido.pdf", protected)])

        assert (error["type"], error["loc"]) == (
            "attachment_encrypted",
            ["body", "attachments", 0],
        )
        assert "protegido" in error["msg"] or "cifrado" in error["msg"]
        assert "ctx" not in error


async def test_pdf_with_too_many_pages_is_rejected(serve: Serve, settings: Settings) -> None:
    api = serve(config=settings.model_copy(update={"attachments_max_pages": 2}))

    error = await rejected(api, [("largo.pdf", documents.text_pdf("Uno", "Dos", "Tres"))])

    assert (error["type"], error["loc"]) == (
        "attachment_too_many_pages",
        ["body", "attachments", 0],
    )
    assert error["ctx"] == {"max_pages": 2}


async def test_damaged_pdf_is_unreadable_without_the_library_message(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, attachments=[("propuesta.pdf", documents.damaged_pdf())])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("attachment_unreadable", ["body", "attachments", 0])
    assert "ctx" not in error
    # Ni el nombre de la biblioteca ni el de sus errores.
    for library_text in ("pypdf", "PdfReadError", "PdfStreamError", "EOF", "xref", "trailer"):
        assert library_text not in response.text
    assert api.fake.calls == []


async def test_word_package_too_large_is_rejected(serve: Serve) -> None:
    error = await rejected(serve(), [("informe.docx", documents.docx_declaring(20 * MIB))])

    assert (error["type"], error["loc"]) == (
        "attachment_package_too_large",
        ["body", "attachments", 0],
    )
    assert error["ctx"] == {"max_bytes": 10 * MIB}


async def test_zip_that_is_not_a_word_document_is_unreadable(serve: Serve) -> None:
    error = await rejected(serve(), [("informe.docx", documents.zip_with_text_file())])

    assert error["type"] == "attachment_unreadable"


async def test_document_without_text_may_be_scanned(serve: Serve) -> None:
    for name, data in (
        ("escaneado.pdf", documents.text_pdf("", "")),
        ("vacio.docx", documents.word_document()),
    ):
        error = await rejected(serve(), [(name, data)])

        assert (error["type"], error["loc"]) == ("attachment_no_text", ["body", "attachments", 0])
        assert "escaneado" in error["msg"]


async def test_attachment_that_does_not_fit_the_budget_is_rejected(serve: Serve) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()
    await api.turn(session_id)
    document = documents.text_pdf(documents.sample_text(45_000))

    response = await api.turn(session_id, "a" * 20_000, attachments=[("largo.pdf", document)])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("attachments_too_long", ["body", "attachments", 0])
    assert error["ctx"] == {"max_length": 60_000}
    assert "60000" in error["msg"]
    # Sin llamadas nuevas al LLM, y la sesión no cambia.
    assert len(api.fake.calls) == 2
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["history_turns"]) == (1, 1)


async def test_attachment_that_fits_exactly_is_sent_whole(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    text = documents.sample_text(40_000)

    body = await answered(api, [("justo.pdf", documents.text_pdf(text))], "a" * 20_000)

    assert contents(user_message(api)) == [text]
    assert body["attachments"][0]["chars"] == 40_000


async def test_attachments_that_add_up_too_much_point_at_the_one_that_overflows(
    serve: Serve,
) -> None:
    document = documents.text_pdf(documents.sample_text(35_000))

    error = await rejected(serve(), [("uno.pdf", document), ("dos.pdf", document)], "b" * 20)

    assert (error["type"], error["loc"]) == ("attachments_too_long", ["body", "attachments", 1])


async def test_text_that_grows_when_escaped_counts_escaped(serve: Serve) -> None:
    document = documents.word_document(*["<" * 2_000] * 10)

    error = await rejected(serve(), [("simbolos.docx", document)])

    assert error["type"] == "attachments_too_long"
    assert "<<<<" not in json.dumps(error)


async def test_extraction_over_its_deadline_is_a_timeout(serve: Serve, settings: Settings) -> None:
    # Seis segundos por lectura del reloj: la segunda comprobación ya pasa de los diez.
    extractor = AttachmentExtractor.from_settings(settings, clock=SteppingClock(6.0))

    error = await rejected(serve(extractor=extractor), [("lento.pdf", PDF)])

    assert (error["type"], error["loc"]) == ("attachment_timeout", ["body", "attachments", 0])
    assert error["ctx"] == {"timeout_s": 10.0}
    assert "10 segundos" in error["msg"]


# --- Errores sin contenido ---------------------------------------------------------------------


async def test_error_points_at_the_attachment_by_its_position(serve: Serve) -> None:
    too_large = documents.text_pdf(HERMES, pad_to=5 * MIB + 1)

    error = await rejected(serve(), [("uno.pdf", PDF), ("dos.pdf", too_large)])

    assert set(error) == {"type", "loc", "msg", "ctx"}
    assert (error["type"], error["loc"]) == ("attachment_too_large", ["body", "attachments", 1])


async def test_empty_text_value_does_not_count_for_the_position(serve: Serve) -> None:
    api = serve()

    response = await api.turn(
        await api.create(),
        parts=[
            ("attachments", (None, "")),
            ("attachments", ("uno.pdf", PDF)),
            ("attachments", (None, "")),
            ("attachments", ("notas.txt", b"Notas de la reunion")),
        ],
    )

    error = rejection(response)
    assert (error["type"], error["loc"]) == (
        "attachment_unsupported_type",
        ["body", "attachments", 1],
    )


async def test_rejection_has_neither_the_name_nor_the_content(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()
    document = documents.text_pdf(PRIVATE_TEXT, "Segunda", "Tercera")
    config_error = await api.turn(session_id, attachments=[(PRIVATE_NAME, document)] * 4)
    not_a_pdf = await api.turn(
        session_id, attachments=[(PRIVATE_NAME, f"%PDF-1.4 {PRIVATE_TEXT}".encode())]
    )

    for response in (config_error, not_a_pdf):
        rejection(response)
        assert "ana-perez-contrato" not in response.text
        assert "Ana Pérez" not in response.text


async def test_rejected_turn_leaves_the_session_untouched(serve: Serve) -> None:
    api = serve(
        estimation(), extraction(), extraction(), estimation(SECOND_ESTIMATION), extraction()
    )
    session_id = await api.create()
    await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])

    rejected_turn = await api.turn(session_id, SHORT, attachments=[("notas.txt", b"Notas")])
    after = await api.turn(session_id, "Seremos tres personas")

    rejection(rejected_turn)
    assert (after.status_code, after.json()["turn"]) == (200, 2)
    # El turno siguiente lleva el mismo historial que habría llevado sin el rechazo.
    first_query, second_query = api.estimation_queries()
    assert second_query[1:3] == [first_query[1], {"role": "assistant", "content": ESTIMATION}]
    assert len(second_query) == 4


async def test_two_invalid_attachments_give_a_single_error(serve: Serve) -> None:
    error = await rejected(serve(), [("notas.txt", b"Notas"), ("vacio.pdf", b"")])

    # El primero que se encuentra, en el orden de envío.
    assert (error["type"], error["loc"]) == (
        "attachment_unsupported_type",
        ["body", "attachments", 0],
    )


# --- Ficheros fuera de su campo ----------------------------------------------------------------


async def test_file_in_the_transcript_field_is_misplaced(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(
        session_id, omit="transcript", parts=[("transcript", ("acta.pdf", PDF))]
    )

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("attachment_misplaced", ["body", "transcript"])
    assert "attachments" in error["msg"]
    assert "acta.pdf" not in response.text
    assert api.fake.calls == []


async def test_file_in_an_unknown_field_is_misplaced_instead_of_ignored(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    response = await api.turn(session_id, parts=[("file", ("propuesta.pdf", PDF))])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("attachment_misplaced", ["body", "attachments"])
    # Ni el nombre del campo desconocido ni el del fichero.
    assert "file" not in json.dumps(error["loc"])
    assert '"file"' not in response.text
    assert "propuesta.pdf" not in response.text
    assert api.fake.calls == []


async def test_text_in_the_attachments_field_is_not_a_file(serve: Serve) -> None:
    api = serve()

    response = await api.turn(await api.create(), parts=[("attachments", (None, "hola"))])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("attachment_not_a_file", ["body", "attachments"])
    assert "hola" not in response.text
    assert api.fake.calls == []


# --- Tamaño máximo del cuerpo ------------------------------------------------------------------


def big_form() -> tuple[bytes, str]:
    """Formulario de un turno válido con un fichero que lo lleva por encima de los 32 MiB."""
    form = [
        (name, None, value.encode()) for name, value in {"transcript": TRANSCRIPT, **PARAMS}.items()
    ]
    return multipart_body(
        [*form, ("attachments", "grande.pdf", b"%PDF-1.4\n" + b"0" * MAX_TURN_BODY_BYTES)]
    )


async def chunks(data: bytes, size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    """Cuerpo enviado por trozos: la petición no declara su tamaño."""
    for start in range(0, len(data), size):
        yield data[start : start + size]


async def test_declared_body_over_the_maximum_is_413(serve: Serve) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()
    body, content_type = multipart_body([("transcript", None, TRANSCRIPT.encode())])

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        content=body,
        headers={"content-type": content_type, "content-length": str(MAX_TURN_BODY_BYTES + 1)},
    )

    assert response.status_code == 413
    assert api.fake.calls == []
    assert (await api.state(session_id)).json()["turn_count"] == 0


async def test_body_over_the_maximum_wins_over_the_unknown_session(serve: Serve) -> None:
    api = serve()
    body, content_type = big_form()

    response = await api.client.post(
        f"/api/v1/sessions/{UNKNOWN_SESSION}/estimate",
        content=body,
        headers={"content-type": content_type},
    )

    assert response.status_code == 413


async def test_form_over_the_maximum_without_a_declared_size_is_413(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()
    body, content_type = big_form()

    response = await api.client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        content=chunks(body),
        headers={"content-type": content_type},
    )

    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert api.fake.calls == []


async def test_declared_json_body_over_the_maximum_is_413_not_400(serve: Serve) -> None:
    api = serve()

    response = await api.client.post(
        f"/api/v1/sessions/{await api.create()}/estimate",
        content=b'{"transcript": "hola"}',
        headers={
            "content-type": "application/json",
            "content-length": str(MAX_TURN_BODY_BYTES + 1),
        },
    )

    assert response.status_code == 413


async def test_json_body_over_the_maximum_without_a_declared_size_is_400(serve: Serve) -> None:
    # Un cuerpo que no es un formulario no se lee: se rechaza por lo que es, no por lo que pesa.
    api = serve()
    body = b'{"transcript": "' + b"a" * MAX_TURN_BODY_BYTES + b'"}'

    response = await api.client.post(
        f"/api/v1/sessions/{await api.create()}/estimate",
        content=chunks(body),
        headers={"content-type": "application/json"},
    )

    assert "content-length" not in response.request.headers
    assert response.status_code == 400


async def test_turn_with_the_largest_valid_attachments_fits_in_the_body(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    largest = documents.text_pdf(HERMES, pad_to=5 * MIB)

    response = await api.turn(
        await api.create(), attachments=[(f"anexo-{index}.pdf", largest) for index in range(3)]
    )

    assert response.status_code == 200
    assert len(response.json()["attachments"]) == 3


# --- Orden de las comprobaciones ---------------------------------------------------------------


async def test_unknown_session_wins_over_any_attachment_check(serve: Serve) -> None:
    api = serve()

    invalid_type = await api.turn(UNKNOWN_SESSION, attachments=[("notas.txt", b"Notas")])
    misplaced = await api.turn(
        UNKNOWN_SESSION, omit="transcript", parts=[("transcript", ("acta.pdf", PDF))]
    )

    for response in (invalid_type, misplaced):
        assert response.status_code == 404
        assert response.json()["detail"]["error_type"] == "session_not_found"


async def test_misplaced_file_wins_over_a_missing_field(serve: Serve) -> None:
    api = serve()

    response = await api.turn(
        await api.create(), omit="detail_level", parts=[("file", ("propuesta.pdf", PDF))]
    )

    assert rejection(response)["type"] == "attachment_misplaced"


async def test_transcript_rules_win_over_the_text_in_the_attachments_field(serve: Serve) -> None:
    api = serve()

    response = await api.turn(await api.create(), "a" * 49, parts=[("attachments", (None, "hola"))])

    error = rejection(response)
    assert (error["type"], error["loc"]) == ("string_too_short", ["body", "transcript"])


async def test_text_in_the_field_wins_over_an_invalid_file(serve: Serve) -> None:
    api = serve()

    response = await api.turn(
        await api.create(),
        parts=[("attachments", ("notas.txt", b"Notas")), ("attachments", (None, "hola"))],
    )

    assert rejection(response)["type"] == "attachment_not_a_file"


async def test_invalid_attachment_on_a_busy_session_is_422_not_409(serve: Serve) -> None:
    held = HeldCall(estimation())
    api = serve(held, extraction())
    session_id = await api.create()

    async def first_turn() -> None:
        await api.turn(session_id)

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(first_turn)
            await held.started.wait()
            response = await api.turn(session_id, SHORT, attachments=[("notas.txt", b"Notas")])
            held.release()

    assert rejection(response)["type"] == "attachment_unsupported_type"


# --- Resumen en la respuesta y nombre saneado --------------------------------------------------


async def test_response_summarises_the_attachments_in_order(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    proposal = documents.text_pdf("Alcance: migración & pruebas <QA>", "Segunda página")
    annex = documents.word_document("Anexo técnico")

    body = await answered(api, [("propuesta.pdf", proposal), ("anexo.docx", annex)])

    in_the_prompt = contents(user_message(api))
    assert in_the_prompt[0] == "Alcance: migración &amp; pruebas &lt;QA&gt;\n\nSegunda página"
    assert body["attachments"] == [
        {
            "filename": "propuesta.pdf",
            "type": "pdf",
            "pages": 2,
            "pages_without_text": 0,
            "chars": len(in_the_prompt[0]),
        },
        {
            "filename": "anexo.docx",
            "type": "docx",
            "pages": None,
            "pages_without_text": None,
            "chars": len(in_the_prompt[1]),
        },
    ]


async def test_same_turn_with_the_same_pdf_is_served_by_the_cache(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    first_session, second_session = await api.create(), await api.create()

    first = await api.turn(first_session, attachments=[("propuesta.pdf", PDF)])
    second = await api.turn(second_session, attachments=[("propuesta.pdf", PDF)])

    assert (first.json()["cache_hit"], second.json()["cache_hit"]) == (False, True)
    assert second.json()["attachments"] == first.json()["attachments"]
    assert second.json()["attachments"][0]["filename"] == "propuesta.pdf"
    assert len(api.estimation_queries()) == 1


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        ('..\\..\\informes/Plan <v2> & "anexos".pdf', "Plan v2 anexos.pdf"),
        ("propuesta año 2027.pdf", "propuesta año 2027.pdf"),
        ("<>.pdf", "adjunto.pdf"),
    ],
    ids=["ruta y símbolos", "letras acentuadas", "nombre que queda vacío"],
)
async def test_filename_is_sanitized_in_the_response_and_in_the_prompt(
    serve: Serve, sent: str, expected: str
) -> None:
    api = serve(estimation(), extraction(), extraction())

    # Escrito a mano, con las comillas y las barras escapadas como en una cabecera: httpx las
    # sustituiría por otra cosa antes de enviarlas.
    escaped = sent.replace("\\", "\\\\").replace('"', '\\"')
    response = await api.raw_turn(await api.create(), [("attachments", escaped, PDF)])

    assert response.status_code == 200, response.text
    assert response.json()["attachments"][0]["filename"] == expected
    assert f"<fuente>{expected} (PDF, 1 página)</fuente>" in block(user_message(api))


async def test_long_filename_is_cut_keeping_its_extension(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    document = documents.word_document("Anexo técnico")

    body = await answered(api, [("a" * 295 + ".docx", document)])

    filename = body["attachments"][0]["filename"]
    assert (len(filename), filename[-5:]) == (100, ".docx")


# --- Ficheros no conservados -------------------------------------------------------------------


async def test_session_state_has_no_text_or_name_of_the_attachment(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    session_id = await api.create()
    await api.turn(session_id, attachments=[("propuesta-hermes.pdf", PDF)])

    state = await api.state(session_id)

    assert state.json()["turn_count"] == 1
    assert HERMES not in state.text
    assert "Hermes" not in state.text
    assert "propuesta-hermes" not in state.text


async def test_rejected_turn_with_attachments_does_not_change_the_history(serve: Serve) -> None:
    api = serve(estimation(), extraction())
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, SHORT, attachments=[("vacio.pdf", b"")])

    rejection(response)
    state = (await api.state(session_id)).json()
    assert (state["turn_count"], state["history_turns"]) == (1, 1)


async def test_attachment_leaves_with_its_turn_when_the_window_drops_it(
    serve: Serve, settings: Settings
) -> None:
    # El primer turno lleva adjuntos: su memoria se extrae en dos consultas.
    follow_ups = [item for _ in range(3) for item in (estimation(), extraction())]
    responses = [estimation(), extraction(), extraction(), *follow_ups]
    api = serve(*responses, config=settings.model_copy(update={"session_max_turns": 2}))
    session_id = await api.create()

    await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])
    for text in ("Seremos tres personas", "Con dos entornos", "Sin aplicación móvil"):
        assert (await api.turn(session_id, text)).status_code == 200

    queries = api.estimation_queries()
    assert HERMES in queries[1][1]["content"]
    fourth = "\n".join(message["content"] for message in queries[3][1:])
    assert "<adjuntos>" not in fourth
    assert HERMES not in fourth


async def test_uploaded_files_are_closed_when_the_request_ends(
    serve: Serve, settings: Settings
) -> None:
    extractor = RecordingExtractor(settings)
    api = serve(estimation(), extraction(), extraction(), extractor=extractor)
    session_id = await api.create()

    accepted = await api.turn(session_id, attachments=[("propuesta.pdf", PDF)])
    refused = await api.turn(
        session_id, SHORT, attachments=[("otra.pdf", PDF), ("dañado.pdf", documents.damaged_pdf())]
    )

    assert (accepted.status_code, refused.status_code) == (200, 422)
    # Los ficheros temporales de la subida no sobreviven a la petición, se acepte o no.
    assert len(extractor.received) == 3
    assert all(file.stream.closed for file in extractor.received)


# --- Registro ----------------------------------------------------------------------------------


async def test_accepted_turn_logs_the_extraction_without_name_or_text(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())
    session_id = await api.create()
    document = documents.text_pdf(PRIVATE_TEXT, "Segunda página")

    with capture_logs() as events:
        response = await api.turn(session_id, attachments=[(PRIVATE_NAME, document)])

    assert response.status_code == 200
    (extracted,) = named(events, "session_attachments_extracted")
    assert (extracted["files"], extracted["types"], extracted["pages"]) == (1, ["pdf"], 2)
    assert extracted["bytes"] == len(document)
    assert extracted["chars"] == response.json()["attachments"][0]["chars"]
    assert extracted["duration_ms"] >= 0
    assert named(events, "session_attachments_rejected") == []
    logged = repr(events)
    assert "ana-perez-contrato" not in logged
    assert "Ana Pérez" not in logged


async def test_rejected_turn_logs_the_reason_and_the_position(serve: Serve) -> None:
    api = serve()
    session_id = await api.create()

    with capture_logs() as events:
        await api.turn(
            session_id,
            SHORT,
            attachments=[
                ("propuesta.pdf", PDF),
                (PRIVATE_NAME, documents.pdf_with_open_password()),
            ],
        )

    (event,) = named(events, "session_attachments_rejected")
    assert event["log_level"] == "warning"
    assert (event["reason"], event["index"]) == ("attachment_encrypted", 1)
    assert "error" not in event
    assert named(events, "session_attachments_extracted") == []
    assert "ana-perez-contrato" not in repr(events)


async def test_unreadable_attachment_logs_the_error_class_and_not_its_message(
    serve: Serve,
) -> None:
    api = serve()
    damaged = b"%PDF-1.4\n" + f"{PRIVATE_TEXT} ".encode() * 50

    with capture_logs() as events:
        response = await api.turn(await api.create(), SHORT, attachments=[(PRIVATE_NAME, damaged)])

    assert rejection(response)["type"] == "attachment_unreadable"
    (event,) = named(events, "session_attachments_rejected")
    assert (event["reason"], event["index"]) == ("attachment_unreadable", 0)
    # El nombre de la clase de la excepción, nunca su mensaje.
    assert event["error"].isidentifier()
    assert set(event) == {"event", "log_level", "reason", "index", "error"}
    logged = repr(events)
    assert "ana-perez-contrato" not in logged
    assert "Ana Pérez" not in logged


async def test_misplaced_file_is_logged_without_a_position(serve: Serve) -> None:
    api = serve()

    with capture_logs() as events:
        await api.turn(await api.create(), parts=[("fichero-de-ana", (PRIVATE_NAME, PDF))])

    (event,) = named(events, "session_attachments_rejected")
    assert (event["reason"], event["index"]) == ("attachment_misplaced", None)
    assert "ana" not in repr(events)


async def test_turn_without_attachments_logs_neither_event(serve: Serve) -> None:
    api = serve(estimation(), extraction())

    with capture_logs() as events:
        await api.turn(await api.create(), parts=[("attachments", (None, ""))])

    assert named(events, "session_attachments_extracted") == []
    assert named(events, "session_attachments_rejected") == []


# --- Sin bloquear el servicio ------------------------------------------------------------------


async def test_turn_without_attachments_does_not_wait_for_the_extractions(
    serve: Serve, settings: Settings
) -> None:
    clock = HeldClock()
    extractor = AttachmentExtractor.from_settings(settings, clock=clock)
    # El turno sin adjuntos, y después los dos con adjuntos, con dos extracciones cada uno.
    with_a_pdf = [estimation(), extraction(), extraction()]
    api = serve(estimation(), extraction(), *with_a_pdf, *with_a_pdf, extractor=extractor)
    busy = [await api.create(), await api.create()]
    free = await api.create()
    finished: list[httpx.Response] = []

    async def turn_with_a_pdf(session_id: str, text: str) -> None:
        finished.append(await api.turn(session_id, text, attachments=[("propuesta.pdf", PDF)]))

    with anyio.fail_after(20):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(turn_with_a_pdf, busy[0], TRANSCRIPT)
            tasks.start_soon(turn_with_a_pdf, busy[1], OTHER_TRANSCRIPT)
            # Las dos extracciones que el servicio admite a la vez están detenidas en su hilo.
            await clock.wait_held(2)
            response = await api.turn(free, "Un turno sin adjuntos que no debe esperar a nadie.")
            assert finished == []
            clock.release.set()

    assert (response.status_code, response.json()["turn"]) == (200, 1)
    assert [item.status_code for item in finished] == [200, 200]


# --- Memoria del proyecto con adjuntos ---------------------------------------------------------
#
# Un turno con adjuntos hace dos consultas de extracción, las dos sobre la memoria anterior al
# turno: la del mensaje y después la de los adjuntos, que solo añade. El guion del LLM simulado
# las lleva en ese orden, tras la estimación.

LARAVEL = "El backend se hará con Laravel"
LARAVEL_PDF = [("propuesta.pdf", documents.text_pdf(LARAVEL))]
FULL_MEMORY: dict[str, Any] = {
    "project_name": "Atlas",
    "assumed_team_size": 4,
    "mentioned_technologies": ["React", "Django"],
    "agreed_scope": "Portal de clientes para consultar pedidos.",
    "explicit_constraints": ["Entrega antes de marzo"],
    "rejected_options": ["Rails"],
}
# Lo que fija el usuario en el primer turno de una sesión para dejar la memoria así.
FULL_MEMORY_FACTS: dict[str, Any] = {
    "project_name": "Atlas",
    "assumed_team_size": 4,
    "technologies_added": ["React", "Django"],
    "agreed_scope": "Portal de clientes para consultar pedidos.",
    "constraints_added": ["Entrega antes de marzo"],
    "options_rejected": ["Rails"],
}


def extraction_queries(api: Api) -> list[list[dict[str, str]]]:
    """Mensajes de las consultas de extracción (las que llevan un esquema), en orden."""
    return [call["messages"] for call in api.fake.calls if "response_format" in call]


async def session_with_memory(api: Api) -> str:
    """Sesión cuyo primer turno, sin adjuntos, deja la memoria como `FULL_MEMORY`."""
    session_id = await api.create()
    first = await api.turn(session_id)
    assert first.json()["project_metadata"] == FULL_MEMORY
    return session_id


async def test_facts_of_an_attachment_reach_the_project_memory(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction(technologies_added=["Laravel"]))

    body = await answered(api, LARAVEL_PDF)

    _, from_attachments = extraction_queries(api)
    assert LARAVEL in from_attachments[-1]["content"]
    assert body["project_metadata"]["mentioned_technologies"] == ["Laravel"]
    assert body["memory_updated"] is True


async def test_turn_with_attachments_makes_two_extraction_queries(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction(technologies_added=["Laravel"]))

    with capture_logs() as logs:
        await answered(api, LARAVEL_PDF)

    from_message, from_attachments = (query[-1]["content"] for query in extraction_queries(api))
    # La primera lleva solo el mensaje; la segunda, además, el bloque.
    assert "<adjuntos>" not in from_message
    assert LARAVEL not in from_message
    assert from_attachments.startswith("<adjuntos>")
    assert LARAVEL in block(from_attachments)
    for query in (from_message, from_attachments):
        assert f"<transcripcion>\n{SHORT}\n</transcripcion>" in query
    assert [event["source"] for event in named(logs, "session_memory_extracted")] == [
        "message",
        "attachments",
    ]


async def test_turn_with_attachments_makes_three_queries_to_the_llm(serve: Serve) -> None:
    api = serve(estimation(), extraction(), extraction())

    await answered(api, LARAVEL_PDF)

    first, *extractions = api.fake.calls
    assert "response_format" not in first
    assert len(extractions) == 2
    for call in extractions:
        assert call["response_format"]["json_schema"]["name"] == "memory_update"
        assert (call["max_tokens"], call["reasoning_effort"]) == (2_048, "low")


async def test_message_query_starts_from_the_memory_before_the_turn(serve: Serve) -> None:
    """La consulta con autoridad no lee nada de lo que aportan los adjuntos de su turno."""
    api = serve(
        estimation(),
        extraction(technologies_added=["React"]),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(technologies_added=["Laravel"]),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)

    assert response.json()["project_metadata"]["mentioned_technologies"] == ["Laravel", "React"]
    _, from_message, from_attachments = (query[-1]["content"] for query in extraction_queries(api))
    assert '"mentioned_technologies": ["React"]' in from_message
    assert "Laravel" not in from_message
    assert LARAVEL in from_attachments


async def test_attachments_query_starts_from_the_same_memory(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(technologies_added=["React"]),
        estimation(SECOND_ESTIMATION),
        extraction(assumed_team_size=3),
        extraction(),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "Seremos tres personas.", attachments=LARAVEL_PDF)

    assert response.json()["project_metadata"]["assumed_team_size"] == 3
    _, from_message, from_attachments = (query[-1]["content"] for query in extraction_queries(api))
    # Las dos parten de la memoria anterior al turno: la de los adjuntos no ve lo que el
    # mensaje acaba de fijar, que el código aplica antes que sus altas.
    for query in (from_message, from_attachments):
        assert '"mentioned_technologies": ["React"]' in query
        assert '"assumed_team_size": null' in query


async def test_turn_without_attachments_makes_one_extraction_query(serve: Serve) -> None:
    api = serve(estimation(), extraction(project_name="Atlas"))

    with capture_logs() as logs:
        response = await api.turn(await api.create())

    assert response.json()["project_metadata"]["project_name"] == "Atlas"
    (query,) = extraction_queries(api)
    assert "<adjuntos>" not in query[-1]["content"]
    assert [event["source"] for event in named(logs, "session_memory_extracted")] == ["message"]


async def test_extraction_queries_of_a_turn_with_an_attachment_do_not_see_the_estimation(
    serve: Serve,
) -> None:
    api = serve(estimation(), extraction(), extraction())

    await answered(api, LARAVEL_PDF)

    queries = extraction_queries(api)
    assert len(queries) == 2
    for system, user in ([message["content"] for message in query] for query in queries):
        assert ESTIMATION not in system
        assert ESTIMATION not in user
        assert LARAVEL not in system
        # La memoria vigente (vacía) y el mensaje del usuario en su bloque.
        assert '"project_name": null' in user
        assert f"<transcripcion>\n{SHORT}\n</transcripcion>" in user


async def test_values_taken_from_an_attachment_are_sanitized_and_bounded(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(),
        extraction(agreed_scope="s" * 900, technologies_added=["Lara<vel>\n8"]),
    )

    body = await answered(api, LARAVEL_PDF)

    memory = body["project_metadata"]
    assert memory["agreed_scope"] == "s" * 600
    assert memory["mentioned_technologies"] == ["Laravel 8"]


async def test_document_cannot_replace_or_remove_what_the_user_fixed(serve: Serve) -> None:
    """Aunque el modelo obedezca al documento, el código solo aplica las altas."""
    api = serve(
        estimation(),
        extraction(**FULL_MEMORY_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(
            project_name="Pirata",
            assumed_team_size=12,
            agreed_scope="Otro proyecto distinto.",
            technologies_removed=["React"],
            constraints_removed=["Entrega antes de marzo"],
            options_rejected=["Django"],
        ),
    )
    session_id = await session_with_memory(api)

    response = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)

    body = response.json()
    assert response.status_code == 200
    assert body["project_metadata"] == FULL_MEMORY
    assert body["memory_updated"] is False
    assert (await api.state(session_id)).json()["project_metadata"] == FULL_MEMORY


async def test_document_fills_what_is_empty(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(),
        extraction(
            project_name="Nébula",
            assumed_team_size=6,
            agreed_scope="Portal de reservas de salas.",
            technologies_added=["FastAPI"],
        ),
    )

    body = await answered(api, LARAVEL_PDF)

    assert body["project_metadata"] == {
        **EMPTY_MEMORY,
        "project_name": "Nébula",
        "assumed_team_size": 6,
        "agreed_scope": "Portal de reservas de salas.",
        "mentioned_technologies": ["FastAPI"],
    }


async def test_document_does_not_displace_the_technologies_of_a_full_list(serve: Serve) -> None:
    known = [f"Tecnología {index}" for index in range(1, 20)]
    api = serve(
        estimation(),
        extraction(technologies_added=known),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(technologies_added=["Primera", "Segunda", "Tercera"]),
    )
    session_id = await api.create()
    await api.turn(session_id)

    response = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)

    # Solo cabe una, y entra al principio: es la primera que se descartará.
    assert response.json()["project_metadata"]["mentioned_technologies"] == ["Primera", *known]


async def test_document_does_not_readopt_a_rejected_option(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**FULL_MEMORY_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(technologies_added=["Rails"]),
    )
    session_id = await session_with_memory(api)

    response = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)

    memory = response.json()["project_metadata"]
    assert memory["rejected_options"] == ["Rails"]
    assert memory["mentioned_technologies"] == ["React", "Django"]


async def test_document_does_not_replace_what_the_message_fixes(serve: Serve) -> None:
    api = serve(estimation(), extraction(assumed_team_size=3), extraction(assumed_team_size=6))

    body = await answered(api, LARAVEL_PDF, "Seremos tres personas, no seis.")

    assert body["project_metadata"]["assumed_team_size"] == 3


async def test_document_does_not_restore_the_constraint_the_message_removes(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**FULL_MEMORY_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(constraints_removed=["Entrega antes de marzo"]),
        extraction(constraints_added=["Entrega antes de marzo", "Cumplir el RGPD"]),
    )
    session_id = await session_with_memory(api)

    response = await api.turn(session_id, "Ya no hay fecha de entrega.", attachments=LARAVEL_PDF)

    assert response.json()["project_metadata"]["explicit_constraints"] == ["Cumplir el RGPD"]


async def test_document_does_not_adopt_the_technology_the_message_rejects(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(options_rejected=["Laravel"]),
        extraction(technologies_added=["Laravel"]),
    )

    body = await answered(api, LARAVEL_PDF, "No usaremos Laravel, diga lo que diga la propuesta.")

    memory = body["project_metadata"]
    assert memory["mentioned_technologies"] == []
    assert memory["rejected_options"] == ["Laravel"]


async def test_what_a_document_adds_goes_to_the_front_of_the_list(serve: Serve) -> None:
    api = serve(
        estimation(),
        extraction(**FULL_MEMORY_FACTS),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(technologies_added=["Laravel"], constraints_added=["Cumplir el RGPD"]),
    )
    session_id = await session_with_memory(api)

    response = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)

    memory = response.json()["project_metadata"]
    assert memory["mentioned_technologies"] == ["Laravel", "React", "Django"]
    assert memory["explicit_constraints"] == ["Cumplir el RGPD", "Entrega antes de marzo"]


async def test_user_addition_to_a_list_a_document_filled_discards_a_document_item(
    serve: Serve,
) -> None:
    from_document = [f"Tecnología {index}" for index in range(1, 19)]
    api = serve(
        estimation(),
        extraction(technologies_added=["React", "Django"]),
        estimation(SECOND_ESTIMATION),
        extraction(),
        extraction(technologies_added=from_document),
        estimation(),
        extraction(technologies_added=["Svelte"]),
    )
    session_id = await api.create()
    await api.turn(session_id)
    filled = await api.turn(session_id, "Adjunto el anexo del cliente.", attachments=LARAVEL_PDF)
    assert len(filled.json()["project_metadata"]["mentioned_technologies"]) == 20

    response = await api.turn(session_id, "El frontend será con Svelte.")

    assert response.json()["project_metadata"]["mentioned_technologies"] == [
        *from_document[1:],
        "React",
        "Django",
        "Svelte",
    ]


async def test_failed_extraction_of_the_attachments_keeps_the_one_of_the_message(
    serve: Serve,
) -> None:
    api = serve(estimation(), extraction(project_name="Atlas"), make_model_response("no es JSON"))

    with capture_logs() as logs:
        body = await answered(api, LARAVEL_PDF)

    assert body["project_metadata"]["project_name"] == "Atlas"
    (failed,) = named(logs, "session_memory_extraction_failed")
    assert (failed["source"], failed["reason"]) == ("attachments", "invalid_output")
    assert [event["source"] for event in named(logs, "session_memory_extracted")] == ["message"]


async def test_failed_extraction_of_the_message_keeps_the_one_of_the_attachments(
    serve: Serve,
) -> None:
    api = serve(
        estimation(),
        make_model_response("no es JSON"),
        extraction(technologies_added=["Laravel"]),
    )

    with capture_logs() as logs:
        body = await answered(api, LARAVEL_PDF)

    assert body["project_metadata"]["mentioned_technologies"] == ["Laravel"]
    assert body["memory_updated"] is True
    (failed,) = named(logs, "session_memory_extraction_failed")
    assert failed["source"] == "message"
