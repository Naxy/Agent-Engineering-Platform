"""Local JSON Lines host for asynchronous durable Agent runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from agent_engineering.checkpoint import RunStatus, SQLiteFencedCheckpointStore
from agent_engineering.coding_host_json import (
    _invalid_constant,
    _object,
    _response,
    _string,
    _unique_fields,
)
from agent_engineering.queue import (
    InterventionConflict,
    QueueTask,
    QueueTaskStatus,
    RunQueueConflict,
    SQLiteRunQueue,
    TenantQuotaExceeded,
)

_METHODS = frozenset({"submit", "status", "result", "cancel"})
_MAX_FRAME = 64 * 1024
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class RunHostJsonAdapter:
    """Handle a trusted host frame containing an authenticated principal and request."""

    def __init__(self, database: Path) -> None:
        self.queue = SQLiteRunQueue(database)
        self.checkpoints = SQLiteFencedCheckpointStore(database)

    def handle(self, frame: bytes) -> bytes:
        if len(frame) > _MAX_FRAME:
            return _response(None, error="request_too_large")
        request_id = None
        try:
            envelope = _object(
                json.loads(
                    frame.decode("utf-8"), object_pairs_hook=_unique_fields,
                    parse_constant=_invalid_constant,
                ),
                {"principal", "request"},
            )
            request = _object(envelope["request"], {"version", "id", "method", "params"})
            request_id = _string(request["id"], limit=128)
            if type(request["version"]) is not int or request["version"] != 1:
                return _response(request_id, error="unsupported_version")
            method = _string(request["method"], limit=32)
            principal = _object(
                envelope["principal"], {"actor", "permissions"}, frozenset({"tenant"})
            )
            actor = _string(principal["actor"], limit=128)
            tenant_id = None
            max_outstanding = None
            if "tenant" in principal:
                tenant = _object(principal["tenant"], {"id", "max_outstanding"})
                tenant_id = _string(tenant["id"], limit=128)
                max_outstanding = tenant["max_outstanding"]
                if _RUN_ID.fullmatch(tenant_id) is None or (
                    type(max_outstanding) is not int or not 1 <= max_outstanding <= 100_000
                ):
                    return _response(request_id, error="invalid_request")
            permissions = principal["permissions"]
            if (
                not isinstance(permissions, list)
                or any(not isinstance(item, str) or item not in _METHODS for item in permissions)
            ):
                return _response(request_id, error="invalid_request")
        except (ValueError, RecursionError):
            return _response(request_id, error="invalid_request")
        if method not in _METHODS:
            return _response(request_id, error="unknown_method")
        if method not in permissions:
            return _response(request_id, error="forbidden")
        try:
            return _response(
                request_id,
                result=self._dispatch(method, request["params"], actor, tenant_id, max_outstanding),
            )
        except KeyError:
            return _response(request_id, error="not_found")
        except (InterventionConflict, RunQueueConflict):
            return _response(request_id, error="conflict")
        except TenantQuotaExceeded:
            return _response(request_id, error="tenant_quota_exceeded")
        except ValueError:
            return _response(request_id, error="invalid_params")
        except Exception:
            return _response(request_id, error="internal_error")

    def _dispatch(
        self, method: str, raw_params: object, actor: str,
        tenant_id: str | None, max_outstanding: int | None,
    ) -> dict[str, Any] | None:
        fields = {"run_id", "input"} if method == "submit" else {"run_id"}
        params = _object(raw_params, fields)
        identifier = _string(params["run_id"], limit=128)
        if _RUN_ID.fullmatch(identifier) is None:
            raise ValueError("run ID must be a URL-safe identifier")
        scope = actor if tenant_id is None else tenant_id
        prefix = "spring-" if tenant_id is None else "spring-tenant-"
        key = prefix + hashlib.sha256(f"{scope}\0{identifier}".encode()).hexdigest()
        if method == "submit":
            task = self.queue.submit(
                key, _string(params["input"], limit=24 * 1024),
                tenant_id=tenant_id, submitted_by=actor if tenant_id is not None else None,
                max_outstanding=max_outstanding,
            )
            return self._status(identifier, task)
        task = self.queue.load(key)
        if task is None:
            raise KeyError(identifier)
        state = self.checkpoints.load(key)
        if method == "result":
            if state is None or state.status != RunStatus.COMPLETED:
                if task.status == QueueTaskStatus.DEAD:
                    raise InterventionConflict("run has no result")
                return None
            return {"run_id": identifier, "output": state.output or ""}
        if method == "cancel":
            if state is not None and state.status == RunStatus.COMPLETED:
                raise InterventionConflict("run already completed")
            self.queue.request_cancellation(key, actor=actor)
            task = self.queue.load(key)
            assert task is not None
        return self._status(identifier, task)

    def _status(self, identifier: str, task: QueueTask) -> dict[str, Any]:
        active = self.queue.active_intervention(task.run_id)
        status = task.status.value
        if task.status == QueueTaskStatus.DEAD and task.last_error == "RunCancelledError":
            status = "cancelled"
        elif active is not None:
            status = "cancelling" if active.kind == "cancel" else "paused"
        return {"run_id": identifier, "status": status, "attempts": task.attempts}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    adapter = RunHostJsonAdapter(args.db)
    source, destination = sys.stdin.buffer, sys.stdout.buffer
    # The Java host starts one local process per exchange.
    line = source.readline(_MAX_FRAME + 2).removesuffix(b"\n")
    destination.write(adapter.handle(line) + b"\n")
    destination.flush()


if __name__ == "__main__":
    main()
