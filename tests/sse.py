"""Lectura de respuestas Server-Sent Events en los tests."""

import json
from typing import Any


def parse_events(text: str) -> list[tuple[str, Any]]:
    """Eventos SSE (`event`, `data` decodificado) en orden, sin comentarios de keep-alive."""
    events = []
    for block in text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if line and not line.startswith(":")
        )
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events
