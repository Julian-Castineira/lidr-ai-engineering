"""Adjuntos de un turno de sesión: del fichero recibido al texto que entra en el prompt.

El módulo no conoce HTTP: recibe nombres y bytes y devuelve texto, o lanza un error de dominio
que el router traduce. El texto de un documento es un dato de un tercero: aquí se normaliza y se
acota, y quien compone el prompt lo escapa (`app/prompts/loader.py`).
"""

import unicodedata

from app.schemas.session import AttachmentType

# Firma de un PDF y tramo inicial del fichero en el que puede aparecer: la norma admite bytes
# antes de la cabecera, y los lectores la buscan en los primeros 1.024.
PDF_SIGNATURE = b"%PDF-"
SIGNATURE_WINDOW_BYTES = 1024
# Firma de un ZIP, que es lo que es un .docx. Un .docx protegido con contraseña no la tiene: es
# un contenedor OLE2.
ZIP_SIGNATURE = b"PK\x03\x04"

_EXTENSIONS: dict[str, AttachmentType] = {".pdf": "pdf", ".docx": "docx"}
# Caracteres de las categorías C* que la normalización conserva.
_KEPT_CONTROLS = frozenset("\n\t")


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
