"""Caché exact-match de respuestas del LLM: en memoria del proceso o en Redis.

La clave es un SHA-256 de todo lo que afecta a la respuesta (cadena de modelos, system
prompt, mensajes, parámetros y, si se pide una respuesta JSON, su esquema de salida). Solo se
guardan respuestas completas del modelo principal.
Cualquier fallo de la caché es un fallo de caché más (fail-open): la consulta sigue contra
el proveedor. Nunca se registra el contenido de los mensajes ni de las respuestas.
"""

import hashlib
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from typing import Any, Protocol

import redis
import structlog

from app.config import Settings
from app.services.schemas import ChatMessage, OutputSchema, QueryError, QueryResult

logger = structlog.get_logger(__name__)

# Sube si cambia el formato de la clave o del valor guardado: invalida toda la caché.
KEY_VERSION = 1
_REDIS_PREFIX = "llm-cache:"
_REDIS_TIMEOUT_S = 0.5


class CacheBackend(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, ttl_s: int) -> None: ...


class InMemoryCache:
    """Caché del proceso con TTL por entrada y descarte de la usada hace más tiempo (LRU)."""

    def __init__(self, max_entries: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._max_entries = max_entries
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, str]] = OrderedDict()
        # FastAPI consulta la caché desde hilos (anyio.to_thread).
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return value

    def set(self, key: str, value: str, ttl_s: int) -> None:
        with self._lock:
            self._entries[key] = (self._clock() + ttl_s, value)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)


class _RedisClient(Protocol):
    def get(self, name: str) -> Any: ...

    def set(self, name: str, value: str, ex: int | None = None) -> Any: ...


class RedisCache:
    """Caché compartida en Redis; la caducidad de cada clave es el TTL de la entrada."""

    def __init__(self, client: _RedisClient) -> None:
        self._client = client

    @classmethod
    def from_url(cls, url: str) -> "RedisCache":
        # Timeouts cortos: una caché caída no debe añadir más de un segundo por consulta.
        # from_url no se conecta: la conexión se abre en la primera operación.
        client = redis.Redis.from_url(
            url,
            socket_timeout=_REDIS_TIMEOUT_S,
            socket_connect_timeout=_REDIS_TIMEOUT_S,
            decode_responses=True,
        )
        return cls(client)

    def get(self, key: str) -> str | None:
        value = self._client.get(_REDIS_PREFIX + key)
        return value if isinstance(value, str) else None

    def set(self, key: str, value: str, ttl_s: int) -> None:
        self._client.set(_REDIS_PREFIX + key, value, ex=ttl_s)


def _normalize(text: str) -> str:
    return " ".join(text.split())


class ResponseCache:
    """Clave, reglas de guardado y fail-open sobre un backend intercambiable."""

    def __init__(
        self,
        backend: CacheBackend,
        ttl_s: int,
        *,
        backend_name: str = "memory",
        timer: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._backend = backend
        self._ttl_s = ttl_s
        self._backend_name = backend_name
        self._timer = timer

    @property
    def backend_name(self) -> str:
        return self._backend_name

    def key(
        self,
        *,
        chain: Sequence[str],
        system: str | None,
        messages: Sequence[ChatMessage],
        max_tokens: int,
        effort: str | None,
        output_schema: OutputSchema | None = None,
    ) -> str:
        """SHA-256 de los componentes que afectan a la respuesta, con espacios normalizados."""
        payload: dict[str, Any] = {
            "v": KEY_VERSION,
            "chain": list(chain),
            "system": _normalize(system or ""),
            "messages": [[m["role"], _normalize(m["content"])] for m in messages],
            "max_tokens": max_tokens,
            "effort": effort,
        }
        # Solo cuando se pide: sin esquema, la clave es la de antes de admitirlos y las entradas
        # ya guardadas siguen sirviendo (lo fija un test con un valor literal).
        if output_schema is not None:
            payload["output_schema"] = {"name": output_schema.name, "schema": output_schema.schema}
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def lookup(self, key: str) -> QueryResult | None:
        """Resultado guardado marcado como acierto (coste 0, sin llamadas), o None."""
        start = self._timer()
        try:
            raw = self._backend.get(key)
            if raw is None:
                return None
            stored = QueryResult.model_validate_json(raw)
        except Exception as exc:  # fail-open: la caché nunca debe romper la consulta
            self._unavailable("get", exc)
            return None
        latency_ms = (self._timer() - start) * 1000
        logger.info(
            "llm_cache_hit",
            key=key[:8],
            backend=self._backend_name,
            provider=stored.provider,
            model=stored.model,
            latency_ms=round(latency_ms, 1),
        )
        return stored.model_copy(
            update={
                "cache_hit": True,
                "cost_usd": 0.0,
                "latency_ms": latency_ms,
                "attempts": 0,
                "fallback_used": False,
            }
        )

    def store(self, key: str, result: QueryResult | QueryError) -> bool:
        """Guarda solo respuestas completas del modelo principal que no vengan de la caché."""
        if (
            not isinstance(result, QueryResult)
            or result.stop_reason != "stop"
            or result.fallback_used
            or result.cache_hit
        ):
            return False
        try:
            self._backend.set(key, result.model_dump_json(), self._ttl_s)
        except Exception as exc:  # fail-open
            self._unavailable("set", exc)
            return False
        logger.debug(
            "llm_cache_store",
            key=key[:8],
            backend=self._backend_name,
            provider=result.provider,
            model=result.model,
        )
        return True

    def _unavailable(self, operation: str, exc: Exception) -> None:
        logger.warning(
            "llm_cache_unavailable",
            backend=self._backend_name,
            op=operation,
            error=type(exc).__name__,
        )


def build_response_cache(settings: Settings) -> ResponseCache | None:
    """Caché de la configuración: None si está desactivada, Redis con CACHE_URL o memoria."""
    if not settings.cache_enabled:
        return None
    if settings.cache_url is not None:
        backend: CacheBackend = RedisCache.from_url(settings.cache_url.get_secret_value())
        return ResponseCache(backend, settings.cache_ttl_s, backend_name="redis")
    return ResponseCache(
        InMemoryCache(settings.cache_max_entries), settings.cache_ttl_s, backend_name="memory"
    )
