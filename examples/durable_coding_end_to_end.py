"""Run the durable Coding Agent against a disposable repository without model access."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import agent_engineering as ae

_PATH = "src/greeting.py"
_ORIGINAL = 'def greet(name):\n    return f"Hello, {name}"\n'
_REPLACEMENT = 'def greet(name):\n    return f"Hello, {name}!"\n'
_RUN_ID = "offline-greeting-demo"
_REPOSITORY_ID = "offline-greeting"
_PROFILE = "check-greeting"


class _FixedProvider:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def complete(self, messages, tools=()) -> ae.Message:
        if not messages or tools:
            raise ValueError("the Coding Agent demo expects messages without tools")
        return ae.Message(role="assistant", content=json.dumps(self.payload))


def _build_agent(workspace: ae.LocalRepositoryWorkspace) -> ae.CodingAgentOrchestrator:
    planner = ae.CodingPlanPlanner(
        _FixedProvider({
            "tasks": [
                {
                    "id": "inspect",
                    "title": "Inspect the greeting",
                    "description": "Use the provided snapshot to identify the greeting format.",
                    "dependencies": [],
                    "acceptance_criteria": ["The existing greeting format is identified."],
                    "write_paths": [],
                },
                {
                    "id": "punctuate",
                    "title": "Add punctuation",
                    "description": "End the greeting with an exclamation mark.",
                    "dependencies": ["inspect"],
                    "acceptance_criteria": ["greet('Ada') returns 'Hello, Ada!'."],
                    "write_paths": [_PATH],
                },
            ],
        }),
        ae.CodingPlanPolicy(allowed_write_paths=("src",), validation_profiles=(_PROFILE,)),
    )
    generator = ae.LLMCodingPatchGenerator(
        _FixedProvider({"patches": [{"path": _PATH, "replacement_content": _REPLACEMENT}]})
    )
    profile = ae.ValidationProfile(
        name=_PROFILE,
        executable=sys.executable,
        args=(
            "-I",
            "-c",
            "import runpy\n"
            "greet = runpy.run_path('src/greeting.py')['greet']\n"
            "if greet('Ada') != 'Hello, Ada!':\n"
            "    raise SystemExit('unexpected greeting')\n"
            "print('greeting check passed')",
        ),
        timeout_seconds=10,
    )
    return ae.CodingAgentOrchestrator(
        workspace=workspace,
        planner=planner,
        patch_generator=generator,
        patch_applier=ae.ScopedPatchApplier(workspace),
        validation_runner=ae.ValidationRunner(workspace, ae.ValidationPolicy((profile,))),
    )


def _emit(event: str, **data: object) -> None:
    print(json.dumps({"event": event, **data}), flush=True)


def _workspace(directory: Path) -> ae.LocalRepositoryWorkspace:
    root = directory / "workspace"
    (root / "src").mkdir(parents=True)
    (root / _PATH).write_text(_ORIGINAL, encoding="utf-8", newline="\n")
    return ae.LocalRepositoryWorkspace(root)


async def _serve_demo(directory: Path) -> int:
    host = ae.CodingHostService(
        directory / "coding.sqlite", _build_agent(_workspace(directory)),
        repository_id=_REPOSITORY_ID, owner_id="demo-json-worker",
    )
    principal = ae.CodingHostPrincipal(
        "offline-demo-operator", frozenset({"submit", "proposal", "approve", "status", "report"}),
    )
    adapter = ae.CodingHostJsonAdapter(host)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(host.dispatcher.run_forever(poll_interval=0.05))
        try:
            await adapter.serve_json_lines(sys.stdin.buffer, sys.stdout.buffer, principal)
        finally:
            await host.dispatcher.shutdown()
    return 0


async def _run_demo(directory: Path, *, review: bool) -> int:
    workspace = _workspace(directory)
    agent = _build_agent(workspace)
    database = directory / "coding.sqlite"
    host = ae.CodingHostService(
        database, agent, repository_id=_REPOSITORY_ID, owner_id="demo-host",
    )
    proposal = await host.submit(_RUN_ID, ae.CodingTaskRequest(
        repository_id=_REPOSITORY_ID,
        goal="End the greeting with an exclamation mark.",
        repository_context=workspace.read_file(_PATH),
    ))
    _emit(
        "proposal",
        plan=proposal.plan.to_dict(),
        fingerprint=proposal.fingerprint,
        write_scopes={scope.task_id: scope.paths for scope in proposal.write_scopes},
        validation_profiles=proposal.permitted_validation_profiles,
    )
    changed = workspace.read_file(_PATH) != _ORIGINAL
    _emit("approval_required", workspace_changed=changed)
    if not review or changed:
        return int(changed)
    if sys.stdin.readline().strip() != "approve":
        _emit("approval_declined")
        return 0

    submitted = await host.approve(
        _RUN_ID, expected_fingerprint=proposal.fingerprint,
        approved_by="offline-demo-operator",
        write_scopes=(ae.TaskWriteScope("punctuate", (_PATH,)),),
        validation_profiles=(_PROFILE,),
    )
    _emit(
        "submitted", run_id=submitted.run_id,
        queue_status=submitted.queue_status.value if submitted.queue_status else None,
    )
    dispatched = await host.dispatcher.run_once()
    if dispatched is None or dispatched.task.status is not ae.QueueTaskStatus.COMPLETED:
        _emit("dispatch_incomplete", run_id=_RUN_ID, error=dispatched.error if dispatched else None)
        return 1

    reader = ae.CodingHostService(
        database, agent, repository_id=_REPOSITORY_ID, owner_id="demo-report-reader",
    )
    report = await reader.load_report(_RUN_ID)
    if report is None:
        _emit("report_unavailable", run_id=_RUN_ID)
        return 1
    _emit("report", run_id=_RUN_ID, report=report)
    return 0 if report["status"] == "succeeded" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--review", action="store_true", help="review the displayed proposal and type approve",
    )
    modes.add_argument(
        "--json-lines", action="store_true", help="serve JSON lines for the disposable workspace",
    )
    arguments = parser.parse_args()
    with TemporaryDirectory(prefix="durable-coding-demo-") as directory:
        if arguments.json_lines:
            return asyncio.run(_serve_demo(Path(directory)))
        return asyncio.run(_run_demo(Path(directory), review=arguments.review))


if __name__ == "__main__":
    raise SystemExit(main())
