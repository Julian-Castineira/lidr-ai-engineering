"""Estado de la conversación de la interfaz: sus transiciones, sin Streamlit ni red."""

import dataclasses
from typing import Any

from app.schemas.session import ProjectMetadata, SessionEstimationResponse, SessionStateResponse
from app.ui.conversation import CompletedTurn, Conversation
from app.ui.estimation_client import EstimationFailure, EstimationSuccess

SESSION_ID = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"
ATLAS = ProjectMetadata(project_name="Atlas", assumed_team_size=3)
FAILURE = EstimationFailure(kind="service", message="Ningún proveedor de IA está disponible.")


def state(turn_count: int = 0, memory: ProjectMetadata | None = None) -> SessionStateResponse:
    return SessionStateResponse.model_validate(
        {
            "session_id": SESSION_ID,
            "turn_count": turn_count,
            "history_turns": min(turn_count, 6),
            "max_turns": 6,
            "project_metadata": memory or ProjectMetadata(),
        }
    )


def success(turn: int = 1, **overrides: Any) -> EstimationSuccess:
    payload = {
        "estimation": "## Estimación: Atlas",
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "fallback_used": False,
        "cache_hit": False,
        "prompt_version": "v4",
        "usage": {"input_tokens": 4000, "output_tokens": 1500},
        "finish_reason": "stop",
        "latency_ms": 812.5,
        "cost_usd": 0.0011,
        "session_id": SESSION_ID,
        "turn": turn,
        "project_metadata": ATLAS,
        "memory_updated": True,
        "attachments": [],
    }
    response = SessionEstimationResponse.model_validate({**payload, **overrides})
    return EstimationSuccess(response, request_id=f"rid-{turn}")


def opened(turn_count: int = 0) -> Conversation:
    conversation = Conversation()
    conversation.open(state(turn_count))
    return conversation


def test_new_conversation_is_empty() -> None:
    conversation = Conversation()

    assert conversation.session_id is None
    assert conversation.turns == []
    assert conversation.memory.is_empty()
    assert conversation.last is None
    assert not conversation.pending
    assert not conversation.out_of_sync


def test_open_takes_the_session_of_the_service() -> None:
    conversation = Conversation()

    conversation.open(state(memory=ATLAS))

    assert conversation.session_id == SESSION_ID
    assert conversation.memory == ATLAS
    assert conversation.known_turns == 0


def test_begin_send_marks_it_pending_and_forgets_the_last_result() -> None:
    conversation = opened()
    conversation.complete("Primer mensaje", (), success())

    conversation.begin_send()

    assert conversation.pending
    assert conversation.last is None
    assert len(conversation.turns) == 1


def test_complete_adds_the_turn_and_its_memory() -> None:
    conversation = opened()
    conversation.begin_send()
    result = success()

    conversation.complete("Primer mensaje", ("propuesta.pdf",), result)

    assert conversation.turns == [CompletedTurn("Primer mensaje", ("propuesta.pdf",), result)]
    assert conversation.memory == ATLAS
    assert conversation.known_turns == 1
    assert conversation.last is result
    assert not conversation.pending
    assert not conversation.out_of_sync


def test_consecutive_turns_are_in_sync() -> None:
    conversation = opened()

    for turn in (1, 2, 3):
        conversation.begin_send()
        conversation.complete(f"Mensaje {turn}", (), success(turn))

    assert [turn.result.response.turn for turn in conversation.turns] == [1, 2, 3]
    assert not conversation.out_of_sync


def test_a_turn_that_skips_a_number_is_out_of_sync() -> None:
    conversation = opened()
    conversation.begin_send()

    conversation.complete("Mensaje", (), success(turn=2))

    assert conversation.out_of_sync
    assert len(conversation.turns) == 1
    assert conversation.known_turns == 2


def test_fail_keeps_the_turns_and_waits_for_the_resync() -> None:
    conversation = opened()
    conversation.complete("Primer mensaje", (), success())
    conversation.begin_send()

    conversation.fail(FAILURE)

    assert len(conversation.turns) == 1
    assert conversation.last is FAILURE
    assert conversation.memory == ATLAS
    assert conversation.pending


def test_resync_without_a_new_turn_changes_nothing() -> None:
    conversation = opened()
    conversation.begin_send()
    conversation.fail(FAILURE)

    conversation.resync(state(turn_count=0, memory=ATLAS))

    assert not conversation.pending
    assert not conversation.out_of_sync
    assert conversation.memory.is_empty()
    assert conversation.last is FAILURE


def test_resync_with_a_turn_the_interface_has_not_seen() -> None:
    conversation = opened()
    conversation.begin_send()
    conversation.fail(FAILURE)

    conversation.resync(state(turn_count=1, memory=ATLAS))

    assert not conversation.pending
    assert conversation.out_of_sync
    assert conversation.memory == ATLAS
    assert conversation.known_turns == 1
    assert conversation.turns == []


def test_resync_that_fails_only_clears_the_pending_send() -> None:
    conversation = opened()
    conversation.begin_send()
    conversation.fail(FAILURE)

    conversation.resync(EstimationFailure(kind="unreachable", message="No responde."))

    assert not conversation.pending
    assert not conversation.out_of_sync
    assert conversation.last is FAILURE


def test_out_of_sync_is_sticky() -> None:
    conversation = opened()
    conversation.begin_send()
    conversation.fail(FAILURE)
    conversation.resync(state(turn_count=1))

    conversation.begin_send()
    conversation.complete("Otro mensaje", (), success(turn=2))

    assert conversation.out_of_sync


def test_a_completed_turn_keeps_names_not_documents() -> None:
    fields = {field.name: field.type for field in dataclasses.fields(CompletedTurn)}

    assert fields == {
        "message": str,
        "attachment_names": tuple[str, ...],
        "result": EstimationSuccess,
    }
