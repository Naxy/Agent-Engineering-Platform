"""Versioned JSON boundary for host-authorized Multi-Agent execution."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from typing import Any, BinaryIO

from agent_engineering.multi_agent import (
    MultiAgentCoordinator,
    MultiAgentExecutionScope,
    TaskAssignment,
)
from agent_engineering.task_planning import Task, TaskPlan

_METHODS = frozenset({"submit", "resume", "status", "report"})
_MAX_REQUEST_BYTES = 160 * 1024
_MAX_ID_BYTES = 128
_MAX_ROLE_BYTES = 128


@dataclass(frozen=True, slots=True)
class MultiAgentHostPrincipal:
    """Authorization supplied by the authenticating host, never by JSON input."""

    actor: str
    permissions: frozenset[str]
    allowed_roles: frozenset[str]
    tenant_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.actor, limit=_MAX_ID_BYTES)
        if self.tenant_id is not None:
            _text(self.tenant_id, limit=_MAX_ID_BYTES)
        if not isinstance(self.permissions, frozenset) or not self.permissions <= _METHODS:
            raise ValueError("unknown host permission")
        if not isinstance(self.allowed_roles, frozenset):
            raise ValueError("allowed_roles must be a frozenset")
        for role in self.allowed_roles:
            _text(role, limit=_MAX_ROLE_BYTES)

    @property
    def execution_scope(self) -> MultiAgentExecutionScope:
        return MultiAgentExecutionScope(
            self.actor if self.tenant_id is None else self.tenant_id,
            self.actor,
            self.allowed_roles,
            actor_scoped=self.tenant_id is None,
        )


def _text(
    value: object, *, limit: int | None = None, allow_empty: bool = False
) -> str:
    if (
        not isinstance(value, str)
        or "\x00" in value
        or (not allow_empty and not value.strip())
    ):
        raise ValueError("invalid text")
    size = len(value.encode("utf-8"))
    if limit is not None and size > limit:
        raise ValueError("text exceeds byte limit")
    return value


def _object(
    value: object, required: set[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(value, dict) or not required <= value.keys() <= required | optional:
        raise ValueError("unexpected object fields")
    return value


def _array(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("expected array")
    return value


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError("nonfinite JSON number")


def _response(request_id: str | None, **data: Any) -> bytes:
    return json.dumps(
        {"version": 1, "id": request_id, **data},
        ensure_ascii=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("ascii")


def _task_plan(value: object) -> TaskPlan:
    plan = _object(value, {"plan_id", "goal", "tasks"}, frozenset({"version"}))
    tasks = []
    for raw in _array(plan["tasks"]):
        item = _object(
            raw,
            {"task_id", "title", "description"},
            frozenset({"dependencies", "acceptance_criteria"}),
        )
        tasks.append(
            Task(
                task_id=_text(item["task_id"], limit=_MAX_ID_BYTES),
                title=_text(item["title"], limit=4096),
                description=_text(item["description"], limit=16 * 1024),
                dependencies=tuple(
                    _text(value, limit=_MAX_ID_BYTES)
                    for value in _array(item.get("dependencies", []))
                ),
                acceptance_criteria=tuple(
                    _text(value, limit=4096)
                    for value in _array(item.get("acceptance_criteria", []))
                ),
            )
        )
    version = plan.get("version", 0)
    if type(version) is not int or version != 0:
        raise ValueError("source plan version must be zero")
    return TaskPlan(
        plan_id=_text(plan["plan_id"], limit=_MAX_ID_BYTES),
        goal=_text(plan["goal"], limit=16 * 1024),
        tasks=tuple(tasks),
        version=version,
    )


def _report(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "execution_id": value.execution_id,
        "status": value.status,
        "tasks": [
            {
                "task_id": task.task_id,
                "role": task.role,
                "status": task.status.value,
                "result": task.result,
                "error": task.error,
            }
            for task in value.tasks
        ],
        "blocked_task_ids": list(value.blocked_task_ids),
    }


class MultiAgentHostJsonAdapter:
    """Expose bounded Multi-Agent operations through a host-authorized JSON API."""

    def __init__(self, coordinator: MultiAgentCoordinator) -> None:
        self.coordinator = coordinator

    async def handle(self, message: bytes, principal: MultiAgentHostPrincipal) -> bytes:
        if not isinstance(message, bytes) or len(message) > _MAX_REQUEST_BYTES:
            return _response(None, error="request_too_large")
        request_id = None
        try:
            request = _object(
                json.loads(
                    message.decode("utf-8"),
                    object_pairs_hook=_unique_fields,
                    parse_constant=_invalid_constant,
                ),
                {"version", "id", "method", "params"},
            )
            request_id = _text(request["id"], limit=_MAX_ID_BYTES)
            if type(request["version"]) is not int or request["version"] != 1:
                return _response(request_id, error="unsupported_version")
            method = _text(request["method"], limit=32)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _response(request_id, error="invalid_request")
        if method not in _METHODS:
            return _response(request_id, error="unknown_method")
        if method not in principal.permissions:
            return _response(request_id, error="forbidden")
        try:
            result = await self._dispatch(method, request["params"], principal)
            return _response(request_id, result=result)
        except KeyError:
            return _response(request_id, error="not_found")
        except PermissionError:
            return _response(request_id, error="forbidden")
        except ValueError:
            return _response(request_id, error="invalid_params")
        except Exception:
            return _response(request_id, error="internal_error")

    async def _dispatch(
        self, method: str, value: object, principal: MultiAgentHostPrincipal
    ) -> dict[str, Any] | None:
        scope = principal.execution_scope
        if method == "submit":
            params = _object(value, {"plan", "assignments"})
            plan = _task_plan(params["plan"])
            assignments = []
            for raw in _array(params["assignments"]):
                item = _object(raw, {"task_id", "role"})
                task_id = _text(item["task_id"], limit=_MAX_ID_BYTES)
                role = _text(item["role"], limit=_MAX_ROLE_BYTES)
                if role not in principal.allowed_roles:
                    raise PermissionError("role is not permitted for this principal")
                assignments.append({"task_id": task_id, "role": role})
            execution_id = await asyncio.to_thread(
                self.coordinator.submit,
                plan,
                tuple(TaskAssignment(**item) for item in assignments),
                scope=scope,
            )
            return {"execution_id": execution_id, "status": "submitted"}
        if method == "resume":
            params = _object(value, {"execution_id"})
            execution_id = _text(params["execution_id"], limit=256)
            report = await asyncio.to_thread(self.coordinator.resume, execution_id, scope=scope)
            return _report(report)
        params = _object(value, {"execution_id"})
        execution_id = _text(params["execution_id"], limit=256)
        if method == "status":
            status = await asyncio.to_thread(
                self.coordinator.load_status, execution_id, scope=scope
            )
            if status is None:
                raise KeyError(execution_id)
            return asdict(status)
        report = await asyncio.to_thread(self.coordinator.load_report, execution_id, scope=scope)
        if report is None:
            raise KeyError(execution_id)
        return _report(report)

    async def serve_json_lines(
        self, source: BinaryIO, destination: BinaryIO, principal: MultiAgentHostPrincipal
    ) -> None:
        """Serve newline-delimited requests over a stream owned by the host."""

        def write(response: bytes) -> None:
            destination.write(response + b"\n")
            destination.flush()

        while line := await asyncio.to_thread(source.readline, _MAX_REQUEST_BYTES + 2):
            message = line.removesuffix(b"\n")
            response = await self.handle(message, principal)
            await asyncio.to_thread(write, response)
            if len(message) > _MAX_REQUEST_BYTES:
                return
