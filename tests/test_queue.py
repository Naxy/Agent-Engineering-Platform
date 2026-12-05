from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_engineering.queue import (
    InMemoryRunQueue,
    InterventionConflict,
    QueueLeaseLost,
    QueueTaskStatus,
    RunQueueConflict,
    SQLiteRunQueue,
)


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_submit_is_idempotent_for_same_run_and_payload(store_kind: str, tmp_path: Any) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "queue.db")
    )
    first = queue.submit("run-1", "hello", now=100)
    second = queue.submit("run-1", "hello", now=101)

    assert first == second
    assert first.status == QueueTaskStatus.PENDING
    with pytest.raises(RunQueueConflict):
        queue.submit("run-1", "different input", now=102)


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_claim_retry_and_dead_letter_after_max_attempts(
    store_kind: str, tmp_path: Any
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "retry.db")
    )
    queue.submit("run-retry", "hello", max_attempts=2, now=10)

    first = queue.claim("worker-a", 5, now=10)
    assert first is not None and first.attempts == 1
    pending = queue.retry(first, "temporary worker conflict", 3, now=11)
    assert pending.status == QueueTaskStatus.PENDING
    assert pending.available_at == 14
    assert queue.claim("worker-b", 5, now=13) is None

    second = queue.claim("worker-b", 5, now=14)
    assert second is not None and second.attempts == 2
    dead = queue.retry(second, "retry budget exhausted", now=15)
    assert dead.status == QueueTaskStatus.DEAD
    assert queue.list_dead_letters() == [dead]


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_expired_claim_can_be_recovered_and_stale_owner_is_fenced(
    store_kind: str, tmp_path: Any
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "takeover.db")
    )
    queue.submit("run-takeover", "hello", now=20)
    old = queue.claim("worker-old", 2, now=20)
    assert old is not None

    new = queue.claim("worker-new", 2, now=23)
    assert new is not None
    assert new.lease_token == old.lease_token + 1
    with pytest.raises(QueueLeaseLost):
        queue.complete(old)
    assert queue.complete(new, now=24).status == QueueTaskStatus.COMPLETED


def test_sqlite_queue_survives_store_recreation(tmp_path: Any) -> None:
    database = tmp_path / "durable-queue.db"
    first = SQLiteRunQueue(database)
    first.submit("run-persist", "persist me", now=30)

    second = SQLiteRunQueue(database)
    task = second.load("run-persist")
    assert task is not None
    assert task.user_input == "persist me"
    assert task.status == QueueTaskStatus.PENDING


def test_sqlite_concurrent_claim_has_single_winner(tmp_path: Any) -> None:
    queue = SQLiteRunQueue(tmp_path / "claim-race.db")
    queue.submit("run-race", "one task")

    def claim(index: int):
        return queue.claim(f"worker-{index}", 30)

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(executor.map(claim, range(8)))

    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1
    assert winners[0].lease_token == 1


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_claim_heartbeat_renews_visibility_lease(
    store_kind: str, tmp_path: Any
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "renew.db")
    )
    queue.submit("run-renew", "long task", now=100)
    claim = queue.claim("worker-a", 5, now=100)
    assert claim is not None

    renewed = queue.renew(claim, 10, now=104)
    assert renewed is not None
    assert renewed.lease_expires_at == 114
    assert queue.claim("worker-b", 5, now=105) is None

    assert queue.renew(claim, 10, now=115) is None


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
@pytest.mark.parametrize("operation", ["complete", "retry", "dead_letter"])
def test_expired_claim_cannot_mutate_task_without_takeover(
    store_kind: str, operation: str, tmp_path: Any
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / f"expired-{operation}.db")
    )
    queue.submit("run-expired", "hello", now=100)
    claim = queue.claim("worker-a", 5, now=100)
    assert claim is not None

    with pytest.raises(QueueLeaseLost):
        if operation == "complete":
            queue.complete(claim, now=106)
        elif operation == "retry":
            queue.retry(claim, "stale retry", now=106)
        else:
            queue.dead_letter(claim, "stale dead letter", now=106)

    current = queue.load("run-expired")
    assert current is not None
    assert current.status == QueueTaskStatus.CLAIMED
    assert current.lease_owner == "worker-a"


@pytest.mark.parametrize("store_kind", ["memory", "sqlite"])
def test_queue_summary_reports_counts_and_oldest_task_ages(
    store_kind: str, tmp_path: Any
) -> None:
    queue = (
        InMemoryRunQueue()
        if store_kind == "memory"
        else SQLiteRunQueue(tmp_path / "summary.db")
    )
    queue.submit("old-pending", "old pending", now=10)
    queue.submit("claimed", "claimed", now=15)
    queue.submit("completed", "done", now=20)
    queue.submit("dead", "dead", now=25)

    first = queue.claim("worker-a", 30, now=30)
    assert first is not None and first.run_id == "old-pending"
    queue.complete(first, now=31)

    second = queue.claim("worker-b", 30, now=32)
    assert second is not None and second.run_id == "claimed"
    third = queue.claim("worker-c", 30, now=33)
    assert third is not None and third.run_id == "completed"
    queue.complete(third, now=34)

    fourth = queue.claim("worker-d", 30, now=35)
    assert fourth is not None and fourth.run_id == "dead"
    queue.dead_letter(fourth, "manual", now=36)
    queue.submit("still-pending", "pending", now=31)

    summary = queue.summarize(now=40)

    assert summary.pending == 1
    assert summary.claimed == 1
    assert summary.completed == 2
    assert summary.dead == 1
    assert summary.total == 5
    assert summary.oldest_pending_age_seconds == 9
    assert summary.oldest_claimed_age_seconds == 25
    assert summary.observed_at == 40


def test_empty_queue_summary_has_zero_counts_and_no_ages(tmp_path: Any) -> None:
    summary = SQLiteRunQueue(tmp_path / "empty-summary.db").summarize(now=100)
    assert summary.total == 0
    assert summary.oldest_pending_age_seconds is None
    assert summary.oldest_claimed_age_seconds is None


def test_sqlite_queue_summary_migrates_existing_queue_rows(tmp_path: Any) -> None:
    import sqlite3

    database = tmp_path / "legacy-queue.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE agent_run_queue (
                run_id TEXT PRIMARY KEY,
                user_input TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                max_attempts INTEGER NOT NULL,
                available_at REAL NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                lease_owner TEXT,
                lease_expires_at REAL,
                lease_token INTEGER NOT NULL,
                last_error TEXT
            )
            """
        )
        connection.executemany(
            """
            INSERT INTO agent_run_queue VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            [
                ("legacy-pending", "pending", "pending", 0, 3, 10, 10, 10, None, None, 0, None),
                ("legacy-done", "done", "completed", 1, 3, 10, 10, 20, None, None, 1, None),
            ],
        )

    queue = SQLiteRunQueue(database)
    initial = queue.summarize(now=30)
    assert initial.pending == 1
    assert initial.completed == 1

    claim = queue.claim("worker-migration", 10, now=30)
    assert claim is not None and claim.run_id == "legacy-pending"
    queue.complete(claim, now=31)

    migrated = queue.summarize(now=32)
    assert migrated.pending == 0
    assert migrated.claimed == 0
    assert migrated.completed == 2
    assert migrated.total == 2


def test_interventions_are_idempotent_and_audited(tmp_path):
    database = tmp_path / "interventions.db"
    queue = SQLiteRunQueue(database)
    peer = SQLiteRunQueue(database)
    queue.submit("run", "request")

    def pause(storage):
        return storage.request_pause("run", "pause", actor="operator", reason="review")

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, repeated = workers.map(pause, (queue, peer))
    assert first == repeated
    assert peer.claim("worker", 10) is None
    with pytest.raises(InterventionConflict):
        peer.request_pause("run", "different", actor="operator", reason="duplicate")
    rejected = peer.decide_intervention("run", "pause", actor="reviewer", approved=False)
    assert rejected.decided_by == "reviewer"
    assert rejected.decision == "rejected"
    assert queue.intervention_history("run") == (rejected,)
    assert queue.load("run").status == QueueTaskStatus.DEAD
    with pytest.raises(InterventionConflict):
        queue.decide_intervention("run", "pause", actor="reviewer", approved=True)


def test_pause_survives_owner_expiry_and_approval_fences_old_claim(tmp_path):
    queue = SQLiteRunQueue(tmp_path / "expired.db")
    queue.submit("run", "request", now=1, max_attempts=1)
    abandoned = queue.claim("abandoned", 1, now=1)
    queue.request_pause("run", "hold", actor="operator", reason="review")
    assert queue.claim("second", 10, now=3) is None
    queue.decide_intervention("run", "hold", actor="reviewer", approved=True)
    renewed = queue.claim("second", 10)
    assert renewed is not None and renewed.lease_token > abandoned.lease_token
    with pytest.raises(QueueLeaseLost):
        queue.complete(abandoned)
