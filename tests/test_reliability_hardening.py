from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from agent_engineering.checkpoint import (
    AgentRunState,
    CheckpointConflict,
    InMemoryCheckpointStore,
    RunStatus,
    SQLiteCheckpointStore,
)
from agent_engineering.execution import (
    SQLiteExecutionLedger,
    ToolExecutionContext,
    ToolExecutionRecord,
    ToolExecutionStatus,
)
from agent_engineering.models import Message, ToolCall
from agent_engineering.queue import InMemoryRunQueue, SQLiteRunQueue
from agent_engineering.worker import (
    AgentWorker,
    InMemoryWorkerLeaseStore,
    SQLiteWorkerLeaseStore,
)


def _state() -> AgentRunState:
    return AgentRunState(
        run_id="snapshot-run",
        status=RunStatus.RUNNING,
        messages=(
            Message(
                role="assistant",
                tool_calls=(
                    ToolCall(
                        id="call-1",
                        name="lookup",
                        arguments={"nested": {"value": "original"}},
                    ),
                ),
            ),
        ),
        provider_state={"nested": {"token": "original"}},
    )


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_checkpoint_store_isolates_mutable_input_and_loaded_snapshots(
    store_kind: str, tmp_path: Path
) -> None:
    store = (
        InMemoryCheckpointStore()
        if store_kind == "memory"
        else SQLiteCheckpointStore(tmp_path / "snapshot.db")
    )
    source = _state()
    saved = store.save(source)

    source.provider_state["nested"]["token"] = "mutated-source"
    source.messages[0].tool_calls[0].arguments["nested"]["value"] = "mutated-source"

    assert saved.provider_state["nested"]["token"] == "original"
    assert saved.messages[0].tool_calls[0].arguments["nested"]["value"] == "original"

    loaded = store.load("snapshot-run")
    assert loaded is not None
    loaded.provider_state["nested"]["token"] = "mutated-loaded"
    loaded.messages[0].tool_calls[0].arguments["nested"]["value"] = "mutated-loaded"

    reloaded = store.load("snapshot-run")
    assert reloaded is not None
    assert reloaded.provider_state["nested"]["token"] == "original"
    assert reloaded.messages[0].tool_calls[0].arguments["nested"]["value"] == "original"


def test_sqlite_checkpoint_compare_and_swap_allows_only_one_concurrent_writer(
    tmp_path: Path,
) -> None:
    database = tmp_path / "checkpoint-race.db"
    initial_store = SQLiteCheckpointStore(database)
    initial = initial_store.save(_state())
    barrier = Barrier(2)

    def write(value: str) -> str:
        store = SQLiteCheckpointStore(database)
        barrier.wait()
        candidate = AgentRunState(
            run_id=initial.run_id,
            status=RunStatus.RUNNING,
            messages=(Message(role="assistant", content=value),),
            version=initial.version,
        )
        try:
            store.save(candidate, expected_version=initial.version)
            return "saved"
        except CheckpointConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(write, ["writer-a", "writer-b"]))

    assert sorted(outcomes) == ["conflict", "saved"]
    final = SQLiteCheckpointStore(database).load(initial.run_id)
    assert final is not None
    assert final.version == initial.version + 1
    assert final.messages[0].content in {"writer-a", "writer-b"}


def test_sqlite_execution_ledger_serializes_concurrent_start_calls(tmp_path: Path) -> None:
    database = tmp_path / "ledger-race.db"
    context = ToolExecutionContext.create("ledger-run", "call-1")
    record = ToolExecutionRecord(
        run_id=context.run_id,
        tool_call_id=context.tool_call_id,
        idempotency_key=context.idempotency_key,
        tool_name="side_effect",
        status=ToolExecutionStatus.RUNNING,
    )
    barrier = Barrier(2)

    def start() -> tuple[ToolExecutionRecord, bool]:
        ledger = SQLiteExecutionLedger(database)
        barrier.wait()
        return ledger.start(record)

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(lambda _: start(), range(2)))

    assert sum(created for _, created in outcomes) == 1
    assert all(item.status == ToolExecutionStatus.RUNNING for item, _ in outcomes)
    assert SQLiteExecutionLedger(database).load(context.idempotency_key) == outcomes[0][0]


def test_execution_ledger_rejects_conflicting_terminal_transition(tmp_path: Path) -> None:
    context = ToolExecutionContext.create("terminal-run", "call-1")
    ledger = SQLiteExecutionLedger(tmp_path / "terminal.db")
    record = ToolExecutionRecord(
        run_id=context.run_id,
        tool_call_id=context.tool_call_id,
        idempotency_key=context.idempotency_key,
        tool_name="side_effect",
        status=ToolExecutionStatus.RUNNING,
    )
    ledger.start(record)
    succeeded = ledger.succeed(context.idempotency_key, '"done"')

    with pytest.raises(RuntimeError, match="cannot transition"):
        ledger.fail(context.idempotency_key, "late conflicting failure")

    assert ledger.load(context.idempotency_key) == succeeded


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_expired_worker_owner_cannot_release_successor_lease(
    store_kind: str, tmp_path: Path
) -> None:
    store = (
        InMemoryWorkerLeaseStore()
        if store_kind == "memory"
        else SQLiteWorkerLeaseStore(tmp_path / "worker-lease.db")
    )
    old = store.acquire("lease-run", "worker-old", 5, now=10)
    assert old is not None
    new = store.acquire("lease-run", "worker-new", 5, now=16)
    assert new is not None
    assert new.fencing_token == old.fencing_token + 1

    assert store.release(old) is False
    assert store.load("lease-run") == new
    assert store.renew(old, 5, now=16) is None


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_queue_rejects_non_finite_claim_lease(
    invalid: float, store_kind: str, tmp_path: Path
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "invalid-queue.db")
    )
    with pytest.raises(ValueError, match="finite positive"):
        queue.claim("worker", invalid)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_worker_lease_store_rejects_non_finite_lease(
    invalid: float, store_kind: str, tmp_path: Path
) -> None:
    store = (
        InMemoryWorkerLeaseStore()
        if store_kind == "memory"
        else SQLiteWorkerLeaseStore(tmp_path / "invalid-worker.db")
    )
    with pytest.raises(ValueError, match="finite and positive"):
        store.acquire("invalid-run", "worker", invalid)


def test_agent_worker_rejects_zero_heartbeat_interval() -> None:
    with pytest.raises(ValueError, match="heartbeat_interval"):
        AgentWorker(
            object(),
            InMemoryWorkerLeaseStore(),
            lease_seconds=9,
            heartbeat_interval=0,
        )


def test_queue_retry_rejects_non_finite_delay(tmp_path: Path) -> None:
    queue = SQLiteRunQueue(tmp_path / "retry-delay.db")
    queue.submit("retry-run", "hello", now=1)
    claim = queue.claim("worker", 10, now=1)
    assert claim is not None

    with pytest.raises(ValueError, match="finite"):
        queue.retry(claim, "invalid delay", float("nan"), now=2)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf")])
@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_queue_rejects_non_finite_renewal_lease(
    invalid: float, store_kind: str, tmp_path: Path
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "invalid-renew.db")
    )
    queue.submit("renew-run", "hello", now=1)
    claim = queue.claim("worker", 10, now=1)
    assert claim is not None

    with pytest.raises(ValueError, match="finite"):
        queue.renew(claim, invalid, now=2)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_queue_rejects_non_finite_timestamps_before_mutation(
    invalid: float, store_kind: str, tmp_path: Path
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "invalid-now-queue.db")
    )
    with pytest.raises(ValueError, match="now must be finite"):
        queue.submit("invalid-now", "hello", now=invalid)

    queue.submit("invalid-now", "hello", now=1)
    with pytest.raises(ValueError, match="now must be finite"):
        queue.claim("worker", 5, now=invalid)
    claim = queue.claim("worker", 5, now=1)
    assert claim is not None

    with pytest.raises(ValueError, match="now must be finite"):
        queue.renew(claim, 5, now=invalid)
    with pytest.raises(ValueError, match="now must be finite"):
        queue.complete(claim, now=invalid)
    with pytest.raises(ValueError, match="now must be finite"):
        queue.retry(claim, "invalid clock", now=invalid)
    with pytest.raises(ValueError, match="now must be finite"):
        queue.dead_letter(claim, "invalid clock", now=invalid)

    current = queue.load("invalid-now")
    assert current is not None
    assert current.status.value == "claimed"
    assert current.lease_token == claim.lease_token


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_worker_lease_store_rejects_non_finite_timestamps(
    invalid: float, store_kind: str, tmp_path: Path
) -> None:
    store = (
        InMemoryWorkerLeaseStore()
        if store_kind == "memory"
        else SQLiteWorkerLeaseStore(tmp_path / "invalid-now-worker.db")
    )
    with pytest.raises(ValueError, match="now must be finite"):
        store.acquire("invalid-now", "worker", 5, now=invalid)

    lease = store.acquire("invalid-now", "worker", 5, now=1)
    assert lease is not None
    with pytest.raises(ValueError, match="now must be finite"):
        store.renew(lease, 5, now=invalid)
    assert store.load("invalid-now") == lease
