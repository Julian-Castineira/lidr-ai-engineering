"""Pasarela multiproveedor (Anthropic y Gemini) con reintentos y fallback por tipo de error.

Único módulo de la aplicación que depende de LiteLLM: el resto consume `QueryResult` /
`QueryError`. LiteLLM da la interfaz común (`completion`/`acompletion`); la política de
fallback es propia y no la del `Router` de LiteLLM, que también cambia de proveedor ante un
401 y enmascararía una clave mal configurada.
"""

import copy
import os

# Antes de importar LiteLLM: el mapa de precios se lee de la copia local (sin descargarlo de
# GitHub al importar) y no se ejecuta su load_dotenv(), que copiaría el .env a os.environ.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")

import re
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import anyio
import anyio.to_thread
import litellm
import structlog
from litellm import exceptions as errors
from openai import APIError as ProviderAPIError  # base de todas las excepciones de LiteLLM
from pydantic import SecretStr

from app.config import Effort, Provider, Settings, api_key_variable
from app.services.cache import ResponseCache, build_response_cache
from app.services.pricing import calculate_cost, load_pricing
from app.services.schemas import ChatMessage, ErrorType, OutputSchema, QueryError, QueryResult

litellm.suppress_debug_info = True

logger = structlog.get_logger(__name__)

Action = Literal["retry", "rotate", "propagate"]

# Errores que no se esquivan con otro proveedor: un problema de credenciales, de la petición
# o una negativa del modelo deben llegar a quien llama, no quedar ocultos tras un respaldo.
_PROPAGATE: frozenset[ErrorType] = frozenset(
    {"authentication", "permission", "bad_request", "refusal", "validation", "configuration"}
)
# Errores transitorios: se reintenta el mismo modelo con espera antes de rotar.
_RETRY: frozenset[ErrorType] = frozenset({"rate_limit", "timeout", "connection"})
# Gemini acepta como máximo `high` en reasoning_effort.
_GEMINI_MAX_EFFORT: dict[Effort, Effort] = {"xhigh": "high", "max": "high"}
_BACKOFF_BASE_S = 0.5
_BACKOFF_MAX_S = 8.0


@dataclass(frozen=True)
class ModelRoute:
    provider: Provider
    model: str
    api_key: SecretStr = field(repr=False)

    @property
    def litellm_model(self) -> str:
        return f"{self.provider}/{self.model}"


def backoff_s(retry: int) -> float:
    """Espera antes del reintento número `retry` (0, 1, ...): 0,5 s, 1 s, 2 s... hasta 8 s."""
    return float(min(_BACKOFF_BASE_S * 2**retry, _BACKOFF_MAX_S))


def map_litellm_error(exc: Exception) -> QueryError:
    """Traduce una excepción de LiteLLM a un error tipado (de la más específica a la general)."""
    status_code = getattr(exc, "status_code", None)
    error_type: ErrorType
    if isinstance(exc, errors.ContentPolicyViolationError):  # antes que BadRequestError
        error_type = "refusal"
    elif isinstance(exc, errors.BadRequestError):
        error_type = "bad_request"
    elif isinstance(exc, errors.AuthenticationError):
        error_type = "authentication"
    elif isinstance(exc, errors.PermissionDeniedError):
        error_type = "permission"
    elif isinstance(exc, errors.NotFoundError):
        error_type = "not_found"
    elif isinstance(exc, errors.RateLimitError):
        error_type = "rate_limit"
    elif isinstance(exc, errors.Timeout):  # antes que APIConnectionError, de la que hereda
        error_type = "timeout"
    elif isinstance(exc, errors.APIConnectionError):
        error_type = "connection"
    elif isinstance(exc, (errors.InternalServerError, errors.ServiceUnavailableError)) or (
        isinstance(status_code, int) and status_code >= 500
    ):
        error_type = "server"
    else:
        error_type = "api"
    message = getattr(exc, "message", None) or str(exc)
    return QueryError(
        error=str(message),
        error_type=error_type,
        status_code=status_code if isinstance(status_code, int) else None,
    )


class LLMGateway:
    """Cadena de modelos (principal y respaldos) con la política de fallback de la lección.

    - `authentication`, `permission`, `bad_request` y negativas: se propagan.
    - `rate_limit`, `timeout`, `connection`: hasta `max_retries` reintentos con backoff y
      después se pasa al siguiente modelo.
    - `server`, `not_found`, `api`: se pasa al siguiente modelo de inmediato.
    - Si fallan todos (con al menos un respaldo): `all_providers_failed`.

    Con una caché configurada, una consulta idéntica a otra reciente se sirve desde ella sin
    llamar al proveedor (ver `app/services/cache.py`).

    `acomplete` admite un esquema de salida opcional: pide al proveedor una respuesta JSON
    conforme a él y la devuelve como texto del resultado, con la misma política de errores.
    """

    def __init__(
        self,
        routes: Sequence[ModelRoute],
        *,
        settings: Settings,
        configuration_error: QueryError | None = None,
        cache: ResponseCache | None = None,
        completion: Callable[..., Any] = litellm.completion,
        acompletion: Callable[..., Awaitable[Any]] = litellm.acompletion,
        sleep: Callable[[float], None] = time.sleep,
        asleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self._routes = tuple(routes)
        self._settings = settings
        self._configuration_error = configuration_error
        self._cache = cache
        self._completion = completion
        self._acompletion = acompletion
        self._sleep = sleep
        self._asleep = asleep

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        completion: Callable[..., Any] = litellm.completion,
        acompletion: Callable[..., Awaitable[Any]] = litellm.acompletion,
        sleep: Callable[[float], None] = time.sleep,
        asleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> "LLMGateway":
        """Cadena y caché de la configuración: sin la clave del principal no se consulta a
        nadie; un respaldo sin clave se omite con un aviso."""
        routes: list[ModelRoute] = []
        configuration_error = None
        primary_key = settings.api_key_for(settings.provider)
        if primary_key is None:
            variable = api_key_variable(settings.provider)
            configuration_error = QueryError(
                error=f"Falta la variable {variable} (configúrala en .env).",
                error_type="configuration",
            )
        else:
            routes.append(ModelRoute(settings.provider, settings.model, primary_key))
            for item in settings.fallback_models:
                provider_name, _, model = item.partition("/")
                provider: Provider = "gemini" if provider_name == "gemini" else "anthropic"
                key = settings.api_key_for(provider)
                if key is None:
                    logger.warning(
                        "llm_fallback_skipped",
                        provider=provider,
                        model=model,
                        missing=api_key_variable(provider),
                    )
                    continue
                routes.append(ModelRoute(provider, model, key))
        return cls(
            routes,
            settings=settings,
            configuration_error=configuration_error,
            cache=build_response_cache(settings),
            completion=completion,
            acompletion=acompletion,
            sleep=sleep,
            asleep=asleep,
        )

    @property
    def routes(self) -> tuple[ModelRoute, ...]:
        return self._routes

    @property
    def cache(self) -> ResponseCache | None:
        return self._cache

    async def acomplete(
        self,
        messages: Sequence[ChatMessage],
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        effort: Effort | None = None,
        output_schema: OutputSchema | None = None,
    ) -> QueryResult | QueryError:
        """Consulta asíncrona: caché, y si falla, la cadena con reintentos y fallback.

        Con `output_schema`, el resultado trae en `content` el JSON que devuelve el proveedor.
        Quien consulta lo valida, y debe mirar `stop_reason`: con `length` el JSON está cortado.
        """
        if self._configuration_error is not None:
            return self._configuration_error
        cache = self._cache
        if cache is None:
            return await self._acomplete_chain(messages, system, max_tokens, effort, output_schema)
        # La caché es síncrona (Redis por red): se consulta fuera del event loop.
        key = self._cache_key(cache, messages, system, max_tokens, effort, output_schema)
        hit = await anyio.to_thread.run_sync(cache.lookup, key)
        if hit is not None:
            return hit
        result = await self._acomplete_chain(messages, system, max_tokens, effort, output_schema)
        await anyio.to_thread.run_sync(cache.store, key, result)
        return result

    async def _acomplete_chain(
        self,
        messages: Sequence[ChatMessage],
        system: str | None,
        max_tokens: int | None,
        effort: Effort | None,
        output_schema: OutputSchema | None,
    ) -> QueryResult | QueryError:
        attempts = 0
        last_error: QueryError | None = None
        for index, route in enumerate(self._routes):
            retries = 0
            while True:
                attempts += 1
                request = self._request(route, messages, system, max_tokens, effort, output_schema)
                self._log_started(route, attempts)
                start = time.perf_counter()
                try:
                    response = await self._acompletion(**request)
                except ProviderAPIError as exc:
                    error, action = self._on_failure(route, exc, retries, attempts)
                    if action == "propagate":
                        return error
                    if action == "retry":
                        await self._asleep(backoff_s(retries))
                        retries += 1
                        continue
                    last_error = error
                    break
                latency_ms = (time.perf_counter() - start) * 1000
                return self._to_result(
                    response, route, latency_ms, fallback_used=index > 0, attempts=attempts
                )
        return self._exhausted(last_error)

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        system: str | None = None,
        max_tokens: int | None = None,
        effort: Effort | None = None,
    ) -> "GatewayStream":
        """Consulta en streaming: caché, y si falla, reintentos y fallback solo hasta el
        primer fragmento."""
        cache_key = (
            self._cache_key(self._cache, messages, system, max_tokens, effort)
            if self._cache is not None and self._configuration_error is None
            else None
        )
        return GatewayStream(
            self,
            lambda route: {
                **self._request(route, messages, system, max_tokens, effort),
                "stream": True,
                "stream_options": {"include_usage": True},
            },
            cache_key=cache_key,
        )

    def _cache_key(
        self,
        cache: ResponseCache,
        messages: Sequence[ChatMessage],
        system: str | None,
        max_tokens: int | None,
        effort: Effort | None,
        output_schema: OutputSchema | None = None,
    ) -> str:
        # Parámetros efectivos: pedir el valor por defecto da la misma clave que no pedirlo.
        return cache.key(
            chain=[route.litellm_model for route in self._routes],
            system=system,
            messages=messages,
            max_tokens=max_tokens or self._settings.max_tokens,
            effort=effort or self._settings.effort,
            output_schema=output_schema,
        )

    def _on_failure(
        self, route: ModelRoute, exc: Exception, retries: int, attempt: int
    ) -> tuple[QueryError, Action]:
        error = map_litellm_error(exc)
        action = self._action(error, retries)
        self._log_failure(route, error, attempt, action)
        return error, action

    def _request(
        self,
        route: ModelRoute,
        messages: Sequence[ChatMessage],
        system: str | None,
        max_tokens: int | None,
        effort: Effort | None,
        output_schema: OutputSchema | None = None,
    ) -> dict[str, Any]:
        """Argumentos de LiteLLM. Sin reintentos propios de LiteLLM ni del SDK subyacente:
        los hace esta pasarela. No se envían parámetros de muestreo."""
        chat = [{"role": message["role"], "content": message["content"]} for message in messages]
        if system:
            chat.insert(0, {"role": "system", "content": system})
        request: dict[str, Any] = {
            "model": route.litellm_model,
            "messages": chat,
            # Siempre explícito: sin él, LiteLLM pone 4096 por su cuenta.
            "max_tokens": max_tokens or self._settings.max_tokens,
            "api_key": route.api_key.get_secret_value(),
            "timeout": self._settings.timeout_s,
            "num_retries": 0,
            "max_retries": 0,
        }
        effort = effort or self._settings.effort
        if effort is not None:
            if route.provider == "gemini":
                effort = _GEMINI_MAX_EFFORT.get(effort, effort)
            request["reasoning_effort"] = effort
        if output_schema is not None:
            request["response_format"] = _response_format(output_schema)
        return request

    def _action(self, error: QueryError, retries: int) -> Action:
        if error.error_type in _PROPAGATE:
            return "propagate"
        if error.error_type in _RETRY and retries < self._settings.max_retries:
            return "retry"
        return "rotate"

    def _log_started(self, route: ModelRoute, attempt: int) -> None:
        logger.info("llm_call_started", provider=route.provider, model=route.model, attempt=attempt)

    def _log_failure(
        self, route: ModelRoute, error: QueryError, attempt: int, action: Action
    ) -> None:
        logger.warning(
            "llm_call_failed",
            provider=route.provider,
            model=route.model,
            attempt=attempt,
            error_type=error.error_type,
            status_code=error.status_code,
            action=action,
        )

    def _exhausted(self, last_error: QueryError | None) -> QueryError:
        if last_error is not None and len(self._routes) == 1:
            return last_error
        last = last_error.error_type if last_error else "ninguno"
        return QueryError(
            error=f"Han fallado todos los proveedores de la cadena (último error: {last}).",
            error_type="all_providers_failed",
        )

    def _to_result(
        self,
        response: Any,
        route: ModelRoute,
        latency_ms: float,
        *,
        fallback_used: bool,
        attempts: int,
    ) -> QueryResult | QueryError:
        choice = response.choices[0]
        usage = getattr(response, "usage", None)
        return self._build_result(
            text=choice.message.content or "",
            finish_reason=choice.finish_reason,
            response_model=response.model,
            response_id=response.id,
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
            route=route,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            attempts=attempts,
            streaming=False,
        )

    def _build_result(
        self,
        *,
        text: str,
        finish_reason: str | None,
        response_model: str | None,
        response_id: str,
        input_tokens: int | None,
        output_tokens: int | None,
        route: ModelRoute,
        latency_ms: float,
        fallback_used: bool,
        attempts: int,
        streaming: bool,
    ) -> QueryResult | QueryError:
        if finish_reason == "content_filter":
            logger.warning(
                "llm_refusal", provider=route.provider, model=route.model, attempt=attempts
            )
            return QueryError(
                error="El modelo declinó la petición (filtro de contenido).",
                error_type="refusal",
            )
        if finish_reason == "length":
            logger.warning("llm_response_truncated", provider=route.provider, model=route.model)
        model = _strip_provider(response_model or route.model)
        cost: float | None = None
        if input_tokens is None or output_tokens is None:
            logger.warning("llm_usage_missing", provider=route.provider, model=route.model)
            input_tokens = output_tokens = 0
        else:
            cost = calculate_cost(
                model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                pricing=load_pricing(self._settings.pricing_json),
                fallback_model=route.model,
            )
        logger.info(
            "llm_call_completed",
            provider=route.provider,
            model=model,
            attempt=attempts,
            latency_ms=round(latency_ms, 1),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            finish_reason=finish_reason,
            fallback_used=fallback_used,
            streaming=streaming,
        )
        return QueryResult(
            content=text,
            model=model,
            provider=route.provider,
            id=response_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            stop_reason=finish_reason,
            cost_usd=cost,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            attempts=attempts,
        )


class _StreamState:
    """Lo acumulado de un stream: texto, motivo de parada, modelo, id y uso de tokens."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.finish_reason: str | None = None
        self.model: str | None = None
        self.id = ""
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None

    def consume(self, chunk: Any) -> str:
        self.model = getattr(chunk, "model", None) or self.model
        self.id = getattr(chunk, "id", None) or self.id
        usage = getattr(chunk, "usage", None)
        if usage is not None:
            self.input_tokens = usage.prompt_tokens
            self.output_tokens = usage.completion_tokens
        if not chunk.choices:
            return ""
        choice = chunk.choices[0]
        self.finish_reason = choice.finish_reason or self.finish_reason
        text: str = choice.delta.content or ""
        if text:
            self.parts.append(text)
        return text


class GatewayStream:
    """Texto de una respuesta en fragmentos y, al agotarse, su resultado tipado.

    Iterable una sola vez. `result` vale None hasta que el stream se agota; después es el
    mismo `QueryResult` / `QueryError` que devolvería `acomplete`. Antes del primer
    fragmento de texto se aplica la política de reintentos y fallback; un fallo posterior
    termina la iteración con un error tipado, sin cambiar de proveedor (el texto ya se
    entregó).

    Usa a propósito los miembros privados de `LLMGateway` (mismo módulo): comparte con
    `acomplete` la política de errores, el registro y la construcción del resultado.
    """

    def __init__(
        self,
        gateway: LLMGateway,
        build_request: Callable[[ModelRoute], dict[str, Any]],
        *,
        cache_key: str | None = None,
    ) -> None:
        self._gateway = gateway
        self._build_request = build_request
        self._cache_key = cache_key
        self._result: QueryResult | QueryError | None = None
        self._started = False

    @property
    def result(self) -> QueryResult | QueryError | None:
        return self._result

    def __iter__(self) -> Iterator[str]:
        if self._started:
            return
        self._started = True
        gateway = self._gateway
        if gateway._configuration_error is not None:
            self._result = gateway._configuration_error
            return
        cache = gateway.cache
        if cache is not None and self._cache_key is not None:
            hit = cache.lookup(self._cache_key)
            if hit is not None:
                # Mismo comportamiento visual que un stream real: palabra a palabra.
                yield from _WORDS.findall(hit.content)
                self._result = hit
                return

        attempts = 0
        last_error: QueryError | None = None
        for index, route in enumerate(gateway.routes):
            retries = 0
            while True:
                attempts += 1
                state = _StreamState()
                gateway._log_started(route, attempts)
                start = time.perf_counter()
                try:
                    chunks = iter(gateway._completion(**self._build_request(route)))
                    first_text = _read_until_text(chunks, state)
                except ProviderAPIError as exc:
                    error, action = gateway._on_failure(route, exc, retries, attempts)
                    if action == "propagate":
                        self._result = error
                        return
                    if action == "retry":
                        gateway._sleep(backoff_s(retries))
                        retries += 1
                        continue
                    last_error = error
                    break

                # Ya hay texto en pantalla: a partir de aquí no se cambia de proveedor.
                try:
                    if first_text:
                        yield first_text
                        try:
                            for chunk in chunks:
                                text = state.consume(chunk)
                                if text:
                                    yield text
                        except ProviderAPIError as exc:
                            error = map_litellm_error(exc)
                            gateway._log_failure(route, error, attempts, "propagate")
                            self._result = error
                            return
                finally:
                    # Si el consumidor deja de leer (cierra el generador), se libera ya la
                    # conexión con el proveedor en lugar de esperar al recolector de basura.
                    _close_quietly(chunks)
                self._result = gateway._build_result(
                    text="".join(state.parts),
                    finish_reason=state.finish_reason,
                    response_model=state.model,
                    response_id=state.id,
                    input_tokens=state.input_tokens,
                    output_tokens=state.output_tokens,
                    route=route,
                    latency_ms=(time.perf_counter() - start) * 1000,
                    fallback_used=index > 0,
                    attempts=attempts,
                    streaming=True,
                )
                if cache is not None and self._cache_key is not None:
                    cache.store(self._cache_key, self._result)
                return
        self._result = gateway._exhausted(last_error)


_WORDS = re.compile(r"\S+\s*|\s+")


def _close_quietly(chunks: Iterator[Any]) -> None:
    """Cierra el stream del proveedor si lo admite; un fallo al cerrar no cambia el resultado."""
    close = getattr(chunks, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # limpieza best-effort: nunca rompe el resultado
            logger.debug("llm_stream_close_failed")


def _read_until_text(chunks: Iterator[Any], state: _StreamState) -> str:
    """Consume chunks hasta el primero con texto (o el final) y devuelve ese texto."""
    for chunk in chunks:
        text = state.consume(chunk)
        if text:
            return text
    return ""


def _response_format(output_schema: OutputSchema) -> dict[str, Any]:
    """Formato de LiteLLM (el de OpenAI) para pedir una respuesta JSON conforme a un esquema.

    Con `strict`, el proveedor restringe la salida al esquema. Se envía una copia: el esquema es
    un objeto compartido entre peticiones y la biblioteca del proveedor no debe poder
    modificarlo al adaptarlo a cada API.
    """
    return {
        "type": "json_schema",
        "json_schema": {
            "name": output_schema.name,
            "schema": copy.deepcopy(output_schema.schema),
            "strict": True,
        },
    }


def _strip_provider(model: str) -> str:
    """`gemini/gemini-3.5-flash-lite` → `gemini-3.5-flash-lite` (sin tocar los que no lo llevan)."""
    provider, sep, rest = model.partition("/")
    return rest if sep and provider in ("anthropic", "gemini") else model
