import anthropic
import anyio
import pytest
from anthropic.types import Message

from tests.conftest import (
    FakeLiteLLM,
    HeldCall,
    make_connection_error,
    make_litellm_error,
    make_message,
    make_model_response,
    make_status_error,
    make_timeout_error,
)

MODEL = "anthropic/claude-haiku-5-5"


def test_make_message_builds_valid_sdk_message() -> None:
    message = make_message("hola", thinking="", refusal_category=None)

    assert isinstance(message, Message)
    assert [block.type for block in message.content] == ["thinking", "text"]
    assert message.usage.input_tokens == 10_000


def test_make_refusal_message_has_stop_details() -> None:
    message = make_message(None, stop_reason="refusal", refusal_category="cyber")

    assert message.stop_details is not None
    assert message.stop_details.category == "cyber"


def test_make_status_error_uses_sdk_classes() -> None:
    assert isinstance(make_status_error(401), anthropic.AuthenticationError)
    assert isinstance(make_status_error(529), anthropic.InternalServerError)
    assert make_status_error(429).status_code == 429


def test_network_errors_use_sdk_classes() -> None:
    assert isinstance(make_timeout_error(), anthropic.APITimeoutError)
    assert isinstance(make_connection_error(), anthropic.APIConnectionError)


# --- FakeLiteLLM: llamada retenida --------------------------------------------------------------


@pytest.mark.anyio
async def test_held_call_waits_until_it_is_released() -> None:
    held = HeldCall(make_model_response("primera"))
    fake = FakeLiteLLM({MODEL: [held, make_model_response("segunda")]})
    results: list[str] = []

    async def call() -> None:
        response = await fake.acompletion(model=MODEL, messages=[])
        results.append(response.choices[0].message.content)

    with anyio.fail_after(5):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(call)
            await held.started.wait()
            # La llamada ya está registrada, pero no devuelve nada hasta que se libera.
            assert len(fake.calls) == 1
            assert results == []
            # Mientras tanto, otra llamada se atiende con normalidad.
            await call()
            assert results == ["segunda"]
            held.release()

    assert results == ["segunda", "primera"]


@pytest.mark.anyio
async def test_held_call_can_fail_when_it_is_released() -> None:
    error = make_litellm_error("timeout")
    held = HeldCall(error)
    fake = FakeLiteLLM({MODEL: [held]})
    errors: list[Exception] = []

    async def call() -> None:
        try:
            await fake.acompletion(model=MODEL, messages=[])
        except type(error) as exc:
            errors.append(exc)

    with anyio.fail_after(5):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(call)
            await held.started.wait()
            assert errors == []
            held.release()

    assert errors == [error]


def test_held_call_cannot_be_used_by_a_synchronous_call() -> None:
    fake = FakeLiteLLM({MODEL: [HeldCall(make_model_response())]})

    with pytest.raises(AssertionError, match="asíncrona"):
        fake.completion(model=MODEL, messages=[])


@pytest.mark.anyio
async def test_async_calls_without_a_hold_return_immediately() -> None:
    error = make_litellm_error("529")
    fake = FakeLiteLLM({MODEL: [make_model_response("directa"), error]})

    response = await fake.acompletion(model=MODEL, messages=[])

    assert response.choices[0].message.content == "directa"
    with pytest.raises(type(error)) as raised:
        await fake.acompletion(model=MODEL, messages=[])
    assert raised.value is error
    assert fake.models_called() == [MODEL, MODEL]
