"""Conversación real de tres turnos en una sesión de estimación (con coste). Solo se ejecuta
con `pytest -m live`.

Seis consultas al modelo, dos por turno (estimación y extracción de la memoria): menos de
0,02 USD con el modelo principal.

Comprueba el flujo completo con los proveedores reales: que aceptan el esquema de la extracción
y que el modelo sigue una rectificación. No distingue lo que el modelo toma de la memoria de lo
que toma del historial, porque los tres turnos caben en la ventana: que la memoria llega al
system prompt lo prueban los tests unitarios. Los mensajes no repiten los ejemplos del prompt de
extracción.
"""

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.config import Settings, get_settings
from app.main import app

pytestmark = pytest.mark.live

# Conversación ficticia sobre un mismo proyecto: la transcripción, una rectificación que retira
# una tecnología nombrada en el alcance y un cambio del equipo.
TRANSCRIPT = (
    "Comercial: Gracias por la reunión. Resumo lo que necesitáis.\n"
    "Cliente: Somos una escuela de música. Queremos una landing para la campaña de matrícula "
    "conectada a HubSpot, donde se crea el contacto de cada interesado, y un blog sencillo "
    "para publicar noticias. El proyecto se llama Atlas.\n"
    "Comercial: ¿Plazo?\n"
    "Cliente: La campaña empieza el 15 de marzo; tiene que estar publicada para entonces."
)
RECTIFICATION = "Ya no usamos HubSpot: los contactos se guardarán en una hoja de cálculo."
TEAM_CHANGE = "Contad con un equipo de cinco personas."
# Mensaje y nivel de detalle de cada turno: los parámetros viajan en cada uno.
CONVERSATION = [(TRANSCRIPT, "medium"), (RECTIFICATION, "summary"), (TEAM_CHANGE, "summary")]

TITLE = re.compile(r"^##\s*Estimación:\s*(.+?)\s*$", re.MULTILINE)
CHANGES_LINE = "**Cambios:**"


def send_turn(
    client: TestClient, session_id: str, message: str, detail_level: str
) -> dict[str, Any]:
    form = {
        "transcript": message,
        "project_type": "web_saas",
        "detail_level": detail_level,
        "output_format": "line_items",
    }
    # Campos de formulario multipart, como los envía `curl --form-string`.
    response = client.post(
        f"/api/v1/sessions/{session_id}/estimate",
        files={name: (None, value) for name, value in form.items()},
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def title_of(estimation: str) -> str:
    match = TITLE.search(estimation)
    assert match is not None, "la estimación no tiene el título «## Estimación: <nombre>»"
    return match.group(1)


def mentions(body: dict[str, Any], field: str, term: str) -> bool:
    """Si algún elemento de esa lista de la memoria nombra `term`, sin distinguir mayúsculas."""
    return any(term in item.casefold() for item in body["project_metadata"][field])


def test_real_conversation_keeps_the_project_and_follows_a_rectification() -> None:
    # Sin caché: cada consulta es una llamada real y sus cifras son las del proveedor.
    settings = Settings().model_copy(update={"cache_enabled": False})
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY no configurada")
    app.dependency_overrides[get_settings] = lambda: settings

    try:
        # capture_logs después del arranque, que es donde se configura el registro.
        with TestClient(app) as client, capture_logs() as logs:
            created = client.post("/api/v1/sessions")
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            turns = [
                send_turn(client, session_id, message, detail_level)
                for message, detail_level in CONVERSATION
            ]
            state = client.get(f"/api/v1/sessions/{session_id}").json()
    finally:
        app.dependency_overrides.clear()

    first, second, third = turns
    assert [body["turn"] for body in turns] == [1, 2, 3]
    for body in turns:
        assert body["prompt_version"] == "v4"
        assert body["provider"] == "anthropic"
        assert body["cache_hit"] is False
        assert body["finish_reason"] == "stop"
        assert body["cost_usd"] > 0

    # Continuidad: el nombre que da el usuario encabeza todas las estimaciones, y desde la
    # segunda la respuesta es la estimación completa más la línea de cambios.
    for body in turns:
        assert "Atlas" in title_of(body["estimation"])
    assert CHANGES_LINE not in first["estimation"]
    assert CHANGES_LINE in second["estimation"]
    assert CHANGES_LINE in third["estimation"]
    # Cada consulta lleva los turnos anteriores: la entrada crece con la conversación.
    tokens = [body["usage"]["input_tokens"] for body in turns]
    assert tokens == sorted(tokens)
    assert len(set(tokens)) == 3

    # La memoria recoge los hechos del primer mensaje...
    assert first["memory_updated"] is True
    assert first["project_metadata"]["project_name"] == "Atlas"
    assert mentions(first, "mentioned_technologies", "hubspot")
    assert first["project_metadata"]["agreed_scope"]

    # ... y la rectificación retira la tecnología, la deja como descartada y no la conserva en
    # el alcance.
    assert second["memory_updated"] is True
    assert second["project_metadata"] != first["project_metadata"]
    assert not mentions(second, "mentioned_technologies", "hubspot")
    assert mentions(second, "rejected_options", "hubspot")
    assert "hubspot" not in second["project_metadata"]["agreed_scope"].casefold()
    assert second["project_metadata"]["project_name"] == "Atlas"

    # Un mensaje breve cambia solo lo que dice: el equipo.
    assert third["memory_updated"] is True
    assert third["project_metadata"]["assumed_team_size"] == 5
    assert mentions(third, "rejected_options", "hubspot")
    assert not mentions(third, "mentioned_technologies", "hubspot")

    assert state["turn_count"] == 3
    assert state["history_turns"] == 3
    assert state["project_metadata"] == third["project_metadata"]

    # Una extracción por turno, todas válidas, y ningún contenido en los registros.
    extractions = [event for event in logs if event["event"] == "session_memory_extracted"]
    assert len(extractions) == 3
    assert not [event for event in logs if event["event"] == "session_memory_extraction_failed"]
    assert [event["turn"] for event in logs if event["event"] == "session_turn_completed"] == [
        1,
        2,
        3,
    ]
    logged = repr(logs)
    for private in ("Atlas", "HubSpot", "escuela de música", "hoja de cálculo", session_id):
        assert private not in logged

    print()
    for body, extraction in zip(turns, extractions, strict=True):
        usage = body["usage"]
        print(
            f"turno {body['turn']}: estimación {body['latency_ms']:.0f} ms, "
            f"{usage['input_tokens']} in / {usage['output_tokens']} out, "
            f"{body['cost_usd']:.5f} USD | extracción {extraction['latency_ms']:.0f} ms, "
            f"{extraction['input_tokens']} in / {extraction['output_tokens']} out, "
            f"{extraction['cost_usd']:.5f} USD | {body['model']}"
        )
    total = sum(body["cost_usd"] for body in turns) + sum(
        extraction["cost_usd"] for extraction in extractions
    )
    print(f"total de la conversación: {total:.5f} USD")
    print(f"memoria final: {third['project_metadata']}")
