"""Versioned durable contracts for repository-scoped Coding Agent runs.

This module defines persistence-neutral records only. It performs no I/O and
does not acquire leases, approve plans, apply patches, or launch processes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    PlanApproval,
    TaskWriteScope,
)
from agent_engineering.task_planning import Task, TaskPlan, TaskStatus

SCHEMA_VERSION = 1
MAX_RECORD_JSON_BYTES = 4 * 1024 * 1024


class DurableCodingError(ValueError):
    """Raised when a durable coding record is invalid or unsupported."""


class CodingRunStatus(StrEnum):
    QUEUED = "queued"
    PREPARING = "preparing"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    EXECUTING = "executing"
    VALIDATING = "validating"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    NEEDS_REVIEW = "needs_review"
    ACCEPTED = "accepted"
    HUMAN_REJECTED = "human_rejected"
    REWORK_REQUESTED = "rework_requested"


class CodingOperationKind(StrEnum):
    PLAN_GENERATION = "plan_generation"
    APPROVAL = "approval"
    PATCH_GENERATION = "patch_generation"
    PATCH_APPLICATION = "patch_application"
    VALIDATION = "validation"
    FINAL_REPORT = "final_report"
    HUMAN_REVIEW = "human_review"


class CodingOperationStatus(StrEnum):
    INTENT = "intent"
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN = "unknown"


_RUN_TRANSITIONS = {
    CodingRunStatus.QUEUED: {
        CodingRunStatus.PREPARING, CodingRunStatus.FAILED, CodingRunStatus.INTERRUPTED,
    },
    CodingRunStatus.PREPARING: {
        CodingRunStatus.AWAITING_APPROVAL, CodingRunStatus.FAILED,
        CodingRunStatus.INTERRUPTED,
    },
    CodingRunStatus.AWAITING_APPROVAL: {
        CodingRunStatus.APPROVED, CodingRunStatus.REJECTED,
        CodingRunStatus.FAILED, CodingRunStatus.INTERRUPTED,
    },
    CodingRunStatus.APPROVED: {
        CodingRunStatus.EXECUTING, CodingRunStatus.FAILED,
        CodingRunStatus.INTERRUPTED,
    },
    CodingRunStatus.EXECUTING: {
        CodingRunStatus.VALIDATING, CodingRunStatus.SUCCEEDED,
        CodingRunStatus.FAILED, CodingRunStatus.INTERRUPTED,
        CodingRunStatus.NEEDS_REVIEW,
    },
    CodingRunStatus.VALIDATING: {
        CodingRunStatus.EXECUTING, CodingRunStatus.SUCCEEDED, CodingRunStatus.FAILED,
        CodingRunStatus.INTERRUPTED, CodingRunStatus.NEEDS_REVIEW,
    },
    CodingRunStatus.INTERRUPTED: {
        CodingRunStatus.PREPARING, CodingRunStatus.APPROVED,
        CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING,
        CodingRunStatus.FAILED, CodingRunStatus.NEEDS_REVIEW,
    },
    CodingRunStatus.NEEDS_REVIEW: {
        CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING,
        CodingRunStatus.FAILED,
    },
    CodingRunStatus.SUCCEEDED: {
        CodingRunStatus.ACCEPTED, CodingRunStatus.HUMAN_REJECTED,
        CodingRunStatus.REWORK_REQUESTED,
    },
    CodingRunStatus.REJECTED: set(),
    CodingRunStatus.FAILED: {
        CodingRunStatus.ACCEPTED, CodingRunStatus.HUMAN_REJECTED,
        CodingRunStatus.REWORK_REQUESTED,
    },
    CodingRunStatus.ACCEPTED: set(),
    CodingRunStatus.HUMAN_REJECTED: set(),
    CodingRunStatus.REWORK_REQUESTED: set(),
}


_OPERATION_TRANSITIONS = {
    CodingOperationStatus.INTENT: {
        CodingOperationStatus.STARTED, CodingOperationStatus.FAILED,
        CodingOperationStatus.UNKNOWN,
    },
    CodingOperationStatus.STARTED: {
        CodingOperationStatus.SUCCEEDED, CodingOperationStatus.FAILED,
        CodingOperationStatus.UNKNOWN,
    },
    CodingOperationStatus.UNKNOWN: {
        CodingOperationStatus.SUCCEEDED, CodingOperationStatus.FAILED,
    },
    CodingOperationStatus.SUCCEEDED: set(),
    CodingOperationStatus.FAILED: set(),
}


@dataclass(frozen=True, slots=True)
class CodingRunRecord:
    """Versioned durable envelope for one repository-scoped coding run."""

    run_id: str
    repository_id: str
    request: CodingTaskRequest
    proposal: CodingPlanProposal | None
    approval: PlanApproval | None
    status: CodingRunStatus
    phase: str
    version: int
    created_at: datetime
    updated_at: datetime
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise DurableCodingError("run_id must be a non-empty string")
        if not isinstance(self.repository_id, str) or not self.repository_id.strip():
            raise DurableCodingError("repository_id must be a non-empty string")
        if not isinstance(self.request, CodingTaskRequest):
            raise DurableCodingError("request must be a CodingTaskRequest")
        if self.request.repository_id != self.repository_id:
            raise DurableCodingError("request repository_id does not match run repository_id")
        if self.proposal is not None:
            if not isinstance(self.proposal, CodingPlanProposal):
                raise DurableCodingError("proposal must be a CodingPlanProposal or None")
            if self.proposal.request != self.request:
                raise DurableCodingError("proposal request does not match run request")
        if self.approval is not None:
            if self.proposal is None:
                raise DurableCodingError("approval cannot exist without a proposal")
            _validate_approval_binding(self.proposal, self.approval)
        if not isinstance(self.status, CodingRunStatus):
            raise DurableCodingError("status must be a CodingRunStatus")
        if not isinstance(self.phase, str) or not self.phase.strip():
            raise DurableCodingError("phase must be a non-empty string")
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 0:
            raise DurableCodingError("version must be a non-negative integer")
        if (
            not isinstance(self.schema_version, int)
            or isinstance(self.schema_version, bool)
            or self.schema_version != SCHEMA_VERSION
        ):
            raise DurableCodingError(
                f"unsupported coding run schema_version: {self.schema_version}"
            )
        _validate_timestamp(self.created_at, "created_at")
        _validate_timestamp(self.updated_at, "updated_at")
        if self.updated_at < self.created_at:
            raise DurableCodingError("updated_at cannot be earlier than created_at")
        proposal_required = {
            CodingRunStatus.AWAITING_APPROVAL, CodingRunStatus.APPROVED,
            CodingRunStatus.EXECUTING, CodingRunStatus.VALIDATING,
            CodingRunStatus.SUCCEEDED, CodingRunStatus.REJECTED,
            CodingRunStatus.NEEDS_REVIEW, CodingRunStatus.ACCEPTED,
            CodingRunStatus.HUMAN_REJECTED, CodingRunStatus.REWORK_REQUESTED,
        }
        if self.status in proposal_required and self.proposal is None:
            raise DurableCodingError(f"{self.status.value} run requires a persisted proposal")
        approval_required = {
            CodingRunStatus.APPROVED, CodingRunStatus.EXECUTING,
            CodingRunStatus.VALIDATING, CodingRunStatus.SUCCEEDED,
            CodingRunStatus.NEEDS_REVIEW, CodingRunStatus.ACCEPTED,
            CodingRunStatus.HUMAN_REJECTED, CodingRunStatus.REWORK_REQUESTED,
        }
        if self.status in approval_required and self.approval is None:
            raise DurableCodingError(f"{self.status.value} run requires a persisted approval")
        proposal_forbidden = {CodingRunStatus.QUEUED, CodingRunStatus.PREPARING}
        if self.status in proposal_forbidden and self.proposal is not None:
            raise DurableCodingError(
                f"{self.status.value} run cannot contain a proposal before awaiting_approval"
            )
        approval_forbidden = {
            CodingRunStatus.QUEUED, CodingRunStatus.PREPARING,
            CodingRunStatus.AWAITING_APPROVAL, CodingRunStatus.REJECTED,
        }
        if self.status in approval_forbidden and self.approval is not None:
            raise DurableCodingError(
                f"{self.status.value} run cannot contain an approval"
            )

    def transition(
        self,
        status: CodingRunStatus,
        *,
        proposal: CodingPlanProposal | None = None,
        approval: PlanApproval | None = None,
        phase: str | None = None,
        now: datetime | None = None,
    ) -> CodingRunRecord:
        """Return the next immutable version after validating the state transition."""
        if not isinstance(status, CodingRunStatus):
            raise DurableCodingError("status must be a CodingRunStatus")
        if status not in _RUN_TRANSITIONS[self.status]:
            raise DurableCodingError(
                f"invalid coding run transition: {self.status.value} -> {status.value}"
            )
        if proposal is not None:
            if self.proposal is not None and proposal != self.proposal:
                raise DurableCodingError("persisted proposal snapshot cannot be replaced")
            if self.proposal is None and status != CodingRunStatus.AWAITING_APPROVAL:
                raise DurableCodingError(
                    "a proposal can only be introduced when entering awaiting_approval"
                )
        if approval is not None:
            if self.approval is not None and approval != self.approval:
                raise DurableCodingError("persisted approval snapshot cannot be replaced")
            if self.approval is None and status != CodingRunStatus.APPROVED:
                raise DurableCodingError(
                    "an approval can only be introduced when entering approved"
                )
        timestamp = now or datetime.now(UTC)
        _validate_timestamp(timestamp, "now")
        if timestamp < self.updated_at:
            raise DurableCodingError("transition timestamp cannot move backwards")
        next_phase = phase if phase is not None else status.value
        return replace(
            self,
            proposal=proposal if proposal is not None else self.proposal,
            approval=approval if approval is not None else self.approval,
            status=status,
            phase=next_phase,
            version=self.version + 1,
            updated_at=timestamp,
        )

    def to_json(self) -> str:
        payload = {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "repository_id": self.repository_id,
            "request": _request_to_dict(self.request),
            "proposal": _proposal_to_dict(self.proposal) if self.proposal else None,
            "approval": _approval_to_dict(self.approval) if self.approval else None,
            "status": self.status.value,
            "phase": self.phase,
            "version": self.version,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }
        return _dump_bounded(payload)

    @classmethod
    def from_json(cls, raw: str) -> CodingRunRecord:
        data = _load_object(raw)
        _require_keys(data, {
            "schema_version", "run_id", "repository_id", "request", "proposal",
            "approval", "status", "phase", "version", "created_at", "updated_at",
        }, "coding run")
        try:
            return cls(
                schema_version=data["schema_version"],
                run_id=data["run_id"],
                repository_id=data["repository_id"],
                request=_request_from_dict(data["request"]),
                proposal=(
                    _proposal_from_dict(data["proposal"])
                    if data["proposal"] is not None else None
                ),
                approval=(
                    _approval_from_dict(data["approval"])
                    if data["approval"] is not None else None
                ),
                status=CodingRunStatus(data["status"]),
                phase=data["phase"],
                version=data["version"],
                created_at=_parse_timestamp(data["created_at"], "created_at"),
                updated_at=_parse_timestamp(data["updated_at"], "updated_at"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, DurableCodingError):
                raise
            raise DurableCodingError(f"invalid coding run record: {exc}") from exc


@dataclass(frozen=True, slots=True)
class CodingOperationRecord:
    """Append-only operation-journal value with explicit unknown-outcome state."""

    operation_id: str
    run_id: str
    task_id: str | None
    kind: CodingOperationKind
    sequence: int
    status: CodingOperationStatus
    input_fingerprint: str
    result_json: str | None
    version: int
    created_at: datetime
    updated_at: datetime
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name in ("operation_id", "run_id", "input_fingerprint"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise DurableCodingError(f"{name} must be a non-empty string")
        if self.task_id is not None and (
            not isinstance(self.task_id, str) or not self.task_id.strip()
        ):
            raise DurableCodingError("task_id must be a non-empty string or None")
        if not isinstance(self.kind, CodingOperationKind):
            raise DurableCodingError("kind must be a CodingOperationKind")
        if not isinstance(self.status, CodingOperationStatus):
            raise DurableCodingError("status must be a CodingOperationStatus")
        for name in ("sequence", "version"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise DurableCodingError(f"{name} must be a non-negative integer")
        if (
            not isinstance(self.schema_version, int)
            or isinstance(self.schema_version, bool)
            or self.schema_version != SCHEMA_VERSION
        ):
            raise DurableCodingError(f"unsupported operation schema_version: {self.schema_version}")
        if self.result_json is not None:
            _load_object(self.result_json)
        _validate_timestamp(self.created_at, "created_at")
        _validate_timestamp(self.updated_at, "updated_at")
        if self.updated_at < self.created_at:
            raise DurableCodingError("updated_at cannot be earlier than created_at")
        if self.status == CodingOperationStatus.SUCCEEDED and self.result_json is None:
            raise DurableCodingError("succeeded operation requires a result object")

    def transition(
        self,
        status: CodingOperationStatus,
        *,
        result: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> CodingOperationRecord:
        if not isinstance(status, CodingOperationStatus):
            raise DurableCodingError("status must be a CodingOperationStatus")
        # Validate required success evidence before transition legality so callers
        # receive the actionable missing-evidence error for unsupported success.
        if status == CodingOperationStatus.SUCCEEDED and result is None:
            raise DurableCodingError("succeeded operation requires a result object")
        if result is not None and not isinstance(result, dict):
            raise DurableCodingError("operation result must be a JSON object")
        if status not in _OPERATION_TRANSITIONS[self.status]:
            raise DurableCodingError(
                f"invalid operation transition: {self.status.value} -> {status.value}"
            )
        timestamp = now or datetime.now(UTC)
        _validate_timestamp(timestamp, "now")
        if timestamp < self.updated_at:
            raise DurableCodingError("transition timestamp cannot move backwards")
        return replace(
            self,
            status=status,
            result_json=_dump_bounded(result) if result is not None else self.result_json,
            version=self.version + 1,
            updated_at=timestamp,
        )

    def to_json(self) -> str:
        return _dump_bounded({
            "schema_version": self.schema_version,
            "operation_id": self.operation_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "kind": self.kind.value,
            "sequence": self.sequence,
            "status": self.status.value,
            "input_fingerprint": self.input_fingerprint,
            "result_json": self.result_json,
            "version": self.version,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        })

    @classmethod
    def from_json(cls, raw: str) -> CodingOperationRecord:
        data = _load_object(raw)
        _require_keys(data, {
            "schema_version", "operation_id", "run_id", "task_id", "kind",
            "sequence", "status", "input_fingerprint", "result_json",
            "version", "created_at", "updated_at",
        }, "coding operation")
        try:
            return cls(
                schema_version=data["schema_version"],
                operation_id=data["operation_id"],
                run_id=data["run_id"],
                task_id=data["task_id"],
                kind=CodingOperationKind(data["kind"]),
                sequence=data["sequence"],
                status=CodingOperationStatus(data["status"]),
                input_fingerprint=data["input_fingerprint"],
                result_json=data["result_json"],
                version=data["version"],
                created_at=_parse_timestamp(data["created_at"], "created_at"),
                updated_at=_parse_timestamp(data["updated_at"], "updated_at"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, DurableCodingError):
                raise
            raise DurableCodingError(f"invalid coding operation record: {exc}") from exc


def _validate_approval_binding(
    proposal: CodingPlanProposal, approval: PlanApproval
) -> None:
    if approval.plan_id != proposal.plan.plan_id:
        raise DurableCodingError("approval belongs to a different plan")
    if approval.plan_version != proposal.plan.version:
        raise DurableCodingError("approval plan version does not match proposal")
    if approval.plan_fingerprint != proposal.fingerprint:
        raise DurableCodingError("approval fingerprint does not match proposal")
    proposed = {scope.task_id: set(scope.paths) for scope in proposal.write_scopes}
    seen: set[str] = set()
    for scope in approval.approved_write_scopes:
        if scope.task_id in seen or scope.task_id not in proposed:
            raise DurableCodingError("approval contains duplicate or unknown task scope")
        if not set(scope.paths).issubset(proposed[scope.task_id]):
            raise DurableCodingError("approval write scope exceeds proposal")
        seen.add(scope.task_id)
    if len(set(approval.approved_validation_profiles)) != len(
        approval.approved_validation_profiles
    ):
        raise DurableCodingError("approval contains duplicate validation profiles")
    if not set(approval.approved_validation_profiles).issubset(
        proposal.permitted_validation_profiles
    ):
        raise DurableCodingError("approval validation profiles exceed host policy")


def _request_to_dict(request: CodingTaskRequest) -> dict[str, Any]:
    return {
        "repository_id": request.repository_id,
        "goal": request.goal,
        "repository_context": request.repository_context,
    }


def _request_from_dict(data: Any) -> CodingTaskRequest:
    _require_mapping(data, "request")
    _require_keys(data, {"repository_id", "goal", "repository_context"}, "request")
    return CodingTaskRequest(**data)


def _proposal_to_dict(proposal: CodingPlanProposal) -> dict[str, Any]:
    return {
        "request": _request_to_dict(proposal.request),
        "plan": proposal.plan.to_dict(),
        "write_scopes": [
            {"task_id": scope.task_id, "paths": list(scope.paths)}
            for scope in proposal.write_scopes
        ],
        "permitted_validation_profiles": list(proposal.permitted_validation_profiles),
    }


def _proposal_from_dict(data: Any) -> CodingPlanProposal:
    _require_mapping(data, "proposal")
    _require_keys(data, {
        "request", "plan", "write_scopes", "permitted_validation_profiles",
    }, "proposal")
    plan_data = data["plan"]
    _require_mapping(plan_data, "plan")
    _require_keys(plan_data, {"plan_id", "goal", "version", "tasks"}, "plan")
    if not isinstance(plan_data["tasks"], list):
        raise DurableCodingError("plan.tasks must be an array")
    tasks = []
    task_keys = {
        "task_id", "title", "description", "dependencies", "acceptance_criteria",
        "status", "result", "error",
    }
    for item in plan_data["tasks"]:
        _require_mapping(item, "task")
        _require_keys(item, task_keys, "task")
        if not isinstance(item["dependencies"], list) or not isinstance(
            item["acceptance_criteria"], list
        ):
            raise DurableCodingError("task dependencies and acceptance_criteria must be arrays")
        tasks.append(Task(
            task_id=item["task_id"],
            title=item["title"],
            description=item["description"],
            dependencies=tuple(item["dependencies"]),
            acceptance_criteria=tuple(item["acceptance_criteria"]),
            status=TaskStatus(item["status"]),
            result=item["result"],
            error=item["error"],
        ))
    plan = TaskPlan(
        plan_id=plan_data["plan_id"],
        goal=plan_data["goal"],
        version=plan_data["version"],
        tasks=tuple(tasks),
    )
    if not isinstance(data["write_scopes"], list):
        raise DurableCodingError("write_scopes must be an array")
    scopes = []
    for item in data["write_scopes"]:
        _require_mapping(item, "write scope")
        _require_keys(item, {"task_id", "paths"}, "write scope")
        if not isinstance(item["paths"], list):
            raise DurableCodingError("write scope paths must be an array")
        scopes.append(TaskWriteScope(item["task_id"], tuple(item["paths"])))
    profiles = data["permitted_validation_profiles"]
    if not isinstance(profiles, list):
        raise DurableCodingError("permitted_validation_profiles must be an array")
    return CodingPlanProposal(
        request=_request_from_dict(data["request"]),
        plan=plan,
        write_scopes=tuple(scopes),
        permitted_validation_profiles=tuple(profiles),
    )


def _approval_to_dict(approval: PlanApproval) -> dict[str, Any]:
    return {
        "plan_id": approval.plan_id,
        "plan_version": approval.plan_version,
        "plan_fingerprint": approval.plan_fingerprint,
        "approved_by": approval.approved_by,
        "approved_at": approval.approved_at.isoformat(),
        "approved_write_scopes": [
            {"task_id": scope.task_id, "paths": list(scope.paths)}
            for scope in approval.approved_write_scopes
        ],
        "approved_validation_profiles": list(approval.approved_validation_profiles),
    }


def _approval_from_dict(data: Any) -> PlanApproval:
    _require_mapping(data, "approval")
    _require_keys(data, {
        "plan_id", "plan_version", "plan_fingerprint", "approved_by", "approved_at",
        "approved_write_scopes", "approved_validation_profiles",
    }, "approval")
    if not isinstance(data["approved_write_scopes"], list):
        raise DurableCodingError("approved_write_scopes must be an array")
    scopes = []
    for item in data["approved_write_scopes"]:
        _require_mapping(item, "approved write scope")
        _require_keys(item, {"task_id", "paths"}, "approved write scope")
        if not isinstance(item["paths"], list):
            raise DurableCodingError("approved write scope paths must be an array")
        scopes.append(TaskWriteScope(item["task_id"], tuple(item["paths"])))
    profiles = data["approved_validation_profiles"]
    if not isinstance(profiles, list):
        raise DurableCodingError("approved_validation_profiles must be an array")
    return PlanApproval(
        plan_id=data["plan_id"],
        plan_version=data["plan_version"],
        plan_fingerprint=data["plan_fingerprint"],
        approved_by=data["approved_by"],
        approved_at=_parse_timestamp(data["approved_at"], "approved_at"),
        approved_write_scopes=tuple(scopes),
        approved_validation_profiles=tuple(profiles),
    )


def _require_mapping(value: Any, name: str) -> None:
    if not isinstance(value, dict):
        raise DurableCodingError(f"{name} must be an object")


def _require_keys(data: dict[str, Any], expected: set[str], name: str) -> None:
    actual = set(data)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise DurableCodingError(
            f"{name} fields mismatch (missing={missing}, unsupported={extra})"
        )


def _dump_bounded(payload: dict[str, Any]) -> str:
    try:
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise DurableCodingError(f"record is not JSON serializable: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_RECORD_JSON_BYTES:
        raise DurableCodingError("serialized record exceeds maximum size")
    return encoded


def _load_object(raw: str) -> dict[str, Any]:
    if not isinstance(raw, str):
        raise DurableCodingError("serialized record must be a string")
    if len(raw.encode("utf-8")) > MAX_RECORD_JSON_BYTES:
        raise DurableCodingError("serialized record exceeds maximum size")
    try:
        data = json.loads(
            raw,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise DurableCodingError(f"invalid serialized JSON: {exc}") from exc
    _require_mapping(data, "serialized record")
    return data


def _reject_non_finite_constant(value: str) -> None:
    raise DurableCodingError(f"non-standard JSON numeric constant: {value}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DurableCodingError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _parse_timestamp(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise DurableCodingError(f"{name} must be an ISO-8601 string")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise DurableCodingError(f"{name} must be a valid ISO-8601 timestamp") from exc
    _validate_timestamp(result, name)
    return result


def _validate_timestamp(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DurableCodingError(f"{name} must be timezone-aware")
