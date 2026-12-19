"""Host-configured Coding Agent task intake for the local Agent Console."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any
from uuid import uuid4

from agent_engineering.coding_agent import CodingAgentOrchestrator
from agent_engineering.coding_budget import BudgetedCodingProvider
from agent_engineering.coding_history import CodingHistory
from agent_engineering.coding_host import CodingHostService
from agent_engineering.coding_plan import (
    CodingPlanPlanner,
    CodingPlanPolicy,
    CodingTaskRequest,
    TaskWriteScope,
)
from agent_engineering.durable_coding import CodingRunRecord, CodingRunStatus
from agent_engineering.llm_patch_generator import LLMCodingPatchGenerator
from agent_engineering.patch_application import ScopedPatchApplier
from agent_engineering.provider import LLMProvider
from agent_engineering.queue import QueueTaskStatus
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.tracing import SpanKind, SpanStatus, TraceConflict, TraceSpan
from agent_engineering.validation import ValidationPolicy, ValidationProfile, ValidationRunner

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CodingConsoleConfig:
    """Trusted, operator-owned repository and execution configuration."""

    repository: Path
    repository_id: str
    database: Path
    write_paths: tuple[str, ...]
    validation_executable: str
    validation_args: tuple[str, ...] = ()
    validation_profile: str = "project-check"
    validation_retry_safe: bool = False
    max_repair_attempts: int = 1
    trusted_local: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.repository_id, str) or not re.fullmatch(
            r"[A-Za-z0-9:_.\/-]{1,128}", self.repository_id,
        ):
            raise ValueError("coding repository ID must be a safe 1–128 character identifier")
        if not self.write_paths or len(self.write_paths) > 40:
            raise ValueError("configure between 1 and 40 approved write paths")
        if len(set(self.write_paths)) != len(self.write_paths):
            raise ValueError("coding write paths must be unique")
        if not self.validation_executable or not self.validation_profile:
            raise ValueError("a host-owned validation executable and profile are required")
        if type(self.validation_retry_safe) is not bool:
            raise ValueError("validation_retry_safe must be a boolean")
        if (
            not isinstance(self.max_repair_attempts, int)
            or isinstance(self.max_repair_attempts, bool)
            or not 0 <= self.max_repair_attempts <= 2
        ):
            raise ValueError("max_repair_attempts must be an integer from 0 to 2")
        if self.trusted_local is not True:
            raise ValueError("local validation requires explicit trusted-local opt-in")
        if any(not isinstance(item, str) or "\x00" in item for item in self.validation_args):
            raise ValueError("validation arguments must be valid strings")


class CodingTaskConsole:
    """Expose durable CodingHostService operations to the authenticated local console."""

    def __init__(
        self, config: CodingConsoleConfig, provider: LLMProvider, *,
        budget_runtime: Any = None, budget_bindings: Any = None, trace_store: Any = None,
    ) -> None:
        if (budget_runtime is None) != (budget_bindings is None):
            raise ValueError("Coding Agent budget runtime and bindings must be configured together")
        self.config = config
        self.budget_bindings = budget_bindings
        self.trace_store = trace_store
        self.budget_agent_id = hashlib.sha256(
            config.repository_id.encode("utf-8")
        ).hexdigest()[:32]
        coding_provider = (
            BudgetedCodingProvider(provider, budget_runtime)
            if budget_runtime is not None else provider
        )
        self.root = config.repository.expanduser().resolve(strict=True)
        self.workspace = LocalRepositoryWorkspace(self.root)
        tracked = set(self._git("ls-files", "-z").split("\0"))
        missing = set(config.write_paths) - tracked
        if missing:
            raise ValueError("Coding Agent write paths must be existing tracked files")
        for path in config.write_paths:
            self.workspace.read_file(path)
        executable = shutil.which(config.validation_executable)
        if executable is None:
            raise ValueError("Coding Agent validation executable is not available on PATH")
        self.profile = ValidationProfile(
            config.validation_profile, executable, config.validation_args,
            retry_safe=config.validation_retry_safe,
        )
        policy = CodingPlanPolicy(
            allowed_write_paths=config.write_paths,
            validation_profiles=(self.profile.name,),
            max_context_chars=20_000,
        )
        orchestrator = CodingAgentOrchestrator(
            workspace=self.workspace,
            planner=CodingPlanPlanner(coding_provider, policy),
            patch_generator=LLMCodingPatchGenerator(coding_provider),
            patch_applier=ScopedPatchApplier(self.workspace),
            validation_runner=ValidationRunner(
                self.workspace, ValidationPolicy((self.profile,)),
            ),
        )
        database = config.database.expanduser().resolve()
        if database == self.root or self.root in database.parents:
            raise ValueError("Coding Agent database must be outside the target repository")
        database.parent.mkdir(parents=True, exist_ok=True)
        self.host = CodingHostService(
            database, orchestrator, repository_id=config.repository_id, owner_id="agent-console",
            execution_check=self._check_execution,
            max_repair_attempts=config.max_repair_attempts,
        )
        self.history = CodingHistory(str(database), config.repository_id, include_cancellation=True)
        self._repository_state(require_clean=False)

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "--no-pager", "-C", str(self.root), *args],
            check=True, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15,
        )
        return result.stdout

    def _repository_state(self, *, require_clean: bool = True) -> dict[str, str]:
        top = Path(self._git("rev-parse", "--show-toplevel").strip()).resolve()
        if top != self.root:
            raise ValueError("Coding Agent repository must be the Git checkout root")
        if require_clean and self._git("status", "--porcelain", "--untracked-files=all"):
            raise ValueError("Coding Agent requires a clean repository checkout")
        base_sha = self._git("rev-parse", "HEAD").strip()
        if len(base_sha) != 40 or any(char not in "0123456789abcdef" for char in base_sha):
            raise ValueError("could not establish an immutable Git base revision")
        try:
            origin = self._git("remote", "get-url", "origin").strip()
        except subprocess.CalledProcessError as exc:
            raise ValueError("Coding Agent requires a configured trusted origin remote") from exc
        if not origin:
            raise ValueError("Coding Agent requires a configured trusted origin remote")
        return {
            "base_sha": base_sha,
            "branch": self._git("branch", "--show-current").strip(),
            "repository_id": self.config.repository_id,
            "origin_fingerprint": hashlib.sha256(origin.encode("utf-8")).hexdigest(),
        }

    def _execution_policy_fingerprint(self) -> str:
        policy = {
            "checkout": str(self.root),
            "write_paths": sorted(self.config.write_paths),
            "validation": asdict(self.profile),
            "max_repair_attempts": self.config.max_repair_attempts,
        }
        encoded = json.dumps(policy, sort_keys=True).encode()
        return hashlib.sha256(encoded).hexdigest()

    def _check_snapshot(self, request: CodingTaskRequest, *, require_clean: bool) -> None:
        try:
            captured = json.loads(request.repository_context)
            repository = captured["repository"]
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("persisted repository snapshot is invalid") from exc
        current = self._repository_state(require_clean=require_clean)
        if current != repository:
            raise ValueError(
                "repository identity, branch or base revision changed; create a new run"
            )
        if captured.get("execution_policy_fingerprint") != self._execution_policy_fingerprint():
            raise ValueError("execution policy changed or was not recorded; create a new run")

    def _check_execution(self, run: CodingRunRecord) -> None:
        try:
            self._check_snapshot(
                run.request, require_clean=run.status is CodingRunStatus.APPROVED,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("could not recheck the approved checkout") from exc

    @staticmethod
    def _proposal(proposal) -> dict | None:
        if proposal is None:
            return None
        return {
            "fingerprint": proposal.fingerprint,
            "plan": proposal.plan.to_dict(),
            "write_scopes": [
                {"task_id": scope.task_id, "paths": list(scope.paths)}
                for scope in proposal.write_scopes
            ],
            "validation_profiles": list(proposal.permitted_validation_profiles),
        }

    def submit(self, goal: str, *, engineering_handoff: dict | None = None) -> dict:
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 6000:
            raise ValueError("coding goal must contain 1–6000 characters")
        state = self._repository_state()
        run_id = uuid4().hex
        trace_started_at = datetime.now(UTC).isoformat()
        files = self.workspace.list_files()
        previews = {}
        remaining = 10_000
        for path in self.config.write_paths:
            if remaining <= 0:
                break
            content = self.workspace.read_file(path)
            preview = content[:min(2_000, remaining)]
            previews[path] = preview
            remaining -= len(preview)
        context = json.dumps(
            {
                "coding_run_id": run_id,
                "trace_started_at": trace_started_at,
                "repository": state,
                "execution_policy_fingerprint": self._execution_policy_fingerprint(),
                "file_index": list(files[:150]),
                "file_index_truncated": len(files) > 150,
                "approved_path_previews_untrusted_data": previews,
                "host_write_paths": list(self.config.write_paths),
                **({"engineering_handoff_untrusted_data": engineering_handoff}
                   if engineering_handoff is not None else {}),
            },
            ensure_ascii=False, separators=(",", ":"),
        )
        if len(context) > 20_000:
            raise ValueError("repository context exceeds the configured planning limit")
        if self.budget_bindings is not None:
            self.budget_bindings.bind_run(
                run_id, self.budget_agent_id, source="agent",
            )
        proposal = asyncio.run(self.host.submit(
            run_id, CodingTaskRequest(self.config.repository_id, goal.strip(), context),
        ))
        status = asyncio.run(self.host.load_status(run_id))
        self._append_trace_once(TraceSpan(
            trace_id=run_id,
            span_id=self._span_id(run_id, "plan"),
            name="coding_agent.plan",
            kind=SpanKind.TASK,
            parent_span_id=self._span_id(run_id, "root"),
            status=SpanStatus.OK,
            started_at=trace_started_at,
            ended_at=datetime.now(UTC).isoformat(),
            attributes=(
                ("base_sha", state["base_sha"]),
                ("branch", state["branch"]),
                ("task_count", len(proposal.plan.tasks)),
                ("write_scope_count", len(proposal.write_scopes)),
                ("validation_profile_count", len(proposal.permitted_validation_profiles)),
            ),
        ))
        return {
            "id": run_id,
            "status": status.status.value,
            "phase": status.phase,
            "base_sha": state["base_sha"],
            "proposal": self._proposal(proposal),
        }

    def approve(
        self, run_id: str, *, expected_fingerprint: str, write_scopes: list,
        validation_profiles: list,
    ) -> dict:
        proposal = asyncio.run(self.host.load_proposal(run_id))
        if proposal is None:
            raise KeyError(run_id)
        self._check_snapshot(proposal.request, require_clean=True)
        if not isinstance(write_scopes, list) or not isinstance(validation_profiles, list):
            raise ValueError("approval scopes and validation profiles must be arrays")
        scopes = []
        for item in write_scopes:
            if not isinstance(item, dict) or set(item) != {"task_id", "paths"}:
                raise ValueError("each write scope must contain task_id and paths")
            if not isinstance(item["task_id"], str) or not isinstance(item["paths"], list):
                raise ValueError("invalid write scope")
            if any(not isinstance(path, str) for path in item["paths"]):
                raise ValueError("write scope paths must be strings")
            scopes.append(TaskWriteScope(item["task_id"], tuple(item["paths"])))
        if any(not isinstance(name, str) for name in validation_profiles):
            raise ValueError("validation profiles must be strings")
        if not any(scope.paths for scope in scopes) or not validation_profiles:
            raise ValueError("approve at least one writable path and one validation profile")
        status = asyncio.run(self.host.approve(
            run_id,
            expected_fingerprint=expected_fingerprint,
            approved_by="local-operator",
            write_scopes=tuple(scopes),
            validation_profiles=tuple(validation_profiles),
        ))
        self._append_trace_once(TraceSpan(
            trace_id=run_id,
            span_id=self._span_id(run_id, "approval"),
            name="coding_agent.approval",
            kind=SpanKind.INTERNAL,
            parent_span_id=self._span_id(run_id, "root"),
            status=SpanStatus.OK,
            started_at=datetime.now(UTC).isoformat(),
            ended_at=datetime.now(UTC).isoformat(),
            attributes=(
                ("approved_write_scope_count", len(scopes)),
                ("approved_path_count", sum(len(scope.paths) for scope in scopes)),
                ("validation_profile_count", len(validation_profiles)),
            ),
        ))
        return {
            "id": status.run_id,
            "status": status.status.value,
            "phase": status.phase,
            "version": status.version,
            "queue_status": status.queue_status.value if status.queue_status else None,
        }

    def reject(self, run_id: str, *, expected_fingerprint: str) -> dict:
        asyncio.run(self.host.reject(run_id, expected_fingerprint=expected_fingerprint))
        return self.detail(run_id)

    def human_review(
        self, run_id: str, *, decision: str, comment: str = "",
    ) -> dict:
        asyncio.run(self.host.human_review(
            run_id, decision=decision, actor="local-operator", comment=comment,
        ))
        return self.detail(run_id)

    def accept(self, run_id: str, *, comment: str = "") -> dict:
        return self.human_review(run_id, decision="accepted", comment=comment)

    def reject_delivery(self, run_id: str, *, comment: str = "") -> dict:
        return self.human_review(run_id, decision="rejected", comment=comment)

    def request_rework(self, run_id: str, *, comment: str = "") -> dict:
        return self.human_review(run_id, decision="rework_requested", comment=comment)

    def cancel(self, run_id: str) -> dict:
        asyncio.run(self.host.cancel(run_id))
        return self.detail(run_id)

    def detail(self, run_id: str) -> dict:
        status = asyncio.run(self.host.load_status(run_id))
        proposal = asyncio.run(self.host.load_proposal(run_id))
        report = asyncio.run(self.host.load_report(run_id))
        request_context = json.loads(proposal.request.repository_context) if proposal else {}
        repository = request_context.get("repository", {})
        state, phase = status.status.value, status.phase
        cancellation = self.history.cancellation_state(run_id)
        if cancellation and state not in {"succeeded", "failed", "rejected"}:
            state = phase = cancellation
        self._append_terminal_trace(
            run_id, state, phase, repository, report,
            request_context.get("trace_started_at"),
        )
        return {
            "id": status.run_id,
            "type": "Coding Agent",
            "name": self.config.repository_id,
            "status": state,
            "phase": phase,
            "version": status.version,
            "can_cancel": cancellation is None and state in {"approved", "executing", "validating"}
            and status.queue_status in {QueueTaskStatus.PENDING, QueueTaskStatus.CLAIMED},
            "proposal": self._proposal(proposal),
            "base_sha": repository.get("base_sha"),
            "branch": repository.get("branch"),
            "trace_id": run_id if self.trace_store is not None else None,
            "budget": self._budget_summary(run_id),
            "report": report,
            **({
                "engineering_handoff": {
                    key: value for key, value in
                    request_context["engineering_handoff_untrusted_data"].items() if key != "output"
                },
            } if "engineering_handoff_untrusted_data" in request_context else {}),
        }

    def _budget_summary(self, run_id: str) -> dict | None:
        if self.budget_bindings is None:
            return None
        account_id = self.budget_bindings.account_for_run(run_id)
        account = self.budget_bindings.store.get_snapshot(
            self.budget_bindings.scope, account_id,
        )
        if account is None:
            return None
        limits = account.limits.to_dict()
        committed = account.committed.to_dict()
        reserved = account.reserved.to_dict()
        remaining = {
            key: None if limit is None else max(
                0, limit - committed[key] - reserved[key],
            )
            for key, limit in limits.items()
        }
        return {
            "currency": account.currency,
            "scale": account.scale,
            "limits": limits,
            "committed": committed,
            "reserved": reserved,
            "remaining": remaining,
        }

    @staticmethod
    def _span_id(run_id: str, name: str) -> str:
        return hashlib.sha256(f"{run_id}:coding:{name}".encode()).hexdigest()[:32]

    def _append_trace_once(self, span: TraceSpan) -> None:
        if self.trace_store is None:
            return
        try:
            if any(
                existing.span_id == span.span_id
                for existing in self.trace_store.get_trace(span.trace_id)
            ):
                return
            self.trace_store.append(span)
        except TraceConflict:
            return
        except Exception:
            _LOG.exception("Could not persist Coding Agent trace span")

    def _append_terminal_trace(
        self, run_id: str, run_status: str, phase: str, repository: dict,
        report: dict | None, trace_started_at: str | None,
    ) -> None:
        if self.trace_store is None or run_status not in {
            "succeeded", "failed", "rejected", "interrupted", "needs_review", "cancelled",
        }:
            return
        now = datetime.now(UTC).isoformat()
        try:
            spans = self.trace_store.get_trace(run_id)
        except Exception:
            _LOG.exception("Could not read Coding Agent trace for terminal run")
            return
        approval = next(
            (span for span in spans if span.span_id == self._span_id(run_id, "approval")),
            None,
        )
        started = approval.ended_at if approval and approval.ended_at else (
            trace_started_at or now
        )
        successful = run_status == "succeeded"
        self._append_trace_once(TraceSpan(
            trace_id=run_id,
            span_id=self._span_id(run_id, "execution"),
            name="coding_agent.execution",
            kind=SpanKind.TASK,
            parent_span_id=self._span_id(run_id, "root"),
            status=SpanStatus.OK if successful else SpanStatus.ERROR,
            started_at=started,
            ended_at=now,
            attributes=(
                ("run_status", run_status),
                ("phase", phase),
                ("changed_path_count", len((report or {}).get("changed_paths", ()))),
                ("validation_count", len((report or {}).get("validation_results", ()))),
                ("failure_stage", (report or {}).get("failure_stage")),
                ("failure_category", (report or {}).get("failure_category")),
            ),
        ))
        self._append_trace_once(TraceSpan(
            trace_id=run_id,
            span_id=self._span_id(run_id, "root"),
            name="coding_agent.run",
            kind=SpanKind.AGENT,
            status=SpanStatus.OK if successful else SpanStatus.ERROR,
            started_at=trace_started_at or started,
            ended_at=now,
            attributes=(
                ("run_status", run_status),
                ("phase", phase),
                ("base_sha", repository.get("base_sha")),
                ("branch", repository.get("branch")),
            ),
        ))

    def list(self) -> dict:
        return self.history.list()

    def run_once(self):
        return asyncio.run(self.host.dispatcher.run_once())

    def run_worker(self, stop: Event) -> None:
        while not stop.is_set():
            try:
                self.run_once()
            except Exception:
                _LOG.exception("Coding Agent worker iteration failed")
            stop.wait(0.2)
