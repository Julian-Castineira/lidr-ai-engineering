"""Lectura de formularios `multipart/form-data` enviados por un cliente, en los tests."""

import email
import email.policy

import httpx

# Campo, nombre de fichero (nulo en un campo de texto), tipo y contenido de una parte.
FormPart = tuple[str, str | None, str, bytes]


def form_parts(request: httpx.Request) -> list[FormPart]:
    """Partes del cuerpo multipart de una petición, en orden."""
    header = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n"
    message = email.message_from_bytes(header + request.content, policy=email.policy.HTTP)
    parts: list[FormPart] = []
    for part in message.iter_parts():
        content = part.get_payload(decode=True)
        assert isinstance(content, bytes)
        parts.append(
            (
                str(part.get_param("name", header="content-disposition")),
                part.get_filename(),
                part.get_content_type(),
                content,
            )
        )
    return parts


def form_fields(request: httpx.Request) -> dict[str, str]:
    """Campos de texto del formulario."""
    return {
        name: content.decode()
        for name, filename, _, content in form_parts(request)
        if filename is None
    }


def form_files(request: httpx.Request, field: str) -> list[tuple[str | None, bytes]]:
    """Nombre y contenido de los ficheros enviados en un campo."""
    return [
        (filename, content)
        for name, filename, _, content in form_parts(request)
        if name == field and filename is not None
    ]
