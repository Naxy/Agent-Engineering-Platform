"""Read-only diagnostics for a single-host Coding Agent SQLite database."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from agent_engineering.durable_coding import CodingRunStatus
from agent_engineering.queue import QueueTaskStatus


@dataclass(frozen=True, slots=True)
class CodingRunInspection:
    """Operational metadata for an execution and its queue and journal."""

    run_id: str
    status: CodingRunStatus
    version: int
    queue_status: QueueTaskStatus | None
    attempts: int | None
    max_attempts: int | None
    worker_lease_active: bool
    queue_claim_expired: bool
    publication_pending: bool
    unresolved_operations: int
    final_report_committed: bool


def inspect_coding_run(database: str | Path, run_id: str) -> CodingRunInspection | None:
    """Read one consistent snapshot without initializing or changing the database."""
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be non-empty")
    uri = f"{Path(database).resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=10.0)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT r.run_id, r.version, json_extract(r.record_json, '$.status') AS run_status,
                   q.status AS queue_status, q.attempts, q.max_attempts,
                   q.lease_expires_at AS queue_expiry, w.expires_at AS worker_expiry,
                   (SELECT COUNT(*) FROM coding_operations o
                    WHERE o.run_id=r.run_id AND
                          json_extract(o.record_json, '$.status') IN
                              ('intent', 'started', 'unknown')) AS unresolved,
                   EXISTS(SELECT 1 FROM coding_operations o
                          WHERE o.run_id=r.run_id
                            AND json_extract(o.record_json, '$.kind')='final_report'
                            AND json_extract(o.record_json, '$.status')='succeeded'
                            AND json_extract(o.record_json, '$.result_json') IS NOT NULL)
                       AS report_committed
            FROM coding_runs r
            LEFT JOIN agent_run_queue q ON q.run_id=r.run_id
            LEFT JOIN worker_leases w ON w.run_id=r.run_id
            WHERE r.run_id=?
            """,
            (run_id,),
        ).fetchone()
    if row is None:
        return None
    now = time.time()
    status = CodingRunStatus(row["run_status"])
    queue = QueueTaskStatus(row["queue_status"]) if row["queue_status"] is not None else None
    return CodingRunInspection(
        run_id=row["run_id"],
        status=status,
        version=row["version"],
        queue_status=queue,
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        worker_lease_active=row["worker_expiry"] is not None and row["worker_expiry"] > now,
        queue_claim_expired=queue is QueueTaskStatus.CLAIMED
        and (row["queue_expiry"] is None or row["queue_expiry"] <= now),
        publication_pending=status is CodingRunStatus.APPROVED and queue is None,
        unresolved_operations=row["unresolved"],
        final_report_committed=bool(row["report_committed"]),
    )
