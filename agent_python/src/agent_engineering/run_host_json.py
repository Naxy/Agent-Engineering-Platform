"""Local JSON Lines host for asynchronous durable Agent runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

from agent_engineering.authorization import SQLiteAuthorizationStore
from agent_engineering.budget_host import budget_scope_for_tenant
from agent_engineering.budget_operations import BudgetOperations
from agent_engineering.budget_store import BudgetSchemaError
from agent_engineering.checkpoint import AgentRunState, RunStatus, SQLiteFencedCheckpointStore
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
from agent_engineering.trusted_run_channel import (
    ACTIONS,
    IDENTIFIER,
    KEY_ENV,
    PAYLOAD_LIMIT,
    WIRE_LIMIT,
    decode_frame,
    decode_key,
)

# This internal account-scoped tenant cannot be selected by a trusted tenant frame.
_LOCAL_OWNER_TENANT = "local:"


class RunHostJsonAdapter:
    """Handle a trusted host frame containing an authenticated principal and request."""

    def __init__(self, database: Path) -> None:
        self.database = database
        self.queue = SQLiteRunQueue(database)
        self.checkpoints = SQLiteFencedCheckpointStore(database)

    def handle(self, frame: bytes) -> bytes:
        if len(frame) > PAYLOAD_LIMIT:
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
                if IDENTIFIER.fullmatch(tenant_id) is None or (
                    type(max_outstanding) is not int or not 1 <= max_outstanding <= 100_000
                ):
                    return _response(request_id, error="invalid_request")
            permissions = principal["permissions"]
            if (
                not isinstance(permissions, list)
                or any(not isinstance(item, str) or item not in ACTIONS for item in permissions)
            ):
                return _response(request_id, error="invalid_request")
        except (ValueError, RecursionError):
            return _response(request_id, error="invalid_request")
        if method not in ACTIONS:
            return _response(request_id, error="unknown_method")
        if method not in permissions:
            return _response(request_id, error="forbidden")
        return self.dispatch(
            request_id, method, request["params"], actor, tenant_id, max_outstanding,
        )

    def dispatch(
        self, request_id: str, method: str, params: object, actor: str,
        tenant_id: str | None, max_outstanding: int | None, *, trusted: bool = False,
        principal_kind: str = "human",
    ) -> bytes:
        try:
            return _response(
                request_id,
                result=self._dispatch(
                    method, params, actor, tenant_id, max_outstanding, trusted=trusted,
                    principal_kind=principal_kind,
                ),
            )
        except KeyError:
            return _response(request_id, error="not_found")
        except PermissionError:
            return _response(request_id, error="forbidden")
        except BudgetSchemaError:
            return _response(request_id, error="budget_unavailable")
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
        tenant_id: str | None, max_outstanding: int | None, *, trusted: bool, principal_kind: str,
    ) -> dict[str, Any] | None:
        if method in {"budget-summary", "budget-reservation"}:
            return self._dispatch_budget(
                method, raw_params, actor, tenant_id, principal_kind, trusted=trusted,
            )
        fields = {"run_id", "input"} if method == "submit" else {"run_id"}
        params = _object(raw_params, fields)
        identifier = _string(params["run_id"], limit=128)
        if IDENTIFIER.fullmatch(identifier) is None:
            raise ValueError("run ID must be a URL-safe identifier")
        scope = actor if tenant_id is None else tenant_id
        prefix = "spring-" if tenant_id is None else "spring-tenant-"
        digest = hashlib.sha256(f"{scope}\0{identifier}".encode()).hexdigest()
        legacy_key, owned_key = prefix + digest, prefix + "owned-" + digest
        key = owned_key if trusted else legacy_key
        owner_tenant = (tenant_id or _LOCAL_OWNER_TENANT) if trusted else tenant_id
        if trusted and tenant_id is not None:
            return self._dispatch_tenant(
                method, identifier, key, legacy_key, params, tenant_id, actor,
                principal_kind, max_outstanding,
            )
        if method == "submit":
            task = self.queue.submit(
                key, _string(params["input"], limit=24 * 1024),
                tenant_id=owner_tenant, submitted_by=actor if owner_tenant is not None else None,
                max_outstanding=max_outstanding, require_owner=trusted,
                reserved_run_id=legacy_key if trusted else owned_key,
            )
            return self._status(identifier, task)
        if trusted:
            assert owner_tenant is not None
            return self._dispatch_owned(method, identifier, key, owner_tenant, actor)
        task = self.queue.load(key)
        if task is None:
            raise KeyError(identifier)
        state = self.checkpoints.load(key)
        if method == "result":
            return self._result(identifier, task, state)
        if method == "cancel":
            if state is not None and state.status == RunStatus.COMPLETED:
                raise InterventionConflict("run already completed")
            self.queue.request_cancellation(key, actor=actor)
            task = self.queue.load(key)
            assert task is not None
        return self._status(identifier, task)

    def _dispatch_tenant(
        self, method: str, identifier: str, key: str, legacy_key: str, params: dict[str, Any],
        tenant: str, actor: str, kind: str, max_outstanding: int | None,
    ) -> dict[str, Any] | None:
        store = SQLiteAuthorizationStore(self.database)
        with store.transaction(write=method in {"submit", "cancel"}) as connection:
            connection.row_factory = sqlite3.Row
            if not store.active_member(connection, tenant, actor, kind=kind):
                raise KeyError(identifier)
            human = kind == "human"
            if method == "submit":
                if not human:
                    if not store.has_grant(connection, tenant, actor, method, run_id=None):
                        raise KeyError(identifier)
                    if self.queue.load(key, connection=connection) is not None and (
                        not store.has_grant(connection, tenant, actor, "status", run_id=key)
                    ):
                        raise KeyError(identifier)
                task = self.queue.submit(
                    key, _string(params["input"], limit=24 * 1024), tenant_id=tenant,
                    submitted_by=actor, max_outstanding=max_outstanding, require_owner=True,
                    reserved_run_id=legacy_key, connection=connection,
                )
                return self._status(identifier, task, connection=connection)
            owner = connection.execute(
                "SELECT submitted_by FROM agent_run_queue_tenants "
                "WHERE run_id = ? AND tenant_id = ?",
                (key, tenant),
            ).fetchone()
            if owner is None or (
                not (human and owner[0] == actor)
                and not store.has_grant(connection, tenant, actor, method, run_id=key)
            ):
                raise KeyError(identifier)
            task = self.queue.load(key, connection=connection)
            if task is None:
                raise KeyError(identifier)
            return self._dispatch_run(connection, method, identifier, key, actor, task)

    def _dispatch_owned(
        self, method: str, identifier: str, key: str, tenant: str, actor: str,
    ) -> dict[str, Any] | None:
        with self.queue.owned_host_run(key, tenant, actor, write=method == "cancel") as (
            connection, task,
        ):
            return self._dispatch_run(connection, method, identifier, key, actor, task)

    def _dispatch_run(
        self, connection: sqlite3.Connection, method: str, identifier: str, key: str,
        actor: str, task: QueueTask,
    ) -> dict[str, Any] | None:
        if method == "result":
            state = self.checkpoints.load(key, connection=connection)
            return self._result(identifier, task, state)
        if method == "cancel":
            state = self.checkpoints.load(key, connection=connection)
            if state is not None and state.status == RunStatus.COMPLETED:
                raise InterventionConflict("run already completed")
            self.queue.cancel_owned_host_run(connection, key, actor)
            updated = self.queue.load(key, connection=connection)
            assert updated is not None
            task = updated
        return self._status(identifier, task, connection=connection)


    def _dispatch_budget(
        self, method: str, raw_params: object, actor: str, tenant_id: str | None,
        principal_kind: str, *, trusted: bool,
    ) -> dict[str, Any]:
        if not trusted:
            raise PermissionError("budget inspection requires an authenticated host")
        if tenant_id is not None:
            uri = self.database.resolve().as_uri() + "?mode=ro"
            try:
                with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
                    member = connection.execute(
                        """SELECT 1 FROM authorization_memberships m
                           JOIN authorization_principals p USING (principal_id)
                           WHERE m.tenant_id = ? AND m.principal_id = ?
                             AND m.state = 'active' AND p.state = 'active' AND p.kind = ?""",
                        (tenant_id, actor, principal_kind),
                    ).fetchone()
            except sqlite3.Error:
                raise PermissionError("tenant authorization unavailable") from None
            if member is None:
                raise KeyError(tenant_id)
        allowed = (
            {"limit"} if method == "budget-summary"
            else {"reservation_id", "limit"}
        )
        params = _object(raw_params, set(), frozenset(allowed))
        limit = params.get("limit", 50)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("budget page limit must be between 1 and 100")
        tenant = tenant_id or _LOCAL_OWNER_TENANT
        scope = budget_scope_for_tenant(tenant)
        operations = self._budget_operations(scope)
        if operations is None:
            return {"configured": False}
        if method == "budget-summary":
            accounts = operations.account(scope.tenant_account_id)
            if accounts is None:
                return {"configured": False}
            return {
                "configured": True,
                "tenant_account_id": scope.tenant_account_id,
                "accounts": accounts,
                "pending": operations.pending(limit=limit),
                "events": operations.events(limit=limit),
                "account_verification": operations.verify(subject="account", limit=limit),
                "reservation_verification": operations.verify(
                    subject="reservation", limit=limit,
                ),
            }
        reservation_id = _string(params.get("reservation_id"), limit=128)
        reservation = operations.reservation(reservation_id)
        if reservation is None:
            raise KeyError(reservation_id)
        return {
            "configured": True,
            "reservation": reservation,
            "settlements": operations.settlements(reservation_id, limit=limit),
        }

    def _budget_operations(self, scope) -> BudgetOperations | None:
        uri = self.database.resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=2)) as connection:
                tables = {
                    row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_schema "
                        "WHERE type = 'table' AND name LIKE 'budget_%'"
                    )
                }
        except sqlite3.Error:
            raise BudgetSchemaError("budget inspection unavailable") from None
        if not tables:
            return None
        if "budget_schema" not in tables:
            raise BudgetSchemaError("budget ledger schema is missing")
        return BudgetOperations(self.database, scope)

    @staticmethod
    def _result(
        identifier: str, task: QueueTask, state: AgentRunState | None,
    ) -> dict[str, Any] | None:
        if state is None or state.status != RunStatus.COMPLETED:
            if task.status == QueueTaskStatus.DEAD:
                raise InterventionConflict("run has no result")
            return None
        return {"run_id": identifier, "output": state.output or ""}

    def _status(
        self, identifier: str, task: QueueTask, *, connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        active = self.queue.active_intervention(task.run_id, connection=connection)
        status = task.status.value
        if task.status == QueueTaskStatus.DEAD and task.last_error == "RunCancelledError":
            status = "cancelled"
        elif active is not None:
            status = "cancelling" if active.kind == "cancel" else "paused"
        return {"run_id": identifier, "status": status, "attempts": task.attempts}


def main() -> None:
    encoded_key = os.environ.pop(KEY_ENV, None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--mode", choices=("trusted-v2", "legacy-local"), required=True)
    args = parser.parse_args()
    source, destination = sys.stdin.buffer, sys.stdout.buffer
    if args.mode == "legacy-local" and encoded_key is not None:
        parser.error("legacy-local cannot use trusted channel configuration")
    if args.mode == "trusted-v2":
        try:
            key = decode_key(encoded_key or "")
            del encoded_key
            line = source.readline(WIRE_LIMIT + 2)
            if not line.endswith(b"\n") or len(line) > WIRE_LIMIT + 1 or source.read(1):
                raise ValueError("invalid frame boundary")
            request = decode_frame(line[:-1], key)
            del key, line
        except (ValueError, RecursionError):
            destination.write(_response(None, error="invalid_request") + b"\n")
            destination.flush()
            return
        args.db.parent.mkdir(parents=True, exist_ok=True)
        adapter = RunHostJsonAdapter(args.db)
        response = adapter.dispatch(
            request.id, request.action, request.params, request.actor,
            request.tenant, request.max_outstanding, trusted=True, principal_kind=request.kind,
        )
    else:
        args.db.parent.mkdir(parents=True, exist_ok=True)
        adapter = RunHostJsonAdapter(args.db)
        line = source.readline(PAYLOAD_LIMIT + 2).removesuffix(b"\n")
        response = adapter.handle(line)
    destination.write(response + b"\n")
    destination.flush()


if __name__ == "__main__":
    main()
