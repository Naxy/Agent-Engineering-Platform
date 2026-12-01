from pathlib import Path

import pytest

from agent_engineering.checkpoint import (
    AgentRunState,
    CheckpointConflict,
    CheckpointLeaseRejected,
    InMemoryCheckpointStore,
    RunStatus,
    SQLiteCheckpointStore,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.context import ContextSummary
from agent_engineering.models import Message, ToolCall
from agent_engineering.worker import SQLiteWorkerLeaseStore


def make_state() -> AgentRunState:
    return AgentRunState(
        run_id="run-123",
        status=RunStatus.RUNNING,
        messages=(
            Message(role="system", content="You are helpful"),
            Message(role="user", content="Calculate 2 + 2"),
            Message(
                role="assistant",
                tool_calls=(
                    ToolCall(id="call-1", name="add", arguments={"left": 2, "right": 2}),
                ),
            ),
        ),
        current_turn=1,
        tool_call_count=1,
        provider_state={"version": 1, "opaque": {"token": "resume-me"}},
    )


@pytest.mark.parametrize("store_factory", [InMemoryCheckpointStore, SQLiteCheckpointStore])
def test_checkpoint_store_round_trip_and_versions(store_factory, tmp_path: Path) -> None:
    store = (
        store_factory()
        if store_factory is InMemoryCheckpointStore
        else store_factory(tmp_path / "agent.db")
    )
    first = store.save(make_state())

    assert first.version == 1
    loaded = store.load("run-123")
    assert loaded == first
    assert loaded is not None
    assert loaded.messages[2].tool_calls[0].arguments == {"left": 2, "right": 2}

    updated = store.save(
        AgentRunState(
            run_id=loaded.run_id,
            status=RunStatus.COMPLETED,
            messages=loaded.messages + (Message(role="assistant", content="4"),),
            current_turn=2,
            tool_call_count=1,
            output="4",
            version=loaded.version,
            created_at=loaded.created_at,
        )
    )
    assert updated.version == 2
    assert updated.created_at == first.created_at
    assert store.load("run-123") == updated


@pytest.mark.parametrize("store_factory", [InMemoryCheckpointStore, SQLiteCheckpointStore])
def test_checkpoint_store_rejects_stale_writes(store_factory, tmp_path: Path) -> None:
    store = (
        store_factory()
        if store_factory is InMemoryCheckpointStore
        else store_factory(tmp_path / "agent.db")
    )
    saved = store.save(make_state())
    stale = make_state()

    with pytest.raises(CheckpointConflict, match="stale checkpoint"):
        store.save(stale, expected_version=0)

    assert store.load("run-123") == saved


def test_fenced_checkpoint_store_allows_only_one_initial_unfenced_save(tmp_path: Path) -> None:
    database = tmp_path / "fenced-initial.db"
    store = SQLiteFencedCheckpointStore(database)

    initial = store.save(make_state())

    assert initial.version == 1
    assert store.load(initial.run_id) == initial
    with pytest.raises(CheckpointConflict, match="initial checkpoint already exists"):
        store.save(make_state())
    assert store.load(initial.run_id) == initial

    lease_store = SQLiteWorkerLeaseStore(database)
    lease = lease_store.acquire(initial.run_id, "worker-a", 30)
    assert lease is not None
    completed = AgentRunState(
        run_id=initial.run_id,
        status=RunStatus.COMPLETED,
        messages=initial.messages + (Message(role="assistant", content="done"),),
        current_turn=2,
        tool_call_count=1,
        output="done",
        version=initial.version,
        created_at=initial.created_at,
    )
    committed = store.save_fenced(completed, lease)

    assert committed.version == 2
    assert committed.status == RunStatus.COMPLETED
    assert store.load(initial.run_id) == committed


def test_fenced_checkpoint_store_rejects_initial_save_during_active_lease(
    tmp_path: Path,
) -> None:
    database = tmp_path / "fenced-active-lease.db"
    store = SQLiteFencedCheckpointStore(database)
    lease_store = SQLiteWorkerLeaseStore(database)
    lease = lease_store.acquire("run-123", "worker-a", 30)
    assert lease is not None

    with pytest.raises(CheckpointLeaseRejected, match="worker lease is active"):
        store.save(make_state())

    assert store.load("run-123") is None


def test_checkpoint_state_rejects_invalid_counters() -> None:
    with pytest.raises(ValueError, match="must not be negative"):
        AgentRunState(run_id="run-123", status=RunStatus.PENDING, messages=(), current_turn=-1)


@pytest.mark.parametrize("store_factory", [InMemoryCheckpointStore, SQLiteCheckpointStore])
def test_checkpoint_persists_context_summary(store_factory, tmp_path: Path) -> None:
    store = (
        store_factory()
        if store_factory is InMemoryCheckpointStore
        else store_factory(tmp_path / "summary.db")
    )
    state = AgentRunState(
        run_id="summary-run",
        status=RunStatus.RUNNING,
        messages=(Message(role="user", content="continue"),),
        context_summary=ContextSummary(text="important facts", covered_messages=4),
    )

    saved = store.save(state)
    loaded = store.load("summary-run")

    assert loaded == saved
    assert loaded is not None
    assert loaded.context_summary == ContextSummary(
        text="important facts",
        covered_messages=4,
    )


def test_checkpoint_loads_legacy_state_without_context_summary() -> None:
    legacy = make_state().to_dict()
    legacy.pop("context_summary", None)

    restored = AgentRunState.from_dict(legacy)

    assert restored.context_summary is None
