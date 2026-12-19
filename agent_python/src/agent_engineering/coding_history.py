"""Read-only projection of durable coding records for the local console."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from agent_engineering.durable_coding import CodingOperationRecord, CodingRunRecord

_SAFE_ID = re.compile(r"[a-zA-Z0-9:_-]{1,128}")
_TERMINAL = {
    "succeeded", "failed", "rejected", "accepted", "human_rejected", "rework_requested",
}
_REPORT_STATES = {"succeeded", "failed", "accepted", "human_rejected", "rework_requested"}


def _cancellation_state(decision: str | None) -> str | None:
    if decision == "requested":
        return "cancelling"
    return "cancelled" if decision == "cancelled" else None


class CodingHistory:
    def __init__(
        self, database: str | None, repository: str | None, *, include_cancellation: bool = False,
    ):
        self.include_cancellation = include_cancellation
        self.database = Path(database).resolve() if database else None
        valid_repository = repository and re.fullmatch(
            r"[a-zA-Z0-9:_.\/-]{1,128}", repository
        )
        self.repository = repository if valid_repository else None

    def _connect(self):
        assert self.database is not None
        return sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True, timeout=2)

    def _enabled(self):
        return bool(self.database and self.repository and self.database.is_file())

    def _project(self, raw, expected_id):
        try:
            run = CodingRunRecord.from_json(raw)
            if (
                run.repository_id != self.repository or run.run_id != expected_id
                or not _SAFE_ID.fullmatch(run.run_id)
            ):
                raise ValueError
            return {
                "id": run.run_id, "name": self.repository, "type": "Coding Agent",
                "status": run.status.value, "version": run.version,
                "created_at": run.created_at.timestamp(),
                "updated_at": run.updated_at.timestamp(),
                "phase": run.phase if _SAFE_ID.fullmatch(run.phase) else "unknown",
            }
        except (ValueError, TypeError, KeyError, OverflowError):
            raise sqlite3.DatabaseError("Invalid coding record") from None

    def cancellation_state(self, run_id: str) -> str | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT COALESCE(decision, 'requested') FROM agent_run_interventions "
                "WHERE run_id = ? AND request_id = 'host-cancellation'", (run_id,),
            ).fetchone()
        return _cancellation_state(row[0]) if row else None

    def list(self):
        if not self._enabled():
            return {"enabled": False, "runs": []}
        with closing(self._connect()) as db:
            if self.include_cancellation:
                rows = db.execute(
                    "SELECT r.run_id, r.record_json, COALESCE(i.decision, "
                    "CASE WHEN i.run_id IS NOT NULL THEN 'requested' END) "
                    "FROM coding_runs r LEFT JOIN agent_run_interventions i "
                    "ON i.run_id = r.run_id AND i.request_id = 'host-cancellation' "
                    "WHERE r.repository_id = ? "
                    "ORDER BY julianday(r.created_at) DESC, r.run_id DESC LIMIT 100",
                    (self.repository,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT run_id, record_json, NULL FROM coding_runs WHERE repository_id = ? "
                    "ORDER BY julianday(created_at) DESC, run_id DESC LIMIT 100",
                    (self.repository,),
                ).fetchall()
            runs = []
            for key, raw, decision in rows:
                run = self._project(raw, key)
                cancellation = _cancellation_state(decision)
                if cancellation is not None and run["status"] not in _TERMINAL:
                    run.update(status=cancellation, phase=cancellation)
                runs.append(run)
            return {"enabled": True, "runs": runs}

    def detail(self, run_id):
        if not self._enabled() or not _SAFE_ID.fullmatch(run_id):
            raise KeyError(run_id)
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT record_json FROM coding_runs WHERE repository_id = ? AND run_id = ?",
                (self.repository, run_id),
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            result = self._project(row[0], run_id)
            result["report"] = None
            if result["status"] in _REPORT_STATES:
                rows = db.execute(
                    "SELECT record_json FROM coding_operations WHERE run_id = ? "
                    "AND json_extract(record_json, '$.kind') = 'final_report' "
                    "AND json_extract(record_json, '$.status') = 'succeeded' "
                    "ORDER BY sequence DESC LIMIT 1", (run_id,),
                ).fetchall()
                for (raw,) in rows:
                    try:
                        operation = CodingOperationRecord.from_json(raw)
                        report = json.loads(operation.result_json or "{}")
                        report_status = report.get("status")
                        if (
                            operation.run_id != run_id
                            or report_status not in {"succeeded", "failed"}
                            or not (
                                report_status == result["status"]
                                or result["status"] in {
                                    "accepted", "human_rejected", "rework_requested",
                                }
                            )
                            or any(not isinstance(report.get(key), list) for key in (
                                "task_outcomes", "changed_paths", "validation_results",
                            ))
                        ):
                            raise ValueError
                        review = report.get("review") or {}
                        if not isinstance(review, dict):
                            raise ValueError
                        findings = review.get("findings") or []
                        validations = report.get("validation_results") or []
                        repairs = report.get("repair_attempts") or []
                        paths = report.get("changed_paths") or []
                        if not all(isinstance(item, str) and len(item) <= 1024 for item in paths):
                            raise ValueError
                        if not all(
                            isinstance(item, dict)
                            for item in findings + validations + repairs
                        ):
                            raise ValueError
                        human_rows = db.execute(
                            "SELECT record_json FROM coding_operations WHERE run_id = ? "
                            "AND json_extract(record_json, '$.kind') = 'human_review' "
                            "AND json_extract(record_json, '$.status') = 'succeeded' "
                            "ORDER BY sequence DESC LIMIT 1", (run_id,),
                        ).fetchall()
                        human_review = None
                        if human_rows:
                            human_operation = CodingOperationRecord.from_json(human_rows[0][0])
                            if human_operation.run_id != run_id:
                                raise ValueError
                            human_review = json.loads(human_operation.result_json or "{}")
                            if human_review.get("decision") not in {
                                "accepted", "rejected", "rework_requested",
                            }:
                                raise ValueError
                            human_review = {
                                key: human_review.get(key) for key in (
                                    "run_id", "decision", "actor", "comment",
                                    "decided_at", "evidence_verdict",
                                )
                            }
                        result["report"] = {
                            "status": report_status,
                            "plan_fingerprint": report.get("plan_fingerprint"),
                            "tasks": len(report.get("task_outcomes", [])),
                            "changed_files": len(paths),
                            "changed_paths": paths,
                            "validations": len(validations),
                            "validation_results": [{
                                key: item.get(key) for key in (
                                    "profile_name", "status", "exit_code", "duration_ms",
                                    "timed_out", "operation_id",
                                )
                            } for item in validations],
                            "repair_attempts": [{
                                key: item.get(key) for key in (
                                    "attempt", "status", "patches_applied",
                                )
                            } for item in repairs],
                            "review": {
                                "verdict": review.get("verdict"),
                                "findings": [{
                                    key: item.get(key) for key in ("severity", "code", "summary")
                                } for item in findings],
                                "evidence_summary": review.get("evidence_summary", {}),
                            },
                            "human_review": human_review,
                        }
                    except (ValueError, TypeError, KeyError):
                        raise sqlite3.DatabaseError("Invalid coding report") from None
            return result
