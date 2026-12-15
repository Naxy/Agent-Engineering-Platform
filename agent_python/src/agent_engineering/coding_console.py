"""Host-configured Coding Agent task intake for the local Agent Console."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from threading import Event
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
from agent_engineering.llm_patch_generator import LLMCodingPatchGenerator
from agent_engineering.patch_application import ScopedPatchApplier
from agent_engineering.provider import LLMProvider
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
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
        if self.trusted_local is not True:
            raise ValueError("local validation requires explicit trusted-local opt-in")
        if any(not isinstance(item, str) or "\x00" in item for item in self.validation_args):
            raise ValueError("validation arguments must be valid strings")


class CodingTaskConsole:
    """Expose durable CodingHostService operations to the authenticated local console."""

    def __init__(
        self, config: CodingConsoleConfig, provider: LLMProvider, *,
        budget_runtime: Any = None, budget_bindings: Any = None,
    ) -> None:
        if (budget_runtime is None) != (budget_bindings is None):
            raise ValueError("Coding Agent budget runtime and bindings must be configured together")
        self.config = config
        self.budget_bindings = budget_bindings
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
        )
        self.history = CodingHistory(str(database), config.repository_id)
        self._repository_state()

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", "--no-pager", "-C", str(self.root), *args],
            check=True, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=15,
        )
        return result.stdout

    def _repository_state(self) -> dict[str, str]:
        top = Path(self._git("rev-parse", "--show-toplevel").strip()).resolve()
        if top != self.root:
            raise ValueError("Coding Agent repository must be the Git checkout root")
        if self._git("status", "--porcelain", "--untracked-files=all"):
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

    def submit(self, goal: str) -> dict:
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 6000:
            raise ValueError("coding goal must contain 1–6000 characters")
        state = self._repository_state()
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
                "repository": state,
                "file_index": list(files[:150]),
                "file_index_truncated": len(files) > 150,
                "approved_path_previews_untrusted_data": previews,
                "host_write_paths": list(self.config.write_paths),
            },
            ensure_ascii=False, separators=(",", ":"),
        )
        if len(context) > 20_000:
            raise ValueError("repository context exceeds the configured planning limit")
        run_id = uuid4().hex
        if self.budget_bindings is not None:
            self.budget_bindings.bind_run(
                run_id, self.budget_agent_id, source="agent",
            )
        proposal = asyncio.run(self.host.submit(
            run_id, CodingTaskRequest(self.config.repository_id, goal.strip(), context),
        ))
        status = asyncio.run(self.host.load_status(run_id))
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
        try:
            captured = json.loads(proposal.request.repository_context)["repository"]
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("persisted repository snapshot is invalid") from exc
        current = self._repository_state()
        if current != captured:
            raise ValueError(
                "repository identity, branch or base revision changed; create a new run"
            )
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
        return {
            "id": status.run_id,
            "status": status.status.value,
            "phase": status.phase,
            "version": status.version,
            "queue_status": status.queue_status.value if status.queue_status else None,
        }

    def detail(self, run_id: str) -> dict:
        status = asyncio.run(self.host.load_status(run_id))
        proposal = asyncio.run(self.host.load_proposal(run_id))
        report = asyncio.run(self.host.load_report(run_id))
        request_context = json.loads(proposal.request.repository_context) if proposal else {}
        repository = request_context.get("repository", {})
        return {
            "id": status.run_id,
            "type": "Coding Agent",
            "name": self.config.repository_id,
            "status": status.status.value,
            "phase": status.phase,
            "version": status.version,
            "proposal": self._proposal(proposal),
            "base_sha": repository.get("base_sha"),
            "branch": repository.get("branch"),
            "report": report,
        }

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
