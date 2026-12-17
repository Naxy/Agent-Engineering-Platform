"""Versioned JSON boundary for authenticated Coding Agent hosts."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from typing import Any, BinaryIO

from agent_engineering.coding_host import CodingHostConflict, CodingHostService
from agent_engineering.coding_plan import CodingPlanProposal, CodingTaskRequest, TaskWriteScope
from agent_engineering.coding_run_store import CodingRunLeaseRejected, CodingRunStoreConflict
from agent_engineering.queue import RunQueueConflict
from agent_engineering.worker import WorkerLeaseLost, WorkerLeaseUnavailable

_METHODS = frozenset({"submit", "proposal", "approve", "status", "report", "human_review"})
_MAX_REQUEST_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class CodingHostPrincipal:
    """Identity and repository permissions supplied by the authenticating host."""

    actor: str
    permissions: frozenset[str]

    def __post_init__(self) -> None:
        _string(self.actor, limit=128)
        if not isinstance(self.permissions, frozenset) or not self.permissions <= _METHODS:
            raise ValueError("unknown host permission")


def _string(value: object, *, limit: int | None = None, allow_empty: bool = False) -> str:
    if (
        not isinstance(value, str) or "\x00" in value
        or (not allow_empty and not value.strip())
    ):
        raise ValueError("invalid text")
    size = len(value.encode("utf-8"))
    if limit is not None and size > limit:
        raise ValueError("text exceeds byte limit")
    return value


def _object(
    value: object, required: set[str], optional: frozenset[str] = frozenset(),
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
        {"version": 1, "id": request_id, **data}, ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def _proposal(proposal: CodingPlanProposal | None) -> dict[str, Any] | None:
    if proposal is None:
        return None
    return {
        "fingerprint": proposal.fingerprint,
        "plan": proposal.plan.to_dict(),
        "write_scopes": [asdict(scope) for scope in proposal.write_scopes],
        "validation_profiles": proposal.permitted_validation_profiles,
    }


class CodingHostJsonAdapter:
    """Dispatch bounded JSON requests using host-supplied authorization."""

    def __init__(self, service: CodingHostService) -> None:
        self.service = service

    async def handle(self, message: bytes, principal: CodingHostPrincipal) -> bytes:
        if len(message) > _MAX_REQUEST_BYTES:
            return _response(None, error="request_too_large")
        request_id = None
        try:
            request = _object(
                json.loads(
                    message.decode("utf-8"), object_pairs_hook=_unique_fields,
                    parse_constant=_invalid_constant,
                ),
                {"version", "id", "method", "params"},
            )
            request_id = _string(request["id"], limit=128)
            if type(request["version"]) is not int or request["version"] != 1:
                return _response(request_id, error="unsupported_version")
            method = _string(request["method"], limit=32)
        except (ValueError, RecursionError):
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
        except (CodingHostConflict, CodingRunStoreConflict, RunQueueConflict):
            return _response(request_id, error="conflict")
        except (CodingRunLeaseRejected, WorkerLeaseLost, WorkerLeaseUnavailable):
            return _response(request_id, error="busy")
        except ValueError:
            return _response(request_id, error="invalid_params")
        except Exception:
            return _response(request_id, error="internal_error")

    async def _dispatch(
        self, method: str, value: object, principal: CodingHostPrincipal,
    ) -> dict[str, Any] | None:
        if method == "submit":
            params = _object(value, {"run_id", "goal"}, frozenset({"repository_context"}))
            request = CodingTaskRequest(
                self.service.repository_id, _string(params["goal"]),
                _string(params.get("repository_context", ""), allow_empty=True),
            )
            run_id = _string(params["run_id"], limit=128)
            return _proposal(await self.service.submit(run_id, request))
        if method == "approve":
            params = _object(
                value, {"run_id", "expected_fingerprint"},
                frozenset({"write_scopes", "validation_profiles"}),
            )
            scopes = []
            for item in _array(params.get("write_scopes", [])):
                scope = _object(item, {"task_id", "paths"})
                scopes.append(TaskWriteScope(
                    _string(scope["task_id"]),
                    tuple(_string(path) for path in _array(scope["paths"])),
                ))
            status = await self.service.approve(
                _string(params["run_id"], limit=128),
                expected_fingerprint=_string(params["expected_fingerprint"], limit=64),
                approved_by=principal.actor,
                write_scopes=tuple(scopes),
                validation_profiles=tuple(
                    _string(profile) for profile in _array(params.get("validation_profiles", []))
                ),
            )
            return asdict(status)
        if method == "human_review":
            review = _object(
                value, {"run_id", "decision"}, frozenset({"comment"}),
            )
            return await self.service.human_review(
                _string(review["run_id"], limit=128),
                decision=_string(review["decision"], limit=32),
                actor=principal.actor,
                comment=_string(review.get("comment", ""), limit=2000, allow_empty=True),
            )
        params = _object(value, {"run_id"})
        run_id = _string(params["run_id"], limit=128)
        if method == "proposal":
            return _proposal(await self.service.load_proposal(run_id))
        if method == "status":
            return asdict(await self.service.load_status(run_id))
        return await self.service.load_report(run_id)

    async def serve_json_lines(
        self, source: BinaryIO, destination: BinaryIO, principal: CodingHostPrincipal,
    ) -> None:
        """Serve a host-owned stream, closing the session on oversized frames."""
        def write(response: bytes) -> None:
            destination.write(response + b"\n")
            destination.flush()

        while line := await asyncio.to_thread(source.readline, _MAX_REQUEST_BYTES + 2):
            message = line.removesuffix(b"\n")
            response = await self.handle(message, principal)
            await asyncio.to_thread(write, response)
            if len(message) > _MAX_REQUEST_BYTES:
                return
