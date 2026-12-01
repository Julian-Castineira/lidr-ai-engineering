"""Pasarela multiproveedor: contrato, política de reintentos y fallback, y registro."""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from app.config import Settings
from app.services.llm_gateway import LLMGateway, map_litellm_error
from app.services.schemas import ChatMessage, QueryError, QueryResult
from tests.conftest import (
    FAKE_GEMINI_KEY,
    FAKE_KEY,
    FakeLiteLLM,
    make_litellm_error,
    make_model_response,
)

pytestmark = pytest.mark.anyio

PRIMARY = "anthropic/claude-haiku-5-5"
BACKUP = "gemini/gemini-3.5-flash-lite"
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Transcripción confidencial"}]
ROOT = Path(__file__).resolve().parents[2]


def gateway(settings: Settings, fake: FakeLiteLLM) -> LLMGateway:
    return LLMGateway.from_settings(
        settings,
        completion=fake.completion,
        acompletion=fake.acompletion,
        sleep=fake.sleep,
        asleep=fake.asleep,
    )


async def ask(settings: Settings, fake: FakeLiteLLM, **kwargs: Any) -> QueryResult | QueryError:
    return await gateway(settings, fake).acomplete(MESSAGES, system="Eres un estimador", **kwargs)


def backup_response(**kwargs: Any) -> Any:
    return make_model_response("Estimación de Gemini", model="gemini-3.5-flash-lite", **kwargs)


async def test_primary_answers_with_full_contract(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_model_response("Hola", input_tokens=4_000, output_tokens=1_000)]}
    )

    result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert result.content == "Hola"
    assert result.model == "claude-haiku-5-5"
    assert result.provider == "anthropic"
    assert (result.input_tokens, result.output_tokens) == (4_000, 1_000)
    assert result.latency_ms >= 0
    assert result.cost_usd == pytest.approx(0.0009)
    assert result.stop_reason == "stop"
    assert (result.fallback_used, result.attempts) == (False, 1)
    assert fake.models_called() == [PRIMARY]


async def test_request_parameters(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response()]})

    await ask(settings, fake, max_tokens=512, effort="low")

    call = fake.calls[0]
    assert call["messages"] == [{"role": "system", "content": "Eres un estimador"}, *MESSAGES]
    assert call["max_tokens"] == 512
    assert call["reasoning_effort"] == "low"
    assert call["api_key"] == FAKE_KEY
    assert call["num_retries"] == 0
    assert call["max_retries"] == 0
    assert call["timeout"] == settings.timeout_s
    for sampling in ("temperature", "top_p", "top_k"):
        assert sampling not in call


async def test_defaults_come_from_settings(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response()]})

    await ask(settings, fake)

    assert fake.calls[0]["max_tokens"] == settings.max_tokens
    assert "reasoning_effort" not in fake.calls[0]  # sin effort configurado no se envía


async def test_gemini_effort_is_capped_at_high(settings: Settings) -> None:
    gemini_primary = settings.model_copy(
        update={"provider": "gemini", "model": "gemini-3.5-flash-lite", "fallback_models": []}
    )
    fake = FakeLiteLLM({BACKUP: [backup_response()]})

    await ask(gemini_primary, fake, effort="max")

    assert fake.calls[0]["reasoning_effort"] == "high"
    assert fake.calls[0]["api_key"] == FAKE_GEMINI_KEY


async def test_rate_limit_is_retried_with_backoff(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("429"), make_model_response()]})

    result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert (result.provider, result.attempts, result.fallback_used) == ("anthropic", 2, False)
    assert fake.sleeps == [0.5]


async def test_exhausted_retries_rotate_to_the_backup(settings: Settings) -> None:
    timeouts = [make_litellm_error("timeout") for _ in range(3)]
    fake = FakeLiteLLM({PRIMARY: timeouts, BACKUP: [backup_response()]})

    result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert fake.models_called() == [PRIMARY, PRIMARY, PRIMARY, BACKUP]
    assert fake.sleeps == [0.5, 1.0]
    assert (result.provider, result.model) == ("gemini", "gemini-3.5-flash-lite")
    assert (result.fallback_used, result.attempts) == (True, 4)


async def test_server_error_rotates_without_retrying(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("529")], BACKUP: [backup_response()]})

    result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert fake.models_called() == [PRIMARY, BACKUP]
    assert fake.sleeps == []
    assert result.fallback_used is True


@pytest.mark.parametrize(
    ("kind", "error_type"),
    [("401", "authentication"), ("403", "permission"), ("400", "bad_request")],
)
async def test_non_recoverable_errors_are_propagated(
    settings: Settings, kind: str, error_type: str
) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error(kind)], BACKUP: [backup_response()]})

    result = await ask(settings, fake)

    assert isinstance(result, QueryError)
    assert result.error_type == error_type
    assert fake.models_called() == [PRIMARY]


@pytest.mark.parametrize(
    "refusal",
    [
        make_model_response(None, finish_reason="content_filter"),
        make_litellm_error("content_policy"),
    ],
    ids=["finish_reason", "excepcion"],
)
async def test_refusal_is_not_routed_around(settings: Settings, refusal: Any) -> None:
    fake = FakeLiteLLM({PRIMARY: [refusal], BACKUP: [backup_response()]})

    result = await ask(settings, fake)

    assert isinstance(result, QueryError)
    assert result.error_type == "refusal"
    assert fake.models_called() == [PRIMARY]


async def test_all_providers_failed(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("500")],
            BACKUP: [make_litellm_error("503", model="gemini-3.5-flash-lite", provider="gemini")],
        }
    )

    result = await ask(settings, fake)

    assert isinstance(result, QueryError)
    assert result.error_type == "all_providers_failed"


async def test_single_model_chain_returns_its_own_error(settings: Settings) -> None:
    single = settings.model_copy(update={"fallback_models": []})
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("500")]})

    result = await ask(single, fake)

    assert isinstance(result, QueryError)
    assert result.error_type == "server"


async def test_truncated_backup_response_is_flagged(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {PRIMARY: [make_litellm_error("529")], BACKUP: [backup_response(finish_reason="length")]}
    )

    with capture_logs() as events:
        result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert result.stop_reason == "length"
    (truncated,) = [e for e in events if e["event"] == "llm_response_truncated"]
    assert truncated["log_level"] == "warning"
    assert (truncated["provider"], truncated["model"]) == ("gemini", "gemini-3.5-flash-lite")


async def test_backup_cost_uses_its_own_price(settings: Settings) -> None:
    fake = FakeLiteLLM(
        {
            PRIMARY: [make_litellm_error("529")],
            BACKUP: [backup_response(input_tokens=4_000, output_tokens=2_000)],
        }
    )

    result = await ask(settings, fake)

    assert isinstance(result, QueryResult)
    assert result.cost_usd == pytest.approx(0.0062)


async def test_model_without_price_has_no_cost(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_model_response(model="claude-modelo-sin-precio")]})
    unknown = settings.model_copy(update={"model": "claude-modelo-sin-precio"})
    fake.script = {"anthropic/claude-modelo-sin-precio": fake.script[PRIMARY]}

    result = await ask(unknown, fake)

    assert isinstance(result, QueryResult)
    assert result.cost_usd is None


async def test_missing_primary_key_is_a_configuration_error(settings: Settings) -> None:
    without_key = settings.model_copy(update={"anthropic_api_key": None})
    fake = FakeLiteLLM()

    result = await ask(without_key, fake)

    assert isinstance(result, QueryError)
    assert result.error_type == "configuration"
    assert "ANTHROPIC_API_KEY" in result.error
    assert fake.calls == []


async def test_failed_attempts_are_logged_without_content(settings: Settings) -> None:
    fake = FakeLiteLLM({PRIMARY: [make_litellm_error("529")], BACKUP: [backup_response()]})

    with capture_logs() as events:
        await ask(settings, fake)

    (failure,) = [e for e in events if e["event"] == "llm_call_failed"]
    assert failure["log_level"] == "warning"
    assert failure["provider"] == "anthropic"
    assert failure["model"] == "claude-haiku-5-5"
    assert failure["error_type"] == "server"
    assert failure["attempt"] == 1
    assert failure["action"] == "rotate"
    assert "Transcripción confidencial" not in str(events)
    assert FAKE_KEY not in str(events)


@pytest.mark.parametrize(
    ("kind", "error_type"),
    [
        ("400", "bad_request"),
        ("401", "authentication"),
        ("403", "permission"),
        ("404", "not_found"),
        ("429", "rate_limit"),
        ("500", "server"),
        ("503", "server"),
        ("529", "server"),
        ("timeout", "timeout"),
        ("connection", "connection"),
        ("content_policy", "refusal"),
        ("context_window", "bad_request"),
    ],
)
def test_map_litellm_error(kind: str, error_type: str) -> None:
    error = map_litellm_error(make_litellm_error(kind))

    assert error.error_type == error_type


async def test_backup_without_key_is_skipped(settings: Settings) -> None:
    without_gemini = settings.model_copy(update={"gemini_api_key": None})

    with capture_logs() as events:
        chain = gateway(without_gemini, FakeLiteLLM()).routes

    assert [route.litellm_model for route in chain] == [PRIMARY]
    (skipped,) = [e for e in events if e["event"] == "llm_fallback_skipped"]
    assert skipped["missing"] == "GEMINI_API_KEY"
    assert FAKE_KEY not in str(events)


def test_route_repr_hides_the_key(settings: Settings) -> None:
    routes = gateway(settings, FakeLiteLLM()).routes

    assert FAKE_KEY not in repr(routes)
    assert FAKE_GEMINI_KEY not in repr(routes)


def test_import_does_not_load_dotenv_or_touch_the_network(tmp_path: Path) -> None:
    # Un proceso limpio en un directorio con su propio .env: importar la pasarela no debe
    # copiar ese .env a os.environ (LiteLLM lo hace en modo DEV) ni pedir el mapa de precios.
    (tmp_path / ".env").write_text("CANARY_SECRET=valor-de-prueba\n", encoding="utf-8")
    code = (
        "import os, socket\n"
        "def blocked(*a, **k): raise RuntimeError('red bloqueada')\n"
        "socket.socket.connect = blocked\n"
        "import app.services.llm_gateway\n"
        "print('CANARY_SECRET' in os.environ)\n"
    )
    # Sin las variables que fija conftest: es la pasarela la que debe fijarlas.
    env = {k: v for k, v in os.environ.items() if not k.startswith("LITELLM_")}
    env["PYTHONPATH"] = str(ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"
