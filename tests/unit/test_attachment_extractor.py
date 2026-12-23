"""Extractor de adjuntos de un turno: límites, presupuesto, plazo y concurrencia, sin HTTP."""

import contextlib
import io
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import anyio
import pypdf
import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.prompts.loader import escape_attachment_text
from app.schemas.session import ExtractedAttachment
from app.services import attachments
from app.services.attachments import (
    MAX_CONCURRENT_EXTRACTIONS,
    SIGNATURE_WINDOW_BYTES,
    AttachmentError,
    AttachmentExtractor,
    AttachmentFile,
    ExtractedText,
    _deadline_watchdog,
    _DeadlineExceeded,
)
from tests import documents
from tests.documents import MIB

MAX_CHARS = 60_000
PROPOSAL = "Propuesta para Hermes\nAlcance: migración (fase 1) & pruebas <QA>"
MINUTES = "Acta de la reunión: tres personas y entrega en junio."


class StepClock:
    """Reloj que avanza una cantidad fija cada vez que se lee, y anota desde qué hilo."""

    def __init__(self, step: float = 0.0) -> None:
        self.now = 1000.0
        self.step = step
        self.threads: list[int] = []

    def __call__(self) -> float:
        self.threads.append(threading.get_ident())
        self.now += self.step
        return self.now


class RecordingStream(io.BytesIO):
    """Fichero en memoria que anota cada lectura y puede hacer avanzar un reloj al leerse entero."""

    def __init__(
        self,
        data: bytes,
        *,
        name: str = "",
        log: list[tuple[str, str, int]] | None = None,
        clock: StepClock | None = None,
        seconds: float = 0.0,
        head_seconds: float = 0.0,
    ) -> None:
        super().__init__(data)
        self.label = name
        self.log = log if log is not None else []
        self.clock = clock
        self.seconds = seconds
        self.head_seconds = head_seconds
        self.threads: list[int] = []

    def read(self, size: int | None = -1) -> bytes:
        whole = size is None or size < 0 or size > SIGNATURE_WINDOW_BYTES
        self.log.append((self.label, "entero" if whole else "firma", threading.get_ident()))
        self.threads.append(threading.get_ident())
        if self.clock is not None:
            self.clock.now += self.seconds if whole else self.head_seconds
        return super().read(size)


class ExplodingStream(io.BytesIO):
    """Fichero que no se debe leer: el rechazo tiene que llegar antes."""

    def read(self, size: int | None = -1) -> bytes:
        raise AssertionError("este fichero no debía leerse")

    def seek(self, offset: int, whence: int = 0) -> int:
        raise AssertionError("este fichero no debía leerse")


class BlockingStream(io.BytesIO):
    """Fichero cuya primera lectura se detiene, dentro del hilo, hasta que el test la suelta."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.entered = threading.Event()
        self.release = threading.Event()

    def read(self, size: int | None = -1) -> bytes:
        self.entered.set()
        assert self.release.wait(timeout=10), "el test no soltó la extracción"
        return super().read(size)


def make_extractor(
    *,
    max_files: int = 3,
    max_file_bytes: int = 5 * MIB,
    max_chars: int = MAX_CHARS,
    timeout_s: float = 10.0,
    clock: Callable[[], float] | None = None,
) -> AttachmentExtractor:
    return AttachmentExtractor(
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        max_pages=100,
        max_uncompressed_bytes=10 * MIB,
        max_chars=max_chars,
        timeout_s=timeout_s,
        clock=clock if clock is not None else StepClock(),
    )


def upload(name: str, data: bytes, **stream_options: Any) -> AttachmentFile:
    stream = RecordingStream(data, name=name, **stream_options)
    return AttachmentFile(filename=name, size=len(data), stream=stream)


def unread(name: str, size: int) -> AttachmentFile:
    return AttachmentFile(filename=name, size=size, stream=ExplodingStream())


def word(text: str) -> bytes:
    return documents.word_document(*text.split("\n"))


async def rejection(
    extractor: AttachmentExtractor, *files: AttachmentFile, transcript_chars: int = 0
) -> AttachmentError:
    with pytest.raises(AttachmentError) as exc_info:
        await extractor.extract(files, transcript_chars=transcript_chars)
    return exc_info.value


async def wait_until(condition: Callable[[], bool]) -> None:
    """Espera a que se cumpla la condición, cediendo el control al bucle de eventos."""
    with anyio.fail_after(10):
        while not condition():
            await anyio.sleep(0.005)


# --- Extracción correcta


@pytest.mark.anyio
async def test_pdf_and_word_come_back_in_order_with_their_data() -> None:
    extractor = make_extractor()
    pdf = documents.text_pdf(PROPOSAL, "", "Página tres")

    result = await extractor.extract(
        [upload("../ofertas/Propuesta <v2>.pdf", pdf), upload("Acta.DOCX", word(MINUTES))],
        transcript_chars=100,
    )

    first, second = result
    assert isinstance(result, tuple)
    assert first == ExtractedAttachment(
        filename="Propuesta v2.pdf",
        type="pdf",
        pages=3,
        pages_without_text=1,
        text=f"{PROPOSAL}\n\nPágina tres",
        chars=len(escape_attachment_text(f"{PROPOSAL}\n\nPágina tres")),
    )
    # El texto va sin escapar; `chars` cuenta lo que ocupará escapado.
    assert "& pruebas <QA>" in first.text
    assert first.chars == len(first.text) + len("amp;") + len("lt;") + len("gt;")
    assert second == ExtractedAttachment(
        filename="Acta.DOCX",
        type="docx",
        pages=None,
        pages_without_text=None,
        text=MINUTES,
        chars=len(MINUTES),
    )


@pytest.mark.anyio
async def test_without_files_nothing_is_extracted_logged_or_awaited() -> None:
    clock = StepClock()
    extractor = make_extractor(clock=clock)
    # Con las dos extracciones ocupadas, un turno sin adjuntos no espera.
    borrowers = [object() for _ in range(MAX_CONCURRENT_EXTRACTIONS)]
    for borrower in borrowers:
        await extractor.limiter.acquire_on_behalf_of(borrower)
    try:
        with capture_logs() as events, anyio.fail_after(1):
            result = await extractor.extract([], transcript_chars=100)
    finally:
        for borrower in borrowers:
            extractor.limiter.release_on_behalf_of(borrower)

    assert result == ()
    assert events == []
    assert clock.threads == []


def test_extractor_is_built_from_the_settings() -> None:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        ATTACHMENTS_MAX_FILES=2,
        ATTACHMENTS_MAX_FILE_BYTES=1000,
        ATTACHMENTS_MAX_PAGES=7,
        ATTACHMENTS_MAX_UNCOMPRESSED_BYTES=2000,
        ATTACHMENTS_TIMEOUT_S=2.5,
        ESTIMATION_MAX_TRANSCRIPTION_CHARS=30_000,
    )

    extractor = AttachmentExtractor.from_settings(settings)

    assert extractor.max_files == 2
    assert extractor.max_file_bytes == 1000
    assert extractor.max_pages == 7
    assert extractor.max_uncompressed_bytes == 2000
    assert extractor.max_chars == 30_000
    assert extractor.timeout_s == 2.5
    assert extractor.limiter.total_tokens == MAX_CONCURRENT_EXTRACTIONS == 2


# --- Comprobaciones sin leer ningún byte y sin esperar turno


@pytest.fixture
async def busy_extractor() -> AsyncIterator[AttachmentExtractor]:
    """Extractor con sus dos extracciones ocupadas: lo que deba esperar, no termina."""
    extractor = make_extractor()
    borrowers = [object() for _ in range(MAX_CONCURRENT_EXTRACTIONS)]
    for borrower in borrowers:
        await extractor.limiter.acquire_on_behalf_of(borrower)
    yield extractor
    for borrower in borrowers:
        extractor.limiter.release_on_behalf_of(borrower)


@pytest.mark.anyio
async def test_too_many_files_are_rejected_without_reading_or_waiting(
    busy_extractor: AttachmentExtractor,
) -> None:
    files = [unread(f"anexo-{index}.pdf", 1000) for index in range(4)]

    with anyio.fail_after(1):
        error = await rejection(busy_extractor, *files)

    assert (error.reason, error.index, error.limit) == ("too_many_attachments", None, 3)
    assert error.cause is None


@pytest.mark.anyio
async def test_any_file_is_too_many_when_attachments_are_disabled() -> None:
    error = await rejection(make_extractor(max_files=0), unread("propuesta.pdf", 1000))

    assert (error.reason, error.index, error.limit) == ("too_many_attachments", None, 0)


@pytest.mark.parametrize(
    ("name", "size", "reason", "limit"),
    [
        ("vacio.pdf", 0, "attachment_empty", None),
        ("grande.pdf", 5 * MIB + 1, "attachment_too_large", 5 * MIB),
        ("notas.txt", 1000, "attachment_unsupported_type", None),
        ("antiguo.doc", 1000, "attachment_unsupported_type", None),
        ("propuesta.pdf.exe", 1000, "attachment_unsupported_type", None),
        ("", 1000, "attachment_unsupported_type", None),
        # En un mismo fichero: vacío antes que tamaño, y tamaño antes que extensión.
        ("vacio.txt", 0, "attachment_empty", None),
        ("grande.txt", 5 * MIB + 1, "attachment_too_large", 5 * MIB),
    ],
)
@pytest.mark.anyio
async def test_cheap_checks_reject_without_reading_or_waiting(
    busy_extractor: AttachmentExtractor, name: str, size: int, reason: str, limit: int | None
) -> None:
    with anyio.fail_after(1):
        error = await rejection(busy_extractor, unread("valido.pdf", 1000), unread(name, size))

    assert (error.reason, error.index, error.limit) == (reason, 1, limit)
    assert error.cause is None


@pytest.mark.anyio
async def test_file_at_the_maximum_size_passes_the_cheap_checks() -> None:
    extractor = make_extractor(max_file_bytes=2000)
    data = documents.text_pdf("Texto", pad_to=2000)

    (attachment,) = await extractor.extract([upload("justo.pdf", data)], transcript_chars=0)

    assert attachment.text == "Texto"


@pytest.mark.anyio
async def test_first_invalid_file_wins_with_its_position(
    busy_extractor: AttachmentExtractor,
) -> None:
    error = await rejection(
        busy_extractor,
        unread("valido.pdf", 1000),
        unread("vacio.pdf", 0),
        unread("notas.txt", 1000),
    )

    assert (error.reason, error.index) == ("attachment_empty", 1)


@pytest.mark.anyio
async def test_count_is_checked_before_each_file(busy_extractor: AttachmentExtractor) -> None:
    files = [unread("vacio.pdf", 0)] + [unread(f"anexo-{index}.pdf", 1000) for index in range(3)]

    error = await rejection(busy_extractor, *files)

    assert error.reason == "too_many_attachments"


@pytest.mark.anyio
async def test_all_signatures_are_checked_before_extracting_any(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_args: object, **_kwargs: object) -> ExtractedText:
        raise AssertionError("no debe extraerse ningún fichero")

    monkeypatch.setattr(attachments, "extract_pdf", never)
    log: list[tuple[str, str, int]] = []
    valid = upload("valido.pdf", documents.text_pdf("Texto"), log=log)
    fake = upload("propuesta.pdf", b"Esto es un texto, no un PDF." * 100, log=log)

    error = await rejection(make_extractor(), valid, fake)

    assert (error.reason, error.index) == ("attachment_unsupported_type", 1)
    assert [(name, part) for name, part, _ in log] == [
        ("valido.pdf", "firma"),
        ("propuesta.pdf", "firma"),
    ]


@pytest.mark.anyio
async def test_word_with_password_is_not_a_package() -> None:
    # Un .docx protegido con contraseña es un contenedor OLE2, sin la firma de un ZIP.
    ole2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 2000

    error = await rejection(make_extractor(), upload("protegido.docx", ole2))

    assert (error.reason, error.index) == ("attachment_unsupported_type", 0)


# --- Rechazos de la extracción


@pytest.mark.anyio
async def test_extraction_error_carries_reason_position_limit_and_only_then_the_class() -> None:
    extractor = make_extractor()
    valid = documents.text_pdf("Texto")

    unreadable = await rejection(
        extractor, upload("a.pdf", valid), upload("roto.pdf", documents.damaged_pdf())
    )
    encrypted = await rejection(extractor, upload("c.pdf", documents.pdf_with_open_password()))
    many_pages = await rejection(extractor, upload("d.pdf", documents.text_pdf(*["x"] * 101)))
    package = await rejection(extractor, upload("e.docx", documents.docx_declaring(20 * MIB)))
    no_text = await rejection(extractor, upload("f.pdf", documents.text_pdf("", "")))

    assert (unreadable.reason, unreadable.index, unreadable.limit) == (
        "attachment_unreadable",
        1,
        None,
    )
    assert unreadable.cause is not None
    assert unreadable.cause.endswith("Error")
    assert unreadable.__cause__ is None
    assert (encrypted.reason, encrypted.index, encrypted.cause) == (
        "attachment_encrypted",
        0,
        None,
    )
    assert (many_pages.reason, many_pages.limit, many_pages.cause) == (
        "attachment_too_many_pages",
        100,
        None,
    )
    assert (package.reason, package.limit) == ("attachment_package_too_large", 10 * MIB)
    assert (no_text.reason, no_text.index, no_text.cause) == ("attachment_no_text", 0, None)


@pytest.mark.anyio
async def test_stream_longer_than_its_declared_size_is_too_large() -> None:
    # La subida dice medir menos de lo que entrega: no se lee más que el máximo.
    data = documents.text_pdf("Texto", pad_to=3000)
    lying = AttachmentFile(filename="propuesta.pdf", size=1000, stream=RecordingStream(data))

    error = await rejection(make_extractor(max_file_bytes=2000), lying)

    assert (error.reason, error.index, error.limit) == ("attachment_too_large", 0, 2000)


# --- Presupuesto de texto del turno


@pytest.mark.anyio
async def test_attachment_that_does_not_fit_the_budget_is_rejected() -> None:
    error = await rejection(
        make_extractor(),
        upload("propuesta.docx", word(documents.sample_text(45_000))),
        transcript_chars=20_000,
    )

    assert (error.reason, error.index, error.limit) == ("attachments_too_long", 0, MAX_CHARS)


@pytest.mark.anyio
async def test_attachment_that_fits_exactly_keeps_its_whole_text() -> None:
    text = documents.sample_text(40_000)

    (attachment,) = await make_extractor().extract(
        [upload("propuesta.docx", word(text))], transcript_chars=20_000
    )

    assert attachment.text == text
    assert attachment.chars == 40_000


@pytest.mark.anyio
async def test_attachments_that_add_up_too_much_are_rejected_at_the_one_that_overflows() -> None:
    log: list[tuple[str, str, int]] = []
    document = word(documents.sample_text(35_000))

    error = await rejection(
        make_extractor(),
        upload("uno.docx", document, log=log),
        upload("dos.docx", document, log=log),
        upload("tres.docx", document, log=log),
        transcript_chars=20,
    )

    assert (error.reason, error.index, error.limit) == ("attachments_too_long", 1, MAX_CHARS)
    # El tercero no llega a leerse entero.
    assert ("tres.docx", "entero") not in [(name, part) for name, part, _ in log]


@pytest.mark.anyio
async def test_text_that_grows_when_escaped_counts_escaped() -> None:
    error = await rejection(
        make_extractor(), upload("simbolos.docx", word("<" * 20_000)), transcript_chars=0
    )

    assert (error.reason, error.index) == ("attachments_too_long", 0)


# --- Plazo


@pytest.mark.anyio
async def test_second_page_that_exhausts_the_deadline_is_a_timeout() -> None:
    # 10 ms por lectura del reloj: el plazo de 10 segundos da para 1.000 comprobaciones. La
    # primera página pide unas decenas; la segunda, con 2.000 líneas, varios miles.
    first_page = "Resumen de la propuesta"
    second_page = "\n".join(f"Partida {index}" for index in range(2_000))

    alone = await make_extractor(clock=StepClock(0.01)).extract(
        [upload("resumen.pdf", documents.text_pdf(first_page))], transcript_chars=0
    )
    error = await rejection(
        make_extractor(clock=StepClock(0.01)),
        upload("propuesta.pdf", documents.text_pdf(first_page, second_page)),
    )

    assert alone[0].text == first_page
    assert (error.reason, error.index, error.limit) == ("attachment_timeout", 0, 10.0)
    assert error.cause is None
    assert error.__cause__ is None


@pytest.mark.anyio
async def test_deadline_is_shared_by_the_attachments_of_a_turn() -> None:
    # Cada fichero consume 6 segundos del reloj al leerse: el plazo de 10 vence en el segundo.
    clock = StepClock()
    pdf = documents.text_pdf("Texto")

    one = await make_extractor(clock=clock).extract(
        [upload("uno.pdf", pdf, clock=clock, seconds=6)], transcript_chars=0
    )
    error = await rejection(
        make_extractor(clock=clock),
        upload("uno.pdf", pdf, clock=clock, seconds=6),
        upload("dos.pdf", pdf, clock=clock, seconds=6),
    )

    assert len(one) == 1
    assert (error.reason, error.index, error.limit) == ("attachment_timeout", 1, 10.0)


@pytest.mark.anyio
async def test_single_page_that_never_ends_is_cut_by_the_real_clock() -> None:
    extractor = make_extractor(timeout_s=0.5, clock=time.monotonic)
    data = documents.pdf_repeating_form(2_000, 100_000)

    started = time.monotonic()
    error = await rejection(extractor, upload("bucle.pdf", data))

    assert (error.reason, error.index, error.limit) == ("attachment_timeout", 0, 0.5)
    assert time.monotonic() - started < 10


@pytest.mark.anyio
async def test_deadline_is_checked_before_each_file() -> None:
    # El plazo se agota mientras se comprueban las firmas: ningún fichero llega a extraerse.
    clock = StepClock()
    log: list[tuple[str, str, int]] = []
    pdf = documents.text_pdf("Texto")

    error = await rejection(
        make_extractor(clock=clock),
        upload("uno.pdf", pdf, log=log, clock=clock, head_seconds=11),
        upload("dos.pdf", pdf, log=log),
    )

    assert (error.reason, error.index) == ("attachment_timeout", 0)
    assert [part for _, part, _ in log] == ["firma", "firma"]


@pytest.mark.anyio
async def test_deadline_is_checked_after_each_file(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = StepClock()

    def slow(_data: bytes, **_options: object) -> ExtractedText:
        # Tarda 11 segundos sin pasar por ninguna comprobación interna.
        clock.now += 11
        return ExtractedText(text="Texto")

    monkeypatch.setattr(attachments, "extract_docx", slow)

    error = await rejection(make_extractor(clock=clock), upload("lento.docx", word("Texto")))

    assert (error.reason, error.index) == ("attachment_timeout", 0)


@pytest.mark.anyio
async def test_waiting_for_a_free_extraction_does_not_count() -> None:
    extractor = make_extractor(timeout_s=0.2, clock=time.monotonic)
    borrowers = [object() for _ in range(MAX_CONCURRENT_EXTRACTIONS)]
    for borrower in borrowers:
        await extractor.limiter.acquire_on_behalf_of(borrower)
    result: list[tuple[ExtractedAttachment, ...]] = []

    async def run() -> None:
        result.append(
            await extractor.extract(
                [upload("propuesta.pdf", documents.text_pdf("Texto"))], transcript_chars=0
            )
        )

    async with anyio.create_task_group() as group:
        group.start_soon(run)
        await wait_until(lambda: extractor.limiter.statistics().tasks_waiting == 1)
        # Espera más que el plazo antes de dejar sitio.
        await anyio.sleep(0.4)
        for borrower in borrowers:
            extractor.limiter.release_on_behalf_of(borrower)

    assert result[0][0].text == "Texto"


@pytest.mark.anyio
async def test_clock_is_only_read_inside_the_extraction_thread() -> None:
    clock = StepClock()

    await make_extractor(clock=clock).extract(
        [upload("propuesta.pdf", documents.text_pdf("Texto"))], transcript_chars=0
    )
    with pytest.raises(AttachmentError):
        await make_extractor(clock=clock).extract([unread("notas.txt", 10)], transcript_chars=0)

    assert clock.threads
    assert threading.get_ident() not in clock.threads


# --- Vigilante del plazo


@pytest.mark.anyio
async def test_library_work_without_checkpoints_is_cut_by_the_watchdog() -> None:
    # 40 fuentes con una tabla de 60.000 correspondencias: la biblioteca las prepara antes del
    # primer operador de la página, durante unos 20 segundos y sin pasar por ninguna
    # comprobación del plazo.
    extractor = make_extractor(timeout_s=0.5, clock=time.monotonic)
    data = documents.pdf_with_shared_font_map(40, 60_000)

    started = time.monotonic()
    error = await rejection(extractor, upload("fuentes.pdf", data))

    assert (error.reason, error.index, error.limit) == ("attachment_timeout", 0, 0.5)
    assert time.monotonic() - started < 10


@pytest.mark.anyio
async def test_library_loops_without_calls_do_not_hide_the_time_from_the_watchdog() -> None:
    # Cada fuente trae su tabla de 4 MiB tras el predictor TIFF: la biblioteca la recorre byte a
    # byte, en un bucle que no llama a ninguna función, y entre una tabla y la siguiente hay
    # pocos eventos de perfil (unos 2.000). El vigilante mide el tiempo en cada uno.
    table = 4 * MIB
    one = upload("una.pdf", documents.pdf_with_predicted_font_maps(1, table))
    started = time.monotonic()
    await make_extractor(timeout_s=60, clock=time.monotonic).extract([one], transcript_chars=0)
    one_table = time.monotonic() - started
    data = documents.pdf_with_predicted_font_maps(12, table)
    assert len(data) < 128 * 1024

    started = time.monotonic()
    error = await rejection(
        make_extractor(timeout_s=0.5, clock=time.monotonic), upload("tablas.pdf", data)
    )
    elapsed = time.monotonic() - started

    assert (error.reason, error.index, error.limit) == ("attachment_timeout", 0, 0.5)
    # El bucle en curso no se puede interrumpir: el corte llega al acabar esa tabla, no al
    # acabar las doce, que es lo que tarda la comprobación de después de la página.
    assert elapsed < 0.5 + 3 * one_table
    assert elapsed < 6 * one_table


@pytest.mark.anyio
async def test_extraction_thread_works_again_after_a_timeout() -> None:
    extractor = make_extractor(timeout_s=0.3, clock=time.monotonic)
    slow = upload("fuentes.pdf", documents.pdf_with_shared_font_map(40, 60_000))

    await rejection(extractor, slow)
    (attachment,) = await extractor.extract(
        [upload("propuesta.pdf", documents.text_pdf(PROPOSAL))], transcript_chars=0
    )

    assert attachment.text == PROPOSAL


def library_work(rounds: int) -> None:
    """Trabajo de una biblioteca de extracción: llamadas a una función de `pypdf`."""
    for _ in range(rounds):
        pypdf.PageRange(":")


def other_work(rounds: int) -> int:
    """Trabajo ajeno a las bibliotecas de extracción, como la maquinaria de Python."""

    def helper(value: int) -> int:
        return value + 1

    total = 0
    for _ in range(rounds):
        total = helper(total)
    return total


@pytest.fixture
def profile_sentinel() -> Iterator[Callable[..., None]]:
    """Función de perfil que el hilo tenía antes de extraer: debe volver a tenerla después."""

    def sentinel(_frame: object, _event: str, _arg: object) -> None:
        return None

    previous = sys.getprofile()
    sys.setprofile(sentinel)
    try:
        yield sentinel
    finally:
        sys.setprofile(previous)


def test_watchdog_raises_the_signal_once_real_time_is_over(
    profile_sentinel: Callable[..., None],
) -> None:
    with pytest.raises(_DeadlineExceeded), _deadline_watchdog(time.monotonic() - 1):
        library_work(1_000_000)

    assert sys.getprofile() is profile_sentinel


def test_watchdog_raises_at_the_first_library_call_after_the_deadline(
    profile_sentinel: Callable[..., None],
) -> None:
    # Una sola llamada basta: no espera a acumular un número de eventos.
    with pytest.raises(_DeadlineExceeded), _deadline_watchdog(time.monotonic() - 1):
        library_work(1)

    assert sys.getprofile() is profile_sentinel


def test_watchdog_stays_quiet_while_there_is_time(
    profile_sentinel: Callable[..., None],
) -> None:
    with _deadline_watchdog(time.monotonic() + 60):
        library_work(50_000)

    assert sys.getprofile() is profile_sentinel


def test_watchdog_only_raises_inside_the_extraction_libraries(
    profile_sentinel: Callable[..., None],
) -> None:
    # Vencido el plazo, el código ajeno a las bibliotecas de extracción termina sin señal: no
    # se corta la maquinaria de Python entre un candado y su `try`.
    with _deadline_watchdog(time.monotonic() - 1):
        assert other_work(200_000) == 200_000

    assert sys.getprofile() is profile_sentinel


def test_watchdog_restores_the_profile_function_after_another_error(
    profile_sentinel: Callable[..., None],
) -> None:
    with pytest.raises(ValueError, match="otro"), _deadline_watchdog(time.monotonic() + 60):
        raise ValueError("otro")

    assert sys.getprofile() is profile_sentinel


@pytest.mark.anyio
async def test_watchdog_does_not_read_the_injected_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = documents.text_pdf(PROPOSAL, "Página dos")

    async def clock_reads() -> int:
        clock = StepClock()
        await make_extractor(clock=clock).extract(
            [upload("propuesta.pdf", pdf)], transcript_chars=0
        )
        return len(clock.threads)

    watched = await clock_reads()
    # Sin el vigilante, el reloj inyectado se lee las mismas veces: las de las comprobaciones
    # cooperativas, que no dependen de cuántas funciones llame la biblioteca.
    monkeypatch.setattr(attachments, "_deadline_watchdog", lambda _limit: contextlib.nullcontext())

    assert await clock_reads() == watched
    assert watched > 0


# --- Concurrencia


@pytest.mark.anyio
async def test_third_extraction_waits_for_one_of_the_two_running() -> None:
    extractor = make_extractor()
    pdf = documents.text_pdf("Texto")
    streams = [BlockingStream(pdf) for _ in range(3)]
    done: list[int] = []

    async def run(index: int) -> None:
        file = AttachmentFile(filename="propuesta.pdf", size=len(pdf), stream=streams[index])
        await extractor.extract([file], transcript_chars=0)
        done.append(index)

    async with anyio.create_task_group() as group:
        group.start_soon(run, 0)
        group.start_soon(run, 1)
        await wait_until(lambda: streams[0].entered.is_set() and streams[1].entered.is_set())
        group.start_soon(run, 2)
        # El bucle de eventos sigue atendiendo tareas mientras los dos hilos están detenidos.
        await wait_until(lambda: extractor.limiter.statistics().tasks_waiting == 1)
        assert extractor.limiter.borrowed_tokens == 2
        assert not streams[2].entered.is_set()

        streams[0].release.set()
        await wait_until(streams[2].entered.is_set)
        assert done == [0]
        streams[1].release.set()
        streams[2].release.set()

    assert sorted(done) == [0, 1, 2]
    assert extractor.limiter.borrowed_tokens == 0


@pytest.mark.anyio
async def test_slot_is_released_when_the_extraction_ends_with_an_error() -> None:
    extractor = make_extractor()
    failing = [BlockingStream(b"Esto no es un PDF." * 100) for _ in range(2)]
    errors: list[str] = []

    async def run(stream: BlockingStream) -> None:
        file = AttachmentFile(filename="propuesta.pdf", size=1800, stream=stream)
        try:
            await extractor.extract([file], transcript_chars=0)
        except AttachmentError as exc:
            errors.append(exc.reason)

    async with anyio.create_task_group() as group:
        for stream in failing:
            group.start_soon(run, stream)
        await wait_until(lambda: all(stream.entered.is_set() for stream in failing))
        assert extractor.limiter.borrowed_tokens == 2
        for stream in failing:
            stream.release.set()

    assert errors == ["attachment_unsupported_type"] * 2
    assert extractor.limiter.borrowed_tokens == 0
    (attachment,) = await extractor.extract(
        [upload("propuesta.pdf", documents.text_pdf("Texto"))], transcript_chars=0
    )
    assert attachment.text == "Texto"


@pytest.mark.anyio
async def test_files_are_read_in_the_thread_in_order_and_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log: list[tuple[str, str, int]] = []
    real_pdf, real_docx = attachments.extract_pdf, attachments.extract_docx

    def logged(real: Callable[..., ExtractedText], name: str) -> Callable[..., ExtractedText]:
        def wrapper(data: bytes, **options: Any) -> ExtractedText:
            result = real(data, **options)
            log.append((name, "extraído", threading.get_ident()))
            return result

        return wrapper

    monkeypatch.setattr(attachments, "extract_pdf", logged(real_pdf, "pdf"))
    monkeypatch.setattr(attachments, "extract_docx", logged(real_docx, "docx"))

    await make_extractor().extract(
        [
            upload("uno.pdf", documents.text_pdf("Texto"), log=log),
            upload("dos.docx", word("Texto"), log=log),
        ],
        transcript_chars=0,
    )

    assert [(name, part) for name, part, _ in log] == [
        ("uno.pdf", "firma"),
        ("dos.docx", "firma"),
        ("uno.pdf", "entero"),
        ("pdf", "extraído"),
        ("dos.docx", "entero"),
        ("docx", "extraído"),
    ]
    threads = {thread for _, _, thread in log}
    assert len(threads) == 1
    assert threading.get_ident() not in threads


# --- Registro


@pytest.mark.anyio
async def test_extraction_is_logged_with_counts_and_no_names_or_text() -> None:
    clock = StepClock()
    pdf = documents.text_pdf(PROPOSAL, "", "Página tres")
    docx = word(MINUTES)
    files = [
        upload("ana-perez-propuesta.pdf", pdf, clock=clock, seconds=0.25),
        upload("acta.docx", docx, clock=clock, seconds=0.25),
    ]

    with capture_logs() as events:
        result = await make_extractor(clock=clock).extract(files, transcript_chars=0)

    assert events == [
        {
            "event": "session_attachments_extracted",
            "log_level": "info",
            "files": 2,
            "types": ["pdf", "docx"],
            "bytes": len(pdf) + len(docx),
            "pages": 3,
            "chars": result[0].chars + result[1].chars,
            "duration_ms": 500.0,
        }
    ]
    logged = repr(events)
    assert "ana-perez" not in logged
    assert "Hermes" not in logged


@pytest.mark.anyio
async def test_rejected_turn_does_not_log_an_extraction() -> None:
    extractor = make_extractor()

    with capture_logs() as events:
        await rejection(extractor, unread("notas.txt", 10))
        await rejection(
            extractor,
            upload("propuesta.pdf", documents.text_pdf("Texto")),
            upload("roto.pdf", documents.damaged_pdf()),
        )

    assert events == []
