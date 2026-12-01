"""Streaming contra la API real de Anthropic (con coste). Solo se ejecuta con `pytest -m live`."""

import pytest

from app.config import Settings
from app.services.llm_service import stream_raw
from app.services.schemas import QueryResult

pytestmark = pytest.mark.live


def test_real_stream_delivers_chunks_and_metrics() -> None:
    settings = Settings()
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY no configurada")

    text_stream = stream_raw(
        [{"role": "user", "content": "Enumera del 1 al 20 en palabras, separadas por comas."}],
        max_tokens=512,
        effort="low",
        settings=settings,
    )
    chunks = list(text_stream)
    result = text_stream.result

    assert isinstance(result, QueryResult), result
    assert len(chunks) > 1
    assert "".join(chunks) == result.content
    assert result.model.startswith(settings.model)
    assert result.input_tokens > 0
    assert result.output_tokens > 0
    assert result.cost_usd is not None
    assert result.cost_usd > 0
    print(
        f"\nstream: {len(chunks)} fragmentos, {result.input_tokens}+{result.output_tokens} "
        f"tokens, {result.latency_ms:.0f} ms, {result.cost_usd:.6f} USD"
    )
