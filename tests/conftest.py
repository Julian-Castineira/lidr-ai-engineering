"""Dobles de prueba del SDK de Anthropic y de LiteLLM: sin red, sin API key real y sin coste."""

import asyncio
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from anthropic.types import Message, RefusalStopDetails, TextBlock, ThinkingBlock, Usage

# Antes de importar LiteLLM: sin descarga del mapa de precios (los tests no usan la red) y sin
# volcar el .env en os.environ (en modo DEV LiteLLM lo carga y los tests verían la clave real).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
import litellm
from litellm.types.utils import (
    Choices,
    Delta,
    ModelResponse,
    ModelResponseStream,
    StreamingChoices,
)
from litellm.types.utils import Message as LiteLLMMessage
from litellm.types.utils import Usage as LiteLLMUsage

from app.config import Settings

FAKE_KEY = "fake-test-key-not-a-real-secret"
FAKE_GEMINI_KEY = "fake-gemini-key-not-a-real-secret"
API_URL = "https://api.anthropic.com/v1/messages"


def make_message(
    text: str | None = "Respuesta de prueba",
    *,
    model: str = "claude-haiku-5-5",
    input_tokens: int = 10_000,
    output_tokens: int = 2_000,
    stop_reason: str = "end_turn",
    stop_sequence: str | None = None,
    thinking: str | None = None,
    refusal_category: str | None = None,
    cache_creation_input_tokens: int | None = None,
    cache_read_input_tokens: int | None = None,
    message_id: str = "msg_test_001",
) -> Message:
    content: list[Any] = []
    if thinking is not None:
        content.append(ThinkingBlock(type="thinking", thinking=thinking, signature="sig"))
    if text is not None:
        content.append(TextBlock(type="text", text=text))
    stop_details = (
        RefusalStopDetails(type="refusal", category=refusal_category)  # type: ignore[arg-type]
        if stop_reason == "refusal"
        else None
    )
    return Message(
        id=message_id,
        type="message",
        role="assistant",
        model=model,
        content=content,
        stop_reason=stop_reason,  # type: ignore[arg-type]
        stop_sequence=stop_sequence,
        stop_details=stop_details,
        usage=Usage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_creation_input_tokens=cache_creation_input_tokens,
            cache_read_input_tokens=cache_read_input_tokens,
        ),
    )


_STATUS_ERRORS: dict[int, type[anthropic.APIStatusError]] = {
    400: anthropic.BadRequestError,
    401: anthropic.AuthenticationError,
    403: anthropic.PermissionDeniedError,
    404: anthropic.NotFoundError,
    429: anthropic.RateLimitError,
    500: anthropic.InternalServerError,
    529: anthropic.OverloadedError,
}


def make_status_error(
    status: int, message: str = "error del proveedor"
) -> anthropic.APIStatusError:
    body = {"type": "error", "error": {"type": "api_error", "message": message}}
    response = httpx2.Response(status, json=body, request=httpx2.Request("POST", API_URL))
    error_cls = _STATUS_ERRORS.get(status, anthropic.APIStatusError)
    return error_cls(message, response=response, body=body)


def make_timeout_error() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=httpx2.Request("POST", API_URL))


def make_connection_error() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx2.Request("POST", API_URL))


@dataclass
class StreamScript:
    """Guion de un stream: fragmentos que se entregan y, opcionalmente, un fallo tras ellos.

    Sin `chunks`, el texto del mensaje se trocea palabra a palabra (con su espacio final).
    """

    message: Message
    chunks: list[str] | None = None
    error: Exception | None = None

    def text_chunks(self) -> list[str]:
        if self.chunks is not None:
            return self.chunks
        text = "".join(block.text for block in self.message.content if block.type == "text")
        return re.findall(r"\S+\s*|\s+", text)


class FakeMessageStream:
    """Sustituto del `MessageStream` del SDK: `text_stream` y `get_final_message()`."""

    def __init__(self, script: StreamScript) -> None:
        self._script = script
        self._finished = False

    @property
    def text_stream(self) -> Iterator[str]:
        yield from self._script.text_chunks()
        if self._script.error is not None:
            raise self._script.error
        self._finished = True

    def get_final_message(self) -> Message:
        if not self._finished:
            raise AssertionError("FakeMessageStream: el stream no se ha consumido entero")
        return self._script.message


class FakeStreamManager:
    """Context manager de `messages.stream`: como el SDK, la petición se hace al entrar."""

    def __init__(self, response: Message | StreamScript | Exception) -> None:
        self._response = response

    def __enter__(self) -> FakeMessageStream:
        if isinstance(self._response, Exception):
            raise self._response
        script = (
            self._response
            if isinstance(self._response, StreamScript)
            else StreamScript(self._response)
        )
        return FakeMessageStream(script)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class FakeMessages:
    def __init__(self, responses: list[Message | StreamScript | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def _next(self, kwargs: dict[str, Any]) -> Message | StreamScript | Exception:
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("FakeMessages: no quedan respuestas programadas")
        return self._responses.pop(0)

    def create(self, **kwargs: Any) -> Message:
        response = self._next(kwargs)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, StreamScript):
            return response.message
        return response

    def stream(self, **kwargs: Any) -> FakeStreamManager:
        return FakeStreamManager(self._next(kwargs))


class FakeClient:
    """Sustituto de `anthropic.Anthropic` con la única superficie que usa el servicio."""

    def __init__(self, *responses: Message | StreamScript | Exception) -> None:
        self.messages = FakeMessages(list(responses))

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self.messages.calls


class FakeAsyncMessages(FakeMessages):
    def __init__(self, responses: list[Message | StreamScript | Exception], delay_s: float) -> None:
        super().__init__(responses)
        self._delay_s = delay_s

    async def create(self, **kwargs: Any) -> Message:  # type: ignore[override]
        if self._delay_s:
            await asyncio.sleep(self._delay_s)
        return super().create(**kwargs)


class FakeAsyncClient:
    """Sustituto de `anthropic.AsyncAnthropic`; `delay_s` simula la latencia del proveedor."""

    def __init__(self, *responses: Message | Exception, delay_s: float = 0.0) -> None:
        self.messages = FakeAsyncMessages(list(responses), delay_s)
        self.closed = False

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self.messages.calls

    async def close(self) -> None:
        self.closed = True


# --- LiteLLM ---------------------------------------------------------------------------------


def make_model_response(
    text: str | None = "Respuesta de prueba",
    *,
    model: str = "claude-haiku-5-5",
    finish_reason: str = "stop",
    input_tokens: int = 10_000,
    output_tokens: int = 2_000,
) -> ModelResponse:
    """Respuesta real de `litellm.completion`, ya normalizada al formato OpenAI."""
    return ModelResponse(
        model=model,
        choices=[
            Choices(
                index=0,
                finish_reason=finish_reason,
                message=LiteLLMMessage(content=text, role="assistant"),
            )
        ],
        usage=LiteLLMUsage(
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        ),
    )


def make_stream_chunks(
    chunks: list[str],
    *,
    model: str = "claude-haiku-5-5",
    finish_reason: str = "stop",
    input_tokens: int | None = 10_000,
    output_tokens: int = 2_000,
) -> list[ModelResponseStream]:
    """Chunks reales de un stream con `include_usage`: texto, motivo final y chunk de uso."""
    stream = [
        ModelResponseStream(
            model=model,
            choices=[StreamingChoices(index=0, delta=Delta(content=chunk), finish_reason=None)],
        )
        for chunk in chunks
    ]
    stream.append(
        ModelResponseStream(
            model=model,
            choices=[
                StreamingChoices(index=0, delta=Delta(content=None), finish_reason=finish_reason)
            ],
        )
    )
    if input_tokens is not None:
        stream.append(
            ModelResponseStream(
                model=model,
                choices=[],
                usage=LiteLLMUsage(
                    prompt_tokens=input_tokens,
                    completion_tokens=output_tokens,
                    total_tokens=input_tokens + output_tokens,
                ),
            )
        )
    return stream


@dataclass
class LiteStream:
    """Guion de un stream de LiteLLM: chunks y, opcionalmente, un fallo tras ellos."""

    chunks: list[ModelResponseStream]
    error: Exception | None = None

    def __iter__(self) -> Iterator[ModelResponseStream]:
        yield from self.chunks
        if self.error is not None:
            raise self.error


class ClosableLiteStream:
    """Stream de LiteLLM que registra si se cierra y cuántos chunks se han leído.

    `delay_s` simula un proveedor lento: espera antes de cada chunk salvo el primero.
    """

    def __init__(self, chunks: list[ModelResponseStream], *, delay_s: float = 0.0) -> None:
        self._chunks = chunks
        self._delay_s = delay_s
        self.consumed = 0
        self.closed = False

    def __iter__(self) -> "ClosableLiteStream":
        return self

    def __next__(self) -> ModelResponseStream:
        if self.closed or self.consumed == len(self._chunks):
            raise StopIteration
        if self.consumed and self._delay_s:
            time.sleep(self._delay_s)
        self.consumed += 1
        return self._chunks[self.consumed - 1]

    def close(self) -> None:
        self.closed = True


class GatedLiteStream:
    """Stream de LiteLLM que entrega el primer chunk y retiene el resto hasta `release()`.

    Deja un stream abierto a medias sin depender del reloj, para probar qué ocurre mientras
    tanto. La espera tiene un tope: un test roto falla en lugar de colgar el hilo que itera.
    """

    def __init__(self, chunks: list[ModelResponseStream], *, timeout_s: float = 10.0) -> None:
        self._chunks = iter(chunks)
        self._timeout_s = timeout_s
        self._gate = threading.Event()
        self._first = True

    def __iter__(self) -> "GatedLiteStream":
        return self

    def __next__(self) -> ModelResponseStream:
        if self._first:
            self._first = False
        elif not self._gate.wait(self._timeout_s):
            raise AssertionError("GatedLiteStream: nadie liberó el stream")
        return next(self._chunks)

    def release(self) -> None:
        self._gate.set()

    def close(self) -> None:
        self._gate.set()


_LITELLM_REQUEST = httpx.Request("POST", "https://llm.invalid/v1/chat")


def make_litellm_error(
    kind: str, *, model: str = "claude-haiku-5-5", provider: str = "anthropic"
) -> Exception:
    """Excepción real de LiteLLM por categoría (401, 403, 400, 404, 429, 500, 503, 529,
    timeout, connection, content_policy, context_window)."""
    args = {"message": f"error {kind} del proveedor", "model": model, "llm_provider": provider}
    if kind == "timeout":
        return litellm.Timeout(**args)
    if kind == "connection":
        return litellm.APIConnectionError(**args, request=_LITELLM_REQUEST)
    if kind == "content_policy":
        return litellm.ContentPolicyViolationError(**args)
    if kind == "context_window":
        return litellm.ContextWindowExceededError(**args)
    status = int(kind)
    response = httpx.Response(status, request=_LITELLM_REQUEST)
    classes: dict[int, Any] = {
        400: litellm.BadRequestError,
        401: litellm.AuthenticationError,
        403: litellm.PermissionDeniedError,
        404: litellm.NotFoundError,
        429: litellm.RateLimitError,
        500: litellm.InternalServerError,
        503: litellm.ServiceUnavailableError,
    }
    if status in classes:
        return classes[status](**args, response=response)  # type: ignore[no-any-return]
    return litellm.APIError(status_code=status, **args, response=response)


class HeldCall:
    """Retiene una llamada asíncrona de `FakeLiteLLM` hasta que el test la libera.

    Se pone en la cola en lugar de la respuesta. `started` avisa de que la llamada ha llegado al
    LLM simulado y `release()` deja que devuelva `response` (o que la lance, si es una
    excepción). Sirve para probar qué ocurre mientras una consulta está en curso.
    """

    def __init__(self, response: ModelResponse | Exception) -> None:
        self.response = response
        self.started = asyncio.Event()
        self._released = asyncio.Event()

    def release(self) -> None:
        self._released.set()

    async def wait_released(self) -> None:
        await self._released.wait()


LiteScript = (
    ModelResponse
    | LiteStream
    | ClosableLiteStream
    | GatedLiteStream
    | list[ModelResponseStream]
    | Exception
    | HeldCall
)


@dataclass
class FakeLiteLLM:
    """Sustituye a `litellm.completion`/`acompletion` y a las esperas de la pasarela.

    `script` asigna a cada modelo (`proveedor/modelo`) una cola de respuestas: un
    `ModelResponse`, chunks (lista o `LiteStream`) para las llamadas en streaming, una
    excepción, que se lanza al hacer la llamada, o un `HeldCall`, que retiene una llamada
    asíncrona hasta que el test la libera.
    """

    script: dict[str, list[LiteScript]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    sleeps: list[float] = field(default_factory=list)

    def _next(self, kwargs: dict[str, Any]) -> LiteScript:
        self.calls.append(kwargs)
        queue = self.script.get(kwargs["model"])
        if not queue:
            raise AssertionError(f"FakeLiteLLM: sin respuestas para {kwargs['model']}")
        response = queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    @staticmethod
    def _deliver(response: LiteScript, kwargs: dict[str, Any]) -> Any:
        if isinstance(response, HeldCall):
            raise AssertionError("FakeLiteLLM: solo una llamada asíncrona puede retenerse")
        if kwargs.get("stream"):
            return iter(response) if not isinstance(response, ModelResponse) else iter([])
        return response

    def completion(self, **kwargs: Any) -> Any:
        return self._deliver(self._next(kwargs), kwargs)

    async def acompletion(self, **kwargs: Any) -> Any:
        response = self._next(kwargs)
        if not isinstance(response, HeldCall):
            return self._deliver(response, kwargs)
        response.started.set()
        await response.wait_released()
        if isinstance(response.response, Exception):
            raise response.response
        return response.response

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    async def asleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def models_called(self) -> list[str]:
        return [call["model"] for call in self.calls]


@pytest.fixture(autouse=True)
def reset_structured_logging() -> Iterator[None]:
    """Cada test empieza y acaba con structlog sin configurar y sin el handler de la app."""
    from app.logging_config import reset_logging

    reset_logging()
    yield
    reset_logging()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, ANTHROPIC_API_KEY=FAKE_KEY, GEMINI_API_KEY=FAKE_GEMINI_KEY
    )


@pytest.fixture
def settings_without_key() -> Settings:
    return Settings(_env_file=None, ANTHROPIC_API_KEY=None)  # type: ignore[call-arg]


@pytest.fixture
def fake_client() -> Callable[..., FakeClient]:
    return FakeClient


@pytest.fixture
async def serve(settings: Settings, anyio_backend: str) -> AsyncIterator[Callable[..., Any]]:
    """Fábrica del cliente de pruebas de las sesiones (`tests.session_api.Api`) con la cola de
    respuestas del LLM; cierra los clientes al terminar."""
    # Se importa aquí: ese módulo importa los dobles de este.
    from tests.session_api import BACKUP, PRIMARY, Api

    async with AsyncExitStack() as stack:

        def build(
            *responses: LiteScript,
            backup: Sequence[LiteScript] = (),
            config: Settings | None = None,
            store: Any = None,
            extractor: Any = None,
            middleware: bool = False,
        ) -> Any:
            fake = FakeLiteLLM({PRIMARY: list(responses), BACKUP: list(backup)})
            api = Api(config or settings, fake, store, extractor, middleware=middleware)
            stack.push_async_callback(api.client.aclose)
            return api

        yield build
