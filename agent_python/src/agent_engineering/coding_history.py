"""Read-only projection of durable coding records for the local console."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from agent_engineering.durable_coding import CodingOperationRecord, CodingRunRecord

_SAFE_ID = re.compile(r"[a-zA-Z0-9:_-]{1,128}")
_TERMINAL = {"succeeded", "failed", "rejected"}


class CodingHistory:
    def __init__(self, database: str | None, repository: str | None):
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

    def list(self):
        if not self._enabled():
            return {"enabled": False, "runs": []}
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT run_id, record_json FROM coding_runs WHERE repository_id = ? "
                "ORDER BY julianday(created_at) DESC, run_id DESC LIMIT 100", (self.repository,),
            ).fetchall()
            return {"enabled": True, "runs": [self._project(raw, key) for key, raw in rows]}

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
            if result["status"] in _TERMINAL:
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
                        if (
                            operation.run_id != run_id
                            or report.get("status") != result["status"]
                            or any(not isinstance(report.get(key), list) for key in (
                                "task_outcomes", "changed_paths", "validation_results",
                            ))
                        ):
                            raise ValueError
                        result["report"] = {
                            "status": result["status"],
                            "tasks": len(report.get("task_outcomes", [])),
                            "changed_files": len(report.get("changed_paths", [])),
                            "validations": len(report.get("validation_results", [])),
                        }
                    except (ValueError, TypeError, KeyError):
                        raise sqlite3.DatabaseError("Invalid coding report") from None
            return result
