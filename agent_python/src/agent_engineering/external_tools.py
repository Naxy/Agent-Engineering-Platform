"""Opt-in capability contract and dispatch adapter for external write tools."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any

from agent_engineering.checkpoint import CheckpointLeaseRejected, SQLiteFencedCheckpointStore
from agent_engineering.execution import (
    ToolExecutionContext,
    ToolExecutionPreviouslyFailed,
    ToolOutcomeUnknown,
)
from agent_engineering.external_tool_ledger import (
    MAX_DOCUMENT_BYTES,
    ExternalOperation,
    ExternalOperationConflict,
    ExternalOutcome,
    ExternalToolScope,
    OperationIdentity,
    OperationState,
    SQLiteExternalToolLedger,
    _identifier,
    canonical_json,
)

_TARGET_IO_SLOTS = threading.BoundedSemaphore(32)


class SideEffectCapability(StrEnum):
    READ_ONLY = "read_only"
    IDEMPOTENT_WRITE = "idempotent_write"
    RECONCILABLE_WRITE = "reconcilable_write"
    MANUAL_ONLY_WRITE = "manual_only_write"


@dataclass(frozen=True, slots=True)
class ExternalInvocation:
    operation_id: str
    target_key: str | None
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class ExternalToolContract:
    version: str
    capability: SideEffectCapability
    target_scope: str
    dispatch: Callable[[ExternalInvocation, dict[str, Any]], ExternalOutcome]
    lookup: Callable[[ExternalInvocation], ExternalOutcome] | None = None
    retention_seconds: float | None = None
    timeout_seconds: float = 10.0
    request_limit: int = MAX_DOCUMENT_BYTES
    result_limit: int = MAX_DOCUMENT_BYTES

    def __post_init__(self) -> None:
        _identifier(self.version)
        _identifier(self.target_scope)
        if not isinstance(self.capability, SideEffectCapability) or (
            self.capability == SideEffectCapability.READ_ONLY
        ):
            raise ValueError("only external writes use an external tool binding")
        if not callable(self.dispatch) or (self.lookup is not None and not callable(self.lookup)):
            raise ValueError("invalid external adapter")
        if self.lookup is None and self.capability == SideEffectCapability.RECONCILABLE_WRITE:
            raise ValueError("a reconcilable write requires an authoritative lookup adapter")
        if self.capability == SideEffectCapability.IDEMPOTENT_WRITE:
            if (
                self.retention_seconds is None
                or not math.isfinite(self.retention_seconds)
                or (self.retention_seconds <= 0)
            ):
                raise ValueError("idempotent writes require an explicit target retention guarantee")
        elif self.retention_seconds is not None:
            raise ValueError("only idempotent adapters declare target key retention")
        if not math.isfinite(self.timeout_seconds) or not 0 < self.timeout_seconds <= 60:
            raise ValueError("invalid external tool timeout")
        if any(
            type(limit) is not int or not 1 <= limit <= MAX_DOCUMENT_BYTES
            for limit in (self.request_limit, self.result_limit)
        ):
            raise ValueError("invalid external tool size limit")


@dataclass(frozen=True, slots=True)
class ExternalToolBinding:
    """Provided by a trusted host; the model supplies only business arguments."""

    ledger: SQLiteExternalToolLedger
    scope_for_run: Callable[[str], ExternalToolScope]
    contract: ExternalToolContract
    approval_required: Callable[[ExternalToolScope, str], bool] | None = None
    approval_policy_version: str = "v1"

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ExternalToolContract) or not callable(self.scope_for_run):
            raise ValueError("external tool binding requires a contract and trusted scope resolver")
        if self.approval_required is not None and not callable(self.approval_required):
            raise ValueError("invalid external approval policy")
        _identifier(self.approval_policy_version)

    def require_checkpoint_store(self, store: object) -> None:
        if not isinstance(store, SQLiteFencedCheckpointStore) or (
            Path(store.database).resolve() != self.ledger.path
        ):
            raise CheckpointLeaseRejected("external tools require same-database fenced checkpoints")

    def execute(
        self,
        context: ToolExecutionContext,
        name: str,
        arguments: dict[str, Any],
        *,
        cancelled: threading.Event | None = None,
    ) -> Any:
        contract = self.contract
        scope = self.scope_for_run(context.run_id)
        if not isinstance(scope, ExternalToolScope) or scope.administer:
            raise ValueError("external dispatch requires an authorized execution scope")
        payload = canonical_json(arguments, contract.request_limit)
        identity = OperationIdentity.create(
            scope,
            context,
            name,
            contract.version,
            payload,
            contract.target_scope,
        )
        approval = contract.capability == SideEffectCapability.MANUAL_ONLY_WRITE or (
            self.approval_required is not None and self.approval_required(scope, name)
        )
        operation = self.ledger.register(
            scope,
            identity,
            approval=approval,
            approval_policy_version=self.approval_policy_version,
            retention_seconds=contract.retention_seconds,
        )
        invocation = ExternalInvocation(
            operation.operation_id,
            identity.target_key
            if contract.capability == SideEffectCapability.IDEMPOTENT_WRITE
            else None,
            contract.timeout_seconds,
        )
        if cancelled is not None and cancelled.is_set():
            raise ToolOutcomeUnknown("external tool waiting was interrupted")
        claim = self.ledger.claim(scope, operation.operation_id)
        if claim is not None:
            outcome = (
                ExternalOutcome(OperationState.OUTCOME_UNKNOWN)
                if cancelled is not None and cancelled.is_set()
                else _observe(
                    contract.timeout_seconds,
                    cancelled,
                    contract.dispatch,
                    invocation,
                    json.loads(payload),
                    not_after=claim.retention_expires_at if claim.attempt > 1 else None,
                )
            )
            try:
                operation = self.ledger.complete(scope, claim, outcome, limit=contract.result_limit)
            except (ValueError, TypeError, RecursionError):
                operation = self.ledger.complete(
                    scope,
                    claim,
                    ExternalOutcome(OperationState.OUTCOME_UNKNOWN),
                )
        else:
            operation = self.ledger.recover(scope, operation)
            if (
                operation.state
                in (
                    OperationState.OUTCOME_UNKNOWN,
                    OperationState.RECONCILIATION_REQUIRED,
                )
                and contract.capability != SideEffectCapability.MANUAL_ONLY_WRITE
            ):
                outcome = (
                    _observe(contract.timeout_seconds, cancelled, contract.lookup, invocation)
                    if contract.lookup is not None and operation.retention_active(time.time())
                    else ExternalOutcome(OperationState.OUTCOME_UNKNOWN)
                )
                try:
                    operation = self.ledger.reconcile(
                        scope,
                        operation,
                        outcome,
                        limit=contract.result_limit,
                    )
                except (ValueError, TypeError, RecursionError):
                    operation = self.ledger.reconcile(
                        scope,
                        operation,
                        ExternalOutcome(OperationState.OUTCOME_UNKNOWN),
                    )
        if operation.state == OperationState.SUCCEEDED:
            return json.loads(operation.result_content or "null")
        if operation.state in (
            OperationState.FAILED_NO_EFFECT,
            OperationState.REJECTED,
            OperationState.APPROVAL_EXPIRED,
            OperationState.CANCELLED_BEFORE_DISPATCH,
        ):
            raise ToolExecutionPreviouslyFailed(
                f"external tool operation {operation.operation_id} is {operation.state.value}"
            )
        if operation.attempt and not operation.retention_active(time.time()):
            raise ToolOutcomeUnknown(
                f"external tool operation {operation.operation_id} has expired or unverified "
                "key retention; independent target evidence is required"
            )
        raise ToolOutcomeUnknown(
            f"external tool operation {operation.operation_id} is {operation.state.value}"
        )

    def authorize_retry(
        self,
        scope: ExternalToolScope,
        operation: ExternalOperation,
        *,
        tool_name: str,
        evidence: ExternalOutcome,
    ) -> ExternalOperation:
        """Trusted host action after proving absence and that the old request is quiescent."""
        if self.contract.capability == SideEffectCapability.MANUAL_ONLY_WRITE:
            raise ExternalOperationConflict("manual-only writes cannot use the retry protocol")
        return self.ledger._authorize_retry(
            scope,
            operation,
            tool_name=tool_name,
            contract_version=self.contract.version,
            retention_seconds=self.contract.retention_seconds,
            outcome=evidence,
        )


def _observe(
    timeout: float,
    cancelled: threading.Event | None,
    adapter: Callable[..., ExternalOutcome],
    invocation: ExternalInvocation,
    *args: Any,
    not_after: float | None = None,
) -> ExternalOutcome:
    """Run only target I/O off-thread; the target cannot commit a local transition."""
    unknown = ExternalOutcome(OperationState.OUTCOME_UNKNOWN)
    if cancelled is not None and cancelled.is_set():
        return unknown
    if not _TARGET_IO_SLOTS.acquire(blocking=False):
        return unknown
    result: SimpleQueue[ExternalOutcome] = SimpleQueue()

    def call_adapter() -> None:
        try:
            evidence = (
                unknown
                if (cancelled is not None and cancelled.is_set())
                or (not_after is not None and time.time() >= not_after)
                else adapter(invocation, *args)
            )
            if isinstance(evidence, ExternalOutcome):
                result.put(evidence)
                return
        except Exception:
            pass  # Raw adapter exceptions may contain transport secrets.
        finally:
            _TARGET_IO_SLOTS.release()
        result.put(unknown)

    try:
        threading.Thread(target=call_adapter, daemon=True).start()
    except RuntimeError:
        _TARGET_IO_SLOTS.release()
        return unknown
    try:
        evidence = result.get(timeout=timeout)
    except Empty:
        return unknown
    if cancelled is not None and cancelled.is_set():
        return unknown
    return evidence
