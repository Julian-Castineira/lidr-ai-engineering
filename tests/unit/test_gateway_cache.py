"""Caché de respuestas integrada en la pasarela (consulta normal y en streaming)."""

import logging

import pytest

from app.config import Settings
from app.services.cache import InMemoryCache, ResponseCache
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ChatMessage, QueryError, QueryResult
from tests.conftest import (
    FakeLiteLLM,
    make_litellm_error,
    make_model_response,
    make_stream_chunks,
)

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Transcripción de Ana Pérez"}]
ANSWER = "Estimación confidencial con varias palabras"


class BrokenBackend:
    def get(self, key: str) -> str | None:
        raise ConnectionError("Redis no responde")

    def set(self, key: str, value: str, ttl_s: int) -> None:
        raise ConnectionError("Redis no responde")


def memory_cache() -> ResponseCache:
    return ResponseCache(InMemoryCache(16), ttl_s=60)


def gateway(settings: Settings, fake: FakeLiteLLM, cache: ResponseCache | None) -> LLMGateway:
    base = LLMGateway.from_settings(settings)
    return LLMGateway(
        base.routes,
        settings=settings,
        cache=cache,
        completion=fake.completion,
        acompletion=fake.acompletion,
        sleep=fake.sleep,
        asleep=fake.asleep,
    )


async def ask(llm: LLMGateway) -> QueryResult | QueryError:
    return await llm.acomplete(MESSAGES, system="Eres un estimador")


@pytest.mark.anyio
async def test_second_identical_query_is_a_hit(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(ANSWER)]})
    llm = gateway(settings, fake, memory_cache())

    first = await ask(llm)
    second = await ask(llm)

    assert isinstance(first, QueryResult)
    assert isinstance(second, QueryResult)
    assert first.cache_hit is False
    assert (second.cache_hit, second.content, second.cost_usd) == (True, ANSWER, 0.0)
    assert len(fake.calls) == 1


@pytest.mark.anyio
async def test_truncated_answer_is_not_cached(settings: Settings) -> None:
    truncated = make_model_response(ANSWER, finish_reason="length")
    fake = FakeLiteLLM({PRIMARY: [truncated, make_model_response(ANSWER, finish_reason="length")]})
    llm = gateway(settings, fake, memory_cache())

    await ask(llm)
    await ask(llm)

    assert len(fake.calls) == 2


@pytest.mark.anyio
async def test_backup_answer_is_not_cached(settings: Settings) -> None:
    backup = make_model_response(ANSWER, model="gemini-3.5-flash-lite")
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529"), make_litellm_error("529")],
            BACKUP: [backup, make_model_response(ANSWER, model="gemini-3.5-flash-lite")],
        }
    )
    llm = gateway(settings, fake, memory_cache())

    await ask(llm)
    second = await ask(llm)

    assert fake.models_called() == [PRIMARY, BACKUP, PRIMARY, BACKUP]
    assert isinstance(second, QueryResult)
    assert second.cache_hit is False


@pytest.mark.anyio
async def test_errors_are_not_cached(settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": [], "max_retries": 0})
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("500"), make_model_response(ANSWER)]})
    llm = gateway(single, fake, memory_cache())

    first = await ask(llm)
    second = await ask(llm)

    assert isinstance(first, QueryError)
    assert isinstance(second, QueryResult)
    assert second.cache_hit is False
    assert len(fake.calls) == 2


@pytest.mark.anyio
async def test_broken_cache_fails_open(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(ANSWER)]})
    llm = gateway(settings, fake, ResponseCache(BrokenBackend(), ttl_s=60, backend_name="redis"))

    with caplog.at_level(logging.WARNING, logger="app.services.cache"):
        result = await ask(llm)

    assert isinstance(result, QueryResult)
    assert (result.content, result.cache_hit) == (ANSWER, False)
    assert "llm_cache_unavailable" in caplog.text


@pytest.mark.anyio
async def test_without_cache_every_query_calls_the_provider(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(ANSWER), make_model_response(ANSWER)]})
    llm = gateway(settings, fake, None)

    await ask(llm)
    second = await ask(llm)

    assert isinstance(second, QueryResult)
    assert second.cache_hit is False
    assert len(fake.calls) == 2


def test_from_settings_builds_the_configured_cache(settings: Settings) -> None:
    assert LLMGateway.from_settings(settings).cache is not None
    disabled = settings.model_copy(update={"cache_enabled": False})
    assert LLMGateway.from_settings(disabled).cache is None


def test_stream_hit_replays_the_answer_in_chunks(settings: Settings) -> None:
    words = [f"{word} " for word in ANSWER.split(" ")[:-1]] + [ANSWER.split(" ")[-1]]
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(words)]})
    llm = gateway(settings, fake, memory_cache())

    assert "".join(llm.stream(MESSAGES, system="Eres un estimador")) == ANSWER
    replay = llm.stream(MESSAGES, system="Eres un estimador")
    chunks = list(replay)

    assert len(fake.calls) == 1
    assert len(chunks) > 1
    result = replay.result
    assert isinstance(result, QueryResult)
    assert result.cache_hit is True
    assert "".join(chunks) == result.content


@pytest.mark.anyio
async def test_stream_answer_is_stored_for_later_queries(settings: Settings) -> None:
    words = ["Estimación ", "confidencial"]
    fake = FakeLiteLLM({PRIMARY: [make_stream_chunks(words)]})
    llm = gateway(settings, fake, memory_cache())

    list(llm.stream(MESSAGES, system="Eres un estimador"))
    hit = await ask(llm)

    assert isinstance(hit, QueryResult)
    assert (hit.cache_hit, hit.content) == (True, "Estimación confidencial")
    assert len(fake.calls) == 1


@pytest.mark.anyio
async def test_cache_logs_carry_no_content(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(ANSWER)]})
    llm = gateway(settings, fake, memory_cache())

    with caplog.at_level(logging.DEBUG):
        await ask(llm)
        await ask(llm)

    assert "llm_cache_hit" in caplog.text
    assert "Ana Pérez" not in caplog.text
    assert ANSWER not in caplog.text


@pytest.mark.anyio
async def test_expired_entry_calls_the_provider_and_is_replaced(settings: Settings) -> None:
    now = [1_000.0]
    cache = ResponseCache(InMemoryCache(16, clock=lambda: now[0]), ttl_s=60)
    renewed = "Estimación renovada"
    fake = FakeLiteLLM({PRIMARY: [make_model_response(ANSWER), make_model_response(renewed)]})
    llm = gateway(settings, fake, cache)

    await ask(llm)
    now[0] += 61  # pasada la caducidad
    after_expiry = await ask(llm)
    again = await ask(llm)

    assert len(fake.calls) == 2
    assert isinstance(after_expiry, QueryResult)
    assert (after_expiry.cache_hit, after_expiry.content) == (False, renewed)
    assert isinstance(again, QueryResult)
    assert (again.cache_hit, again.content) == (True, renewed)
