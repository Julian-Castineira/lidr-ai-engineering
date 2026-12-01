"""Dobles de prueba del SDK de Anthropic: sin red, sin API key real y sin coste."""

import asyncio
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Message, RefusalStopDetails, TextBlock, ThinkingBlock, Usage

from app.config import Settings

FAKE_KEY = "fake-test-key-not-a-real-secret"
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


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, ANTHROPIC_API_KEY=FAKE_KEY)  # type: ignore[call-arg]


@pytest.fixture
def settings_without_key() -> Settings:
    return Settings(_env_file=None, ANTHROPIC_API_KEY=None)  # type: ignore[call-arg]


@pytest.fixture
def fake_client() -> Callable[..., FakeClient]:
    return FakeClient
