"""Estado de las sesiones: historial con ventana, sesión con candado de turno y almacén."""

import threading
import uuid
from collections.abc import Callable

import pytest

from app.config import Settings
from app.schemas.session import ProjectMetadata
from app.services.sessions import (
    ConversationHistory,
    InMemorySessionStore,
    Session,
    build_session_store,
)

ATLAS = ProjectMetadata(project_name="Atlas", assumed_team_size=3)
UNKNOWN_ID = "3f2a9c1e-5b7d-4e8a-9c1f-2d3e4f5a6b7c"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_store(
    clock: Callable[[], float] | None = None,
    *,
    max_sessions: int = 100,
    ttl_s: int = 3_600,
    max_turns: int = 6,
    max_history_chars: int = 100_000,
) -> InMemorySessionStore:
    return InMemorySessionStore(
        max_sessions=max_sessions,
        ttl_s=ttl_s,
        max_turns=max_turns,
        max_history_chars=max_history_chars,
        clock=clock or FakeClock(),
    )


def make_session(max_turns: int = 6, max_chars: int = 100_000) -> Session:
    return Session(UNKNOWN_ID, ConversationHistory(max_turns, max_chars))


def fill(history: ConversationHistory, turns: int) -> None:
    for number in range(1, turns + 1):
        history.append_turn(f"mensaje {number}", f"estimación {number}")


def contents(history: ConversationHistory) -> list[str]:
    return [message["content"] for message in history.to_messages_list()]


def commit(session: Session, number: int, metadata: ProjectMetadata | None = None) -> None:
    session.commit_turn(
        user_message=f"mensaje {number}",
        estimation=f"estimación {number}",
        project_metadata=metadata or ProjectMetadata(),
    )


# --- ConversationHistory -----------------------------------------------------------------------


def test_empty_history_has_no_messages() -> None:
    history = ConversationHistory(max_turns=6, max_chars=100_000)

    assert history.to_messages_list() == []
    assert (len(history), history.chars, history.max_turns) == (0, 0, 6)


def test_messages_keep_the_order_and_alternate_roles() -> None:
    history = ConversationHistory(max_turns=6, max_chars=100_000)

    fill(history, 2)

    assert history.to_messages_list() == [
        {"role": "user", "content": "mensaje 1"},
        {"role": "assistant", "content": "estimación 1"},
        {"role": "user", "content": "mensaje 2"},
        {"role": "assistant", "content": "estimación 2"},
    ]
    assert len(history) == 2
    assert history.chars == sum(len(text) for text in contents(history))


def test_window_keeps_the_most_recent_turns() -> None:
    history = ConversationHistory(max_turns=6, max_chars=100_000)

    fill(history, 8)

    assert len(history) == 6
    assert contents(history) == [
        text for number in range(3, 9) for text in (f"mensaje {number}", f"estimación {number}")
    ]


@pytest.mark.parametrize("max_turns", [1, 2, 6])
def test_window_never_exceeds_the_maximum(max_turns: int) -> None:
    history = ConversationHistory(max_turns=max_turns, max_chars=100_000)

    for number in range(1, 10):
        history.append_turn(f"mensaje {number}", f"estimación {number}")
        messages = history.to_messages_list()
        assert len(history) == min(number, max_turns)
        assert len(messages) == 2 * len(history)
        assert [message["role"] for message in messages] == ["user", "assistant"] * len(history)
        assert messages[-1]["content"] == f"estimación {number}"


def test_budget_drops_the_oldest_turns() -> None:
    """Escenario «Turnos largos»: 1.000 caracteres y tres turnos de 400."""
    history = ConversationHistory(max_turns=6, max_chars=1_000)
    history.append_turn("a" * 200, "b" * 200)
    history.append_turn("c" * 200, "d" * 200)

    history.append_turn("e" * 200, "f" * 200)

    assert len(history) == 2
    assert history.chars == 800
    assert contents(history) == ["c" * 200, "d" * 200, "e" * 200, "f" * 200]


def test_turn_larger_than_the_budget_is_kept_alone() -> None:
    """Escenario «Un turno mayor que el presupuesto»: 1.000 caracteres y un turno de 1.500."""
    history = ConversationHistory(max_turns=6, max_chars=1_000)
    history.append_turn("a" * 200, "b" * 200)

    history.append_turn("c" * 500, "d" * 1_000)

    assert len(history) == 1
    assert history.chars == 1_500
    assert contents(history) == ["c" * 500, "d" * 1_000]


def test_last_turn_is_kept_even_if_it_exceeds_the_budget() -> None:
    history = ConversationHistory(max_turns=6, max_chars=1_000)

    history.append_turn("a" * 2_000, "b")

    assert len(history) == 1
    assert contents(history) == ["a" * 2_000, "b"]


def test_history_may_fill_the_budget_exactly() -> None:
    history = ConversationHistory(max_turns=6, max_chars=800)

    history.append_turn("a" * 200, "b" * 200)
    history.append_turn("c" * 200, "d" * 200)

    assert len(history) == 2
    assert history.chars == 800


def test_budget_recovers_after_a_large_turn() -> None:
    history = ConversationHistory(max_turns=6, max_chars=1_000)
    history.append_turn("a" * 1_500, "b")

    history.append_turn("c" * 100, "d" * 100)
    history.append_turn("e" * 100, "f" * 100)

    assert len(history) == 2
    assert history.chars == 400


def test_returned_list_is_a_copy() -> None:
    history = ConversationHistory(max_turns=6, max_chars=100_000)
    fill(history, 2)
    expected = history.to_messages_list()

    messages = history.to_messages_list()
    messages[0]["content"] = "otro texto"
    messages.clear()

    assert history.to_messages_list() == expected
    assert len(history) == 2


# --- Session -----------------------------------------------------------------------------------


def test_new_session_is_empty() -> None:
    session = make_session()

    state = session.state()

    assert session.session_id == UNKNOWN_ID
    assert (state.turn_count, state.history_turns, state.history_chars) == (0, 0, 0)
    assert state.max_turns == 6
    assert state.project_metadata.is_empty()
    assert session.messages() == []


def test_commit_turn_saves_the_turn_and_the_memory() -> None:
    session = make_session()

    state = session.commit_turn(
        user_message="mensaje 1", estimation="estimación 1", project_metadata=ATLAS
    )

    assert state == session.state()
    assert (state.turn_count, state.history_turns) == (1, 1)
    assert state.history_chars == len("mensaje 1") + len("estimación 1")
    assert state.project_metadata == ATLAS
    assert session.messages() == [
        {"role": "user", "content": "mensaje 1"},
        {"role": "assistant", "content": "estimación 1"},
    ]


def test_turn_count_keeps_growing_past_the_window() -> None:
    session = make_session(max_turns=2)

    for number in range(1, 4):
        commit(session, number)

    state = session.state()
    assert (state.turn_count, state.history_turns, state.max_turns) == (3, 2, 2)
    assert [message["content"] for message in session.messages()] == [
        "mensaje 2",
        "estimación 2",
        "mensaje 3",
        "estimación 3",
    ]


def test_state_is_a_snapshot() -> None:
    session = make_session()
    before = session.state()

    commit(session, 1, ATLAS)

    assert (before.turn_count, before.history_turns) == (0, 0)
    assert before.project_metadata.is_empty()
    assert session.state().turn_count == 1


def test_messages_are_a_copy() -> None:
    session = make_session()
    commit(session, 1)

    session.messages().clear()

    assert len(session.messages()) == 2


def test_only_one_turn_at_a_time() -> None:
    session = make_session()

    assert session.try_begin_turn() is True
    assert session.try_begin_turn() is False
    session.end_turn()
    assert session.try_begin_turn() is True


def test_turn_in_progress_does_not_block_reading_the_state() -> None:
    session = make_session()
    assert session.try_begin_turn() is True

    commit(session, 1, ATLAS)

    assert session.state().turn_count == 1
    assert len(session.messages()) == 2


def test_turn_lock_is_exclusive_between_threads() -> None:
    session = make_session()
    barrier = threading.Barrier(8)
    results: list[bool] = []

    def attempt() -> None:
        barrier.wait()
        results.append(session.try_begin_turn())

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count(True) == 1
    assert len(results) == 8


def test_turn_can_be_released_from_another_thread() -> None:
    """El turno en streaming lo cierra un hilo distinto del que lo abrió."""
    session = make_session()
    assert session.try_begin_turn() is True

    thread = threading.Thread(target=session.end_turn)
    thread.start()
    thread.join()

    assert session.try_begin_turn() is True


def test_session_and_state_hide_the_content_in_their_repr() -> None:
    session = make_session()
    session.commit_turn(
        user_message="Reunión con Ana Pérez",
        estimation="## Estimación: Portal de pedidos",
        project_metadata=ATLAS,
    )

    text = repr(session) + repr(session.state())

    for private in ("Ana Pérez", "Portal de pedidos", "Atlas", UNKNOWN_ID):
        assert private not in text


# --- InMemorySessionStore ----------------------------------------------------------------------


def test_ids_are_distinct_uuid4() -> None:
    store = make_store()

    first, second = store.create(), store.create()

    assert first.session_id != second.session_id
    for session in (first, second):
        parsed = uuid.UUID(session.session_id)
        assert parsed.version == 4
        assert str(parsed) == session.session_id


def test_id_generator_is_injectable() -> None:
    ids = iter(["id-1", "id-2"])
    store = InMemorySessionStore(
        max_sessions=10,
        ttl_s=60,
        max_turns=6,
        max_history_chars=1_000,
        id_factory=lambda: next(ids),
    )

    assert [store.create().session_id, store.create().session_id] == ["id-1", "id-2"]


def test_created_session_is_empty_and_uses_the_configured_window() -> None:
    store = make_store(max_turns=2, max_history_chars=1_000)

    session = store.create()

    state = session.state()
    assert (state.turn_count, state.history_turns, state.max_turns) == (0, 0, 2)
    assert state.project_metadata.is_empty()
    session.commit_turn(
        user_message="a" * 600, estimation="b" * 300, project_metadata=ProjectMetadata()
    )
    session.commit_turn(
        user_message="c" * 100, estimation="d" * 100, project_metadata=ProjectMetadata()
    )
    assert session.state().history_turns == 1


def test_get_returns_the_stored_session() -> None:
    store = make_store()
    session = store.create()

    assert store.get(session.session_id) is session


def test_unknown_id_returns_none() -> None:
    store = make_store()
    store.create()

    assert store.get(UNKNOWN_ID) is None
    assert store.get("no-es-un-uuid") is None


def test_session_expires_after_the_ttl() -> None:
    clock = FakeClock()
    store = make_store(clock, ttl_s=3_600)
    session = store.create()

    clock.advance(3_600)

    assert store.get(session.session_id) is None
    # Y no vuelve: ni más tarde ni contada como activa.
    clock.advance(10)
    assert store.get(session.session_id) is None
    assert store.active_count() == 0


def test_session_is_alive_just_before_the_ttl() -> None:
    clock = FakeClock()
    store = make_store(clock, ttl_s=3_600)
    session = store.create()

    clock.advance(3_599)

    assert store.get(session.session_id) is session


def test_activity_renews_the_expiry() -> None:
    """Escenario «La actividad renueva la caducidad»: consulta a los 3.000 s y a los 6.000 s."""
    clock = FakeClock()
    store = make_store(clock, ttl_s=3_600)
    session = store.create()

    clock.advance(3_000)
    assert store.get(session.session_id) is session
    clock.advance(3_000)

    assert store.get(session.session_id) is session


def test_save_counts_as_activity() -> None:
    clock = FakeClock()
    store = make_store(clock, ttl_s=3_600)
    session = store.create()

    clock.advance(3_000)
    store.save(session)
    clock.advance(3_000)

    assert store.get(session.session_id) is session


def test_oldest_activity_session_is_discarded_at_the_maximum() -> None:
    """Escenario «Máximo de sesiones»: máximo 2 y una tercera sesión."""
    clock = FakeClock()
    store = make_store(clock, max_sessions=2)
    first = store.create()
    clock.advance(1)
    second = store.create()
    clock.advance(1)

    third = store.create()

    assert store.get(first.session_id) is None
    assert store.get(second.session_id) is second
    assert store.get(third.session_id) is third
    assert store.active_count() == 2


def test_activity_protects_a_session_from_being_discarded() -> None:
    clock = FakeClock()
    store = make_store(clock, max_sessions=2)
    first = store.create()
    clock.advance(1)
    second = store.create()
    clock.advance(1)
    assert store.get(first.session_id) is first

    third = store.create()

    assert store.get(second.session_id) is None
    assert store.get(first.session_id) is first
    assert store.get(third.session_id) is third


def test_save_stores_again_a_session_discarded_during_its_turn() -> None:
    store = make_store(max_sessions=2)
    first = store.create()
    assert first.try_begin_turn() is True
    second = store.create()
    third = store.create()
    assert store.get(first.session_id) is None

    commit(first, 1, ATLAS)
    store.save(first)
    first.end_turn()

    assert store.get(first.session_id) is first
    assert first.state().project_metadata == ATLAS
    # El máximo se sigue respetando: sale la de actividad más antigua.
    assert store.active_count() == 2
    assert store.get(second.session_id) is None
    assert store.get(third.session_id) is third


def test_save_stores_again_a_session_that_expired_during_its_turn() -> None:
    clock = FakeClock()
    store = make_store(clock, ttl_s=60)
    session = store.create()

    clock.advance(61)
    store.save(session)

    assert store.get(session.session_id) is session


def test_active_count_ignores_expired_sessions() -> None:
    clock = FakeClock()
    store = make_store(clock, ttl_s=3_600)
    store.create()
    clock.advance(3_000)
    recent = store.create()
    assert store.active_count() == 2

    clock.advance(1_000)

    assert store.active_count() == 1
    assert store.get(recent.session_id) is recent


def test_expired_sessions_do_not_take_the_place_of_active_ones() -> None:
    clock = FakeClock()
    store = make_store(clock, max_sessions=2, ttl_s=60)
    store.create()
    store.create()
    clock.advance(61)

    first = store.create()
    second = store.create()

    assert store.active_count() == 2
    assert store.get(first.session_id) is first
    assert store.get(second.session_id) is second


def test_sessions_are_isolated() -> None:
    store = make_store()
    first, second = store.create(), store.create()

    commit(first, 1, ATLAS)

    assert second.state().project_metadata.is_empty()
    assert second.state().turn_count == 0
    assert second.messages() == []


def test_concurrent_creation_respects_the_maximum() -> None:
    store = make_store(max_sessions=5)
    barrier = threading.Barrier(8)
    created: list[str] = []

    def create() -> None:
        barrier.wait()
        for _ in range(10):
            created.append(store.create().session_id)

    threads = [threading.Thread(target=create) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(set(created)) == 80
    assert store.active_count() == 5
    assert sum(store.get(session_id) is not None for session_id in created) == 5


def test_store_built_from_the_settings(settings: Settings) -> None:
    configured = settings.model_copy(
        update={
            "session_max_sessions": 3,
            "session_ttl_s": 120,
            "session_max_turns": 2,
            "session_max_history_chars": 5_000,
        }
    )

    store = build_session_store(configured)

    assert isinstance(store, InMemorySessionStore)
    assert (store.max_sessions, store.ttl_s) == (3, 120)
    assert store.create().state().max_turns == 2


def test_store_built_with_the_default_settings(settings: Settings) -> None:
    store = build_session_store(settings)

    assert (store.max_sessions, store.ttl_s) == (100, 3_600)
    assert store.create().state().max_turns == 6
