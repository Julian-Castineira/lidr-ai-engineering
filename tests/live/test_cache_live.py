"""Caché contra un Redis real (sin coste). Solo con `pytest -m live`; se omite si no responde.

Levanta Redis con `docker compose up -d redis`. Usa la base 15 para no tocar la de la app.
"""

import os
import uuid
from collections.abc import Iterator

import pytest
import redis

from app.services.cache import RedisCache, ResponseCache
from app.services.schemas import QueryResult

pytestmark = pytest.mark.live

REDIS_URL = os.environ.get("CACHE_TEST_URL", "redis://127.0.0.1:6379/15")


@pytest.fixture
def client() -> Iterator[redis.Redis]:
    connection = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=0.5, decode_responses=True)
    try:
        connection.ping()
    except redis.RedisError:
        pytest.skip(f"Redis no responde en {REDIS_URL} (docker compose up -d redis)")
    yield connection
    # Base 15, reservada a esta prueba: se borran todas las claves de la caché que haya creado.
    keys = list(connection.scan_iter("llm-cache:*"))
    if keys:
        connection.delete(*keys)


def test_store_lookup_and_ttl_in_real_redis(client: redis.Redis) -> None:
    cache = ResponseCache(RedisCache(client), ttl_s=120, backend_name="redis")
    key = cache.key(
        chain=["anthropic/claude-haiku-5-5"],
        system="Eres un estimador",
        messages=[{"role": "user", "content": f"Transcripción {uuid.uuid4()}"}],
        max_tokens=4096,
        effort=None,
    )
    result = QueryResult(
        content="Estimación de prueba",
        model="claude-haiku-5-5",
        provider="anthropic",
        id="msg_live",
        input_tokens=10,
        output_tokens=5,
        stop_reason="stop",
        cost_usd=0.000003,
        latency_ms=1_000.0,
    )

    assert cache.lookup(key) is None
    assert cache.store(key, result) is True
    hit = cache.lookup(key)

    assert hit is not None
    assert (hit.content, hit.cache_hit, hit.cost_usd) == ("Estimación de prueba", True, 0.0)
    assert hit.latency_ms < 500
    ttl = client.ttl(f"llm-cache:{key}")
    assert isinstance(ttl, int)
    assert 0 < ttl <= 120
