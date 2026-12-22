"""Caché de respuestas: backends, clave, reglas de guardado y fail-open."""

import threading
from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.services.cache import (
    KEY_VERSION,
    InMemoryCache,
    RedisCache,
    ResponseCache,
    build_response_cache,
)
from app.services.schemas import ChatMessage, OutputSchema, QueryError, QueryResult

CHAIN = ["anthropic/claude-haiku-5-5", "gemini/gemini-3.5-flash-lite"]
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Transcripción de Ana Pérez"}]
# Claves de dos consultas sin esquema de salida, calculadas con el código anterior a los esquemas
# (KEY_VERSION 1). Si dejan de coincidir, las entradas ya guardadas en una caché compartida no se
# volverían a encontrar: o se corrige la clave o se sube KEY_VERSION a propósito.
GOLDEN_KEY = "a98929b45706926f0911da5162ac47e0aa9db20acf5866b890a4913988d8c4ee"
GOLDEN_KEY_WITH_PARAMETERS = "c5fd9bf96c301b05b43488c2af1357745e9e6c98c9a6d19228f52b4537091ae9"
SCHEMA = OutputSchema(
    name="memory_update",
    schema={
        "type": "object",
        "properties": {"project_name": {"type": "string"}, "team": {"type": "integer"}},
        "required": ["project_name", "team"],
        "additionalProperties": False,
    },
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class FakeRedis:
    """Cliente redis-py mínimo: `get` y `set(name, value, ex=)`."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def get(self, name: str) -> str | None:
        return self.data.get(name)

    def set(self, name: str, value: str, ex: int | None = None) -> None:
        self.data[name] = value
        if ex is not None:
            self.ttls[name] = ex


class BrokenBackend:
    def get(self, key: str) -> str | None:
        raise ConnectionError("Redis no responde")

    def set(self, key: str, value: str, ttl_s: int) -> None:
        raise ConnectionError("Redis no responde")


def make_result(**overrides: Any) -> QueryResult:
    values: dict[str, Any] = {
        "content": "Estimación confidencial",
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "id": "msg_1",
        "input_tokens": 4_000,
        "output_tokens": 1_000,
        "stop_reason": "stop",
        "cost_usd": 0.0009,
        "latency_ms": 6_000.0,
    }
    values.update(overrides)
    return QueryResult(**values)


def make_key(cache: ResponseCache, **overrides: Any) -> str:
    args: dict[str, Any] = {
        "chain": CHAIN,
        "system": "Eres un estimador",
        "messages": MESSAGES,
        "max_tokens": 4096,
        "effort": None,
    }
    args.update(overrides)
    return cache.key(**args)


# --- InMemoryCache -----------------------------------------------------------------------


def test_memory_set_and_get() -> None:
    cache = InMemoryCache(max_entries=10)
    cache.set("a", "1", ttl_s=60)

    assert cache.get("a") == "1"
    assert cache.get("b") is None


def test_memory_entry_expires_after_ttl() -> None:
    clock = FakeClock()
    cache = InMemoryCache(max_entries=10, clock=clock)
    cache.set("a", "1", ttl_s=60)

    clock.now += 59
    assert cache.get("a") == "1"
    clock.now += 2
    assert cache.get("a") is None


def test_memory_evicts_least_recently_used() -> None:
    cache = InMemoryCache(max_entries=2)
    cache.set("a", "1", ttl_s=60)
    cache.set("b", "2", ttl_s=60)
    assert cache.get("a") == "1"  # "a" pasa a ser la usada más recientemente

    cache.set("c", "3", ttl_s=60)

    assert cache.get("b") is None
    assert (cache.get("a"), cache.get("c")) == ("1", "3")


# --- RedisCache ----------------------------------------------------------------------------


def test_redis_uses_prefix_and_ttl() -> None:
    client = FakeRedis()
    cache = RedisCache(client)

    cache.set("abc", "valor", ttl_s=60)

    assert client.data == {"llm-cache:abc": "valor"}
    assert client.ttls == {"llm-cache:abc": 60}
    assert cache.get("abc") == "valor"
    assert cache.get("otra") is None


# --- ResponseCache: clave --------------------------------------------------------------


def test_same_query_same_key() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)

    assert make_key(cache) == make_key(cache)


def test_whitespace_is_normalized() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)
    spaced: list[ChatMessage] = [
        {"role": "user", "content": "  Transcripción   de\n\nAna\tPérez \n"}
    ]

    assert make_key(cache) == make_key(cache, messages=spaced, system=" Eres  un estimador")


@pytest.mark.parametrize(
    "override",
    [
        {"chain": ["anthropic/claude-haiku-5-5"]},
        {"system": "Eres otro estimador"},
        {"messages": [{"role": "user", "content": "Otra transcripción"}]},
        {"messages": [{"role": "assistant", "content": "Transcripción de Ana Pérez"}]},
        {"max_tokens": 512},
        {"effort": "low"},
    ],
    ids=["cadena", "system", "texto", "rol", "max_tokens", "effort"],
)
def test_key_changes_with_each_component(override: dict[str, Any]) -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)

    assert make_key(cache) != make_key(cache, **override)


def test_key_is_an_opaque_digest() -> None:
    key = make_key(ResponseCache(InMemoryCache(10), ttl_s=60))

    assert len(key) == 64
    assert all(char in "0123456789abcdef" for char in key)
    assert "Ana" not in key


def test_key_without_output_schema_does_not_change() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)

    assert KEY_VERSION == 1
    assert make_key(cache) == GOLDEN_KEY
    assert make_key(cache, max_tokens=2048, effort="low") == GOLDEN_KEY_WITH_PARAMETERS
    assert make_key(cache, output_schema=None) == GOLDEN_KEY


def test_key_changes_with_the_output_schema() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)
    other_schema = OutputSchema(name=SCHEMA.name, schema={**SCHEMA.schema, "required": ["team"]})
    other_name = OutputSchema(name="otro_esquema", schema=SCHEMA.schema)

    keys = {
        make_key(cache),
        make_key(cache, output_schema=SCHEMA),
        make_key(cache, output_schema=other_schema),
        make_key(cache, output_schema=other_name),
    }

    assert len(keys) == 4


def test_same_output_schema_same_key_in_any_key_order() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)
    reordered = OutputSchema(
        name="memory_update",
        schema={
            "additionalProperties": False,
            "required": ["project_name", "team"],
            "properties": {"team": {"type": "integer"}, "project_name": {"type": "string"}},
            "type": "object",
        },
    )

    assert make_key(cache, output_schema=SCHEMA) == make_key(cache, output_schema=SCHEMA)
    assert make_key(cache, output_schema=SCHEMA) == make_key(cache, output_schema=reordered)


def test_key_with_output_schema_is_an_opaque_digest() -> None:
    key = make_key(ResponseCache(InMemoryCache(10), ttl_s=60), output_schema=SCHEMA)

    assert len(key) == 64
    assert all(char in "0123456789abcdef" for char in key)


# --- ResponseCache: reglas y acierto ---------------------------------------------------


def test_complete_primary_result_is_stored_and_returned_as_hit() -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)
    key = make_key(cache)

    assert cache.store(key, make_result()) is True
    hit = cache.lookup(key)

    assert hit is not None
    assert hit.content == "Estimación confidencial"
    assert (hit.model, hit.provider) == ("claude-haiku-5-5", "anthropic")
    assert (hit.input_tokens, hit.output_tokens) == (4_000, 1_000)
    assert (hit.cache_hit, hit.cost_usd, hit.attempts, hit.fallback_used) == (True, 0.0, 0, False)
    assert 0 <= hit.latency_ms < 6_000


@pytest.mark.parametrize(
    "result",
    [
        make_result(stop_reason="length"),
        make_result(fallback_used=True, provider="gemini"),
        make_result(cache_hit=True),
        QueryError(error="caído", error_type="server"),
    ],
    ids=["truncada", "respaldo", "acierto", "error"],
)
def test_results_that_are_not_stored(result: QueryResult | QueryError) -> None:
    cache = ResponseCache(InMemoryCache(10), ttl_s=60)
    key = make_key(cache)

    assert cache.store(key, result) is False
    assert cache.lookup(key) is None


def test_ttl_is_passed_to_the_backend() -> None:
    client = FakeRedis()
    cache = ResponseCache(RedisCache(client), ttl_s=123)

    cache.store(make_key(cache), make_result())

    assert list(client.ttls.values()) == [123]


# --- ResponseCache: fail-open -------------------------------------------------------------


def test_unreadable_entry_is_a_miss() -> None:
    backend = InMemoryCache(10)
    cache = ResponseCache(backend, ttl_s=60)
    key = make_key(cache)
    backend.set(key, "{esto no es un resultado", ttl_s=60)

    with capture_logs() as events:
        assert cache.lookup(key) is None

    assert [(e["event"], e["log_level"], e["op"]) for e in events] == [
        ("llm_cache_unavailable", "warning", "get")
    ]


def test_broken_backend_fails_open() -> None:
    cache = ResponseCache(BrokenBackend(), ttl_s=60)
    key = make_key(cache)

    with capture_logs() as events:
        assert cache.lookup(key) is None
        assert cache.store(key, make_result()) is False

    assert [(e["event"], e["op"], e["error"]) for e in events] == [
        ("llm_cache_unavailable", "get", "ConnectionError"),
        ("llm_cache_unavailable", "set", "ConnectionError"),
    ]
    assert key not in str(events)
    assert "Estimación confidencial" not in str(events)


# --- build_response_cache ---------------------------------------------------------------


def test_build_disabled(settings: Settings) -> None:
    assert build_response_cache(settings.model_copy(update={"cache_enabled": False})) is None


def test_build_memory_by_default(settings: Settings) -> None:
    cache = build_response_cache(settings)

    assert cache is not None
    assert cache.backend_name == "memory"


def test_build_redis_without_connecting(settings: Settings) -> None:
    # Puerto sin servicio: construir la caché no debe conectarse (lo haría la primera consulta).
    with_redis = Settings(  # type: ignore[call-arg]
        _env_file=None, ANTHROPIC_API_KEY="fake", CACHE_URL="redis://127.0.0.1:1/0"
    )

    cache = build_response_cache(with_redis)

    assert cache is not None
    assert cache.backend_name == "redis"


def test_memory_cache_is_thread_safe() -> None:
    # FastAPI consulta la caché desde hilos: escrituras y lecturas concurrentes no deben
    # fallar ni superar el máximo de entradas.
    cache = InMemoryCache(max_entries=50)
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for index in range(200):
                key = f"{worker_id}-{index}"
                cache.set(key, "valor", ttl_s=60)
                cache.get(key)
                cache.get(f"{(worker_id + 1) % 8}-{index}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(worker_id,)) for worker_id in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(cache._entries) == 50
