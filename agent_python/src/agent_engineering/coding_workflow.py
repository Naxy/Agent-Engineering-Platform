"""Interactive Coding Agent for a clean, trusted local Git checkout."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from agent_engineering.coding_agent import CodingAgentOrchestrator
from agent_engineering.coding_host import CodingHostService
from agent_engineering.coding_plan import CodingPlanPlanner, CodingPlanPolicy, CodingTaskRequest
from agent_engineering.coding_run_store import CodingRunStoreError, SQLiteCodingRunStore
from agent_engineering.durable_coding import CodingOperationKind
from agent_engineering.llm_patch_generator import LLMCodingPatchGenerator
from agent_engineering.patch_application import ScopedPatchApplier
from agent_engineering.provider import LLMProvider, OpenAICompatibleChatClient
from agent_engineering.queue import QueueTaskStatus
from agent_engineering.repository_workspace import LocalRepositoryWorkspace, WorkspaceError
from agent_engineering.validation import ValidationPolicy, ValidationProfile, ValidationRunner

_PROFILE = "project-check"


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-pager", "-C", str(root), *args],
        encoding="utf-8", errors="replace", timeout=30,
    )


def _diff(root: Path, *paths: str) -> str:
    return _git(root, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                "HEAD", "--", *paths)


def _check_changes(root: Path, base: str, paths: tuple[str, ...]) -> None:
    if _git(root, "rev-parse", "HEAD").strip() != base:
        raise ValueError("checkout HEAD changed during the workflow")
    changed = set(_git(root, "diff", "--name-only", "-z", "--no-renames", "HEAD").split("\0"))
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z")
    if changed - {"", *paths} or untracked:
        raise ValueError("checkout contains changes outside the approved write paths")


def _emit(event: str, **data: object) -> None:
    print(json.dumps({"event": event, **data}, ensure_ascii=True), flush=True)


def _confirm(instruction: str, token: str) -> bool:
    print(instruction, file=sys.stderr, flush=True)
    return sys.stdin.readline().strip() == token


async def run_workflow(
    workspace: LocalRepositoryWorkspace,
    database: Path,
    goal: str,
    paths: tuple[str, ...],
    context_paths: tuple[str, ...],
    profile: ValidationProfile,
    provider: LLMProvider,
) -> int:
    """Plan, approve, validate, and optionally repair once using the durable host."""
    root = workspace.root
    tracked = set(_git(root, "ls-files", "-z").split("\0"))
    if (set(context_paths) | set(paths)) - tracked:
        raise ValueError("write and context paths must be tracked files")
    if Path(_git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise ValueError("repository path must point to the Git checkout root")
    if _git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("start from a clean checkout")
    database = database.resolve()
    if database.is_relative_to(root):
        raise ValueError("keep the workflow database outside the checkout")
    base = _git(root, "rev-parse", "HEAD").strip()
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if not paths or not goal.strip():
        raise ValueError("provide a goal and at least one tracked write path")
    if len(goal) > 6000:
        raise ValueError("goal must be at most 6000 characters")

    policy = CodingPlanPolicy(allowed_write_paths=paths, validation_profiles=(profile.name,))
    agent = CodingAgentOrchestrator(
        workspace=workspace,
        planner=CodingPlanPlanner(provider, policy),
        patch_generator=LLMCodingPatchGenerator(provider),
        patch_applier=ScopedPatchApplier(workspace),
        validation_runner=ValidationRunner(workspace, ValidationPolicy((profile,))),
    )
    execution_id = uuid4().hex
    host = CodingHostService(database, agent, repository_id=base, owner_id=execution_id)
    attempts: list[dict] = []
    repair = ""
    _emit("started", execution_id=execution_id, base_commit=base, branch=branch,
          goal=goal, validation_command=[profile.executable, *profile.args])
    for attempt in (1, 2):
        run_id = f"{execution_id}-{attempt}"
        before = _diff(root)
        snapshots = {
            path: workspace.read_file(path) for path in dict.fromkeys((*paths, *context_paths))
        }
        context = json.dumps({"files": snapshots, "previous_validation_untrusted_data": repair},
                             ensure_ascii=False)
        proposal = await host.submit(run_id, CodingTaskRequest(base, goal, context))
        _emit("proposal", run_id=run_id, plan=proposal.plan.to_dict(),
              fingerprint=proposal.fingerprint, scopes={
                  scope.task_id: scope.paths for scope in proposal.write_scopes
              })
        if not _confirm("Review the plan and type approve to execute it.", "approve"):
            _emit("delivery", status="approval_declined", attempts=attempts, diff=before)
            return 1
        _check_changes(root, base, paths)
        if before != _diff(root):
            raise ValueError("checkout changed while waiting for approval")
        if snapshots != {path: workspace.read_file(path) for path in snapshots}:
            raise ValueError("repository context changed while waiting for approval")
        for scope in proposal.write_scopes:
            if set(scope.paths) - set(paths):
                raise ValueError("the proposal must only write explicitly allowed files")
        await host.approve(
            run_id, expected_fingerprint=proposal.fingerprint, approved_by="local-operator",
            write_scopes=proposal.write_scopes, validation_profiles=(profile.name,),
        )
        dispatch = await host.dispatcher.run_once()
        report = await host.load_report(run_id)
        if (
            dispatch is None or dispatch.task.run_id != run_id
            or dispatch.task.status is not QueueTaskStatus.COMPLETED or report is None
        ):
            raise RuntimeError(f"run {run_id} did not publish a report")
        operations = SQLiteCodingRunStore(database).list_operations(run_id)
        validation = []
        for operation in operations:
            if operation.kind is CodingOperationKind.VALIDATION and operation.result_json:
                result = json.loads(operation.result_json).get("validation_result")
                if result is not None:
                    validation.append(result)
        attempts.append({"run_id": run_id, "report": report, "validation": validation})
        _check_changes(root, base, paths)
        diff = _diff(root)
        _emit("review", **attempts[-1], diff=diff)
        if attempt == 1 and report["failure_stage"] == "validation" and validation:
            result = validation[-1]
            if result["status"] == "failed" and result["exit_code"] is not None:
                repair = (
                    f"Prior attempt failed validation {profile.name}. Repair the implementation "
                    f"while preserving the original goal and test. Exit code "
                    f"{result['exit_code']}. Output:\n"
                    f"{result['stdout'][-1500:]}\n{result['stderr'][-1500:]}"
                )
                continue
        passed = report["status"] == "succeeded" and bool(diff)
        accepted = passed and _confirm("Review the final diff and type accept.", "accept")
        if accepted:
            _check_changes(root, base, paths)
            if diff != _diff(root):
                raise ValueError("checkout changed while waiting for final review")
        status = "accepted" if accepted else "review_declined" if passed else "failed"
        _emit("delivery", status=status, base_commit=base, branch=branch,
              head_commit=_git(root, "rev-parse", "HEAD").strip(), attempts=attempts, diff=diff)
        return 0 if accepted else 1
    raise AssertionError("workflow ended without a delivery result")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--goal", required=True)
    parser.add_argument("--write", action="append", required=True, help="Tracked writable path")
    parser.add_argument("--context", action="append", default=[], help="Tracked read-only path")
    parser.add_argument("--env-file", type=Path, help="Operator-owned provider configuration")
    parser.add_argument("--trusted-local", action="store_true",
                        help="Permit local execution of tests against generated code")
    parser.add_argument("check", nargs=argparse.REMAINDER, help="-- ABSOLUTE_EXECUTABLE ARGS")
    args = parser.parse_args()
    command = args.check[1:] if args.check[:1] == ["--"] else args.check
    if not args.trusted_local or not command:
        parser.error("provide --trusted-local and an explicit validation command after --")
    if args.env_file:
        load_dotenv(args.env_file)
    try:
        # Use a fresh database so this one-shot worker cannot dispatch somebody else's run.
        args.database = args.database.resolve()
        if args.database.is_relative_to(args.repo.resolve()):
            raise ValueError("keep the workflow database outside the checkout")
        provider = OpenAICompatibleChatClient(timeout=120)
        profile = ValidationProfile(_PROFILE, command[0], tuple(command[1:]))
        args.database.touch(exist_ok=False)
        return asyncio.run(run_workflow(
            LocalRepositoryWorkspace(args.repo), args.database, args.goal, tuple(args.write),
            tuple(args.context), profile, provider,
        ))
    except (
        OSError, ValueError, RuntimeError, CodingRunStoreError, WorkspaceError,
        subprocess.SubprocessError,
    ) as exc:
        _emit("error", message=str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
