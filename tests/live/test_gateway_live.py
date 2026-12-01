"""Pasarela contra las APIs reales de Anthropic y Gemini (con coste). Solo con `pytest -m live`."""

import pytest

from app.config import Settings
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ChatMessage, QueryResult

pytestmark = pytest.mark.live

MESSAGES: list[ChatMessage] = [
    {"role": "user", "content": "Enumera del 1 al 10 en palabras, separadas por comas."}
]


def live_settings(**update: object) -> Settings:
    settings = Settings()
    if settings.anthropic_api_key is None:
        pytest.skip("ANTHROPIC_API_KEY no configurada")
    return settings.model_copy(update=update)


def require_gemini(settings: Settings) -> None:
    if settings.gemini_api_key is None:
        pytest.skip("GEMINI_API_KEY no configurada")


def report(label: str, result: QueryResult) -> None:
    print(
        f"\n{label}: {result.provider}/{result.model} fallback={result.fallback_used} "
        f"intentos={result.attempts} tokens={result.input_tokens}+{result.output_tokens} "
        f"{result.latency_ms:.0f} ms {result.cost_usd} USD"
    )


def assert_valid(result: object, provider: str) -> QueryResult:
    assert isinstance(result, QueryResult), result
    assert result.provider == provider
    assert result.content.strip()
    assert result.input_tokens > 0
    assert result.output_tokens > 0
    assert result.cost_usd is not None
    assert result.cost_usd > 0
    return result


@pytest.mark.anyio
async def test_anthropic_through_the_gateway() -> None:
    settings = live_settings(fallback_models=[])
    gateway = LLMGateway.from_settings(settings)

    result = assert_valid(
        await gateway.acomplete(MESSAGES, max_tokens=512, effort="low"), "anthropic"
    )

    assert result.fallback_used is False
    report("anthropic acomplete", result)


def test_anthropic_stream_through_the_gateway() -> None:
    settings = live_settings(fallback_models=[])
    text_stream = LLMGateway.from_settings(settings).stream(MESSAGES, max_tokens=512, effort="low")

    chunks = list(text_stream)

    result = assert_valid(text_stream.result, "anthropic")
    assert len(chunks) > 1
    assert "".join(chunks) == result.content
    report("anthropic stream", result)


@pytest.mark.anyio
async def test_gemini_as_primary() -> None:
    settings = live_settings(provider="gemini", model="gemini-3.5-flash-lite", fallback_models=[])
    require_gemini(settings)

    result = assert_valid(
        await LLMGateway.from_settings(settings).acomplete(MESSAGES, max_tokens=512), "gemini"
    )

    assert result.model == "gemini-3.5-flash-lite"
    report("gemini acomplete", result)


def test_gemini_stream_reports_usage() -> None:
    settings = live_settings(provider="gemini", model="gemini-3.5-flash-lite", fallback_models=[])
    require_gemini(settings)
    text_stream = LLMGateway.from_settings(settings).stream(MESSAGES, max_tokens=512)

    chunks = list(text_stream)

    result = assert_valid(text_stream.result, "gemini")
    assert "".join(chunks) == result.content
    report("gemini stream", result)


@pytest.mark.anyio
async def test_real_fallback_to_gemini() -> None:
    # Un modelo principal inexistente (404, error que rota) obliga a usar el respaldo real.
    settings = live_settings(
        model="claude-modelo-inexistente", fallback_models=["gemini/gemini-3.5-flash-lite"]
    )
    require_gemini(settings)

    result = assert_valid(
        await LLMGateway.from_settings(settings).acomplete(MESSAGES, max_tokens=512), "gemini"
    )

    assert result.fallback_used is True
    assert result.attempts == 2
    report("fallback", result)
