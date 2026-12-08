"""Estimación real de extremo a extremo (con coste). Solo se ejecuta con `pytest -m live`."""

import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app

pytestmark = pytest.mark.live

# Transcripción ficticia y corta: una llamada de unos 3.000 tokens de entrada.
TRANSCRIPTION = (
    "Comercial: Gracias por la reunión. Resumo lo que necesitáis.\n"
    "Cliente: Somos una escuela de música. Queremos una landing para la campaña de "
    "matrícula con un formulario que cree el contacto en HubSpot, y un blog sencillo "
    "para publicar dos noticias al mes. Tenemos logotipo pero no diseño web.\n"
    "Comercial: ¿Plazo?\n"
    "Cliente: Que esté lista en un mes."
)

# Tolerantes a espacios: lo que se exige es la estructura, no el espaciado exacto.
LINE_ITEMS_HEADER = re.compile(r"\|\s*Tarea\s*\|\s*Rol\s*\|\s*Horas\s*\|\s*Coste \(EUR\)\s*\|")
PHASES_HEADER = re.compile(
    r"\|\s*Fase\s*\|\s*Semanas\s*\|\s*Horas\s*\|\s*Coste \(EUR\)\s*\|\s*Confianza \(%\)\s*\|"
)
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)


@pytest.mark.parametrize("output_format", ["line_items", "phases_table", "narrative"])
def test_real_estimation_end_to_end(output_format: str) -> None:
    # Sin caché: cada formato es una llamada real y sus cifras son las del proveedor.
    settings = Settings().model_copy(update={"cache_enabled": False})
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY no configurada")
    app.dependency_overrides[get_settings] = lambda: settings

    payload = {
        "transcription": TRANSCRIPTION,
        "project_type": "web_saas",
        "detail_level": "medium",
        "output_format": output_format,
    }
    try:
        with TestClient(app) as client:
            response = client.post("/api/v1/estimate", json=payload)
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    body = response.json()
    estimation = body["estimation"]
    if output_format == "line_items":
        assert LINE_ITEMS_HEADER.search(estimation)
        assert not PHASES_HEADER.search(estimation)
    elif output_format == "phases_table":
        assert PHASES_HEADER.search(estimation)
        assert not LINE_ITEMS_HEADER.search(estimation)
    else:
        assert not TABLE_ROW.search(estimation)
    for section in ("Total de horas", "Coste total", "Equipo recomendado", "Duración"):
        assert section in estimation
    assert body["prompt_version"] == "v3"
    assert body["provider"] == "anthropic"
    assert body["cache_hit"] is False
    assert body["usage"]["input_tokens"] > 0
    assert body["usage"]["output_tokens"] > 0
    assert body["cost_usd"] is not None
    assert body["cost_usd"] > 0
    assert body["finish_reason"] == "stop"
    print(
        f"\n{output_format}: {body['latency_ms']:.0f} ms, "
        f"{body['usage']['input_tokens']} in / {body['usage']['output_tokens']} out, "
        f"{body['cost_usd']:.5f} USD, {body['model']}"
    )
