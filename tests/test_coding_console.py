from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.coding_console import CodingConsoleConfig, CodingTaskConsole
from agent_engineering.coding_run_store import SQLiteCodingRunStore
from agent_engineering.durable_coding import CodingOperationKind, CodingOperationStatus
from agent_engineering.models import Message
from agent_engineering.tracing import SQLiteTraceStore


class PlanningProvider:
    def complete(self, messages, tools=()):
        assert not tools
        return Message(
            role="assistant",
            content=json.dumps({
                "tasks": [{
                    "id": "edit",
                    "title": "Update application",
                    "description": "Make the requested application change.",
                    "dependencies": [],
                    "acceptance_criteria": ["The requested behavior is present."],
                    "write_paths": ["src/app.py"],
                }],
            }),
        )


def make_repository(root):
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "test@example.invalid"], check=True,
    )
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "initial"], check=True)
    subprocess.run([
        "git", "-C", str(root), "remote", "add", "origin",
        "https://github.com/example/project.git",
    ], check=True)


def make_console(tmp_path):
    repository = tmp_path / "repository"
    make_repository(repository)
    config = CodingConsoleConfig(
        repository=repository,
        repository_id="example/project",
        database=tmp_path / "runs" / "coding.sqlite",
        write_paths=("src/app.py",),
        validation_executable="python",
        validation_args=("-m", "pytest", "-q"),
        trusted_local=True,
    )
    return repository, CodingTaskConsole(config, PlanningProvider())


@pytest.mark.parametrize("attempts", [0, 1, 2])
def test_console_wires_host_bounded_repair_attempts(tmp_path, attempts):
    repository = tmp_path / "repository"
    make_repository(repository)
    config = CodingConsoleConfig(
        repository=repository,
        repository_id="example/project",
        database=tmp_path / "runs" / f"coding-{attempts}.sqlite",
        write_paths=("src/app.py",),
        validation_executable="python",
        validation_args=("-m", "pytest", "-q"),
        max_repair_attempts=attempts,
        trusted_local=True,
    )
    console = CodingTaskConsole(config, PlanningProvider())
    assert console.host.dispatcher.worker.handler.max_repair_attempts == attempts


@pytest.mark.parametrize("attempts", [-1, 3, True])
def test_console_rejects_out_of_range_repair_attempts(tmp_path, attempts):
    repository = tmp_path / "repository"
    make_repository(repository)
    with pytest.raises(ValueError, match="max_repair_attempts"):
        CodingConsoleConfig(
            repository=repository,
            repository_id="example/project",
            database=tmp_path / "runs" / "coding.sqlite",
            write_paths=("src/app.py",),
            validation_executable="python",
            max_repair_attempts=attempts,
            trusted_local=True,
        )


def test_submit_creates_durable_reviewable_run_and_captures_base_revision(tmp_path):
    _, console = make_console(tmp_path)
    created = console.submit("Change the application value to 2.")

    assert created["status"] == "awaiting_approval"
    assert len(created["base_sha"]) == 40
    assert created["proposal"]["write_scopes"] == [
        {"task_id": "edit", "paths": ["src/app.py"]}
    ]

    detail = console.detail(created["id"])
    assert detail["status"] == "awaiting_approval"
    assert detail["base_sha"] == created["base_sha"]
    assert detail["proposal"]["fingerprint"] == created["proposal"]["fingerprint"]
    assert console.list()["runs"][0]["id"] == created["id"]

    reopened = CodingTaskConsole(console.config, PlanningProvider())
    assert reopened.detail(created["id"])["status"] == "awaiting_approval"
    assert reopened.detail(created["id"])["base_sha"] == created["base_sha"]


def test_approval_rejects_repository_revision_change_after_planning(tmp_path):
    repository, console = make_console(tmp_path)
    created = console.submit("Change the application value to 2.")
    (repository / "README.md").write_text("new base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repository), "commit", "-qm", "move base"], check=True)

    with pytest.raises(ValueError, match="base revision changed"):
        console.approve(
            created["id"],
            expected_fingerprint=created["proposal"]["fingerprint"],
            write_scopes=created["proposal"]["write_scopes"],
            validation_profiles=created["proposal"]["validation_profiles"],
        )


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("policy_change", [
    {"validation_args": ("-V",)},
    {"max_repair_attempts": 2},
    {"validation_retry_safe": True},
])
def test_execution_policy_change_requires_a_new_run(tmp_path, approved, policy_change):
    repository, console = make_console(tmp_path)
    created = console.submit("Change the application value to 2.")
    decision = {
        "expected_fingerprint": created["proposal"]["fingerprint"],
        "write_scopes": created["proposal"]["write_scopes"],
        "validation_profiles": created["proposal"]["validation_profiles"],
    }
    if approved:
        console.approve(created["id"], **decision)
    reopened = CodingTaskConsole(
        replace(console.config, **policy_change), PlanningProvider(),
    )
    if approved:
        reopened.run_once()
        detail = reopened.detail(created["id"])
        assert detail["status"] == "failed"
        assert detail["report"]["failure_stage"] == "execution_policy"
        assert detail["report"]["changed_paths"] == []
    else:
        with pytest.raises(ValueError, match="execution policy changed"):
            reopened.approve(created["id"], **decision)
        assert reopened.detail(created["id"])["status"] == "awaiting_approval"
    assert (repository / "src/app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_worker_rechecks_clean_checkout_before_any_patch(tmp_path):
    repository, console = make_console(tmp_path)
    created = console.submit("Change the application value to 2.")
    console.approve(
        created["id"],
        expected_fingerprint=created["proposal"]["fingerprint"],
        write_scopes=created["proposal"]["write_scopes"],
        validation_profiles=created["proposal"]["validation_profiles"],
    )
    changed_file = repository / "src/app.py"
    changed_file.write_text("user_change = True\n", encoding="utf-8")
    reopened = CodingTaskConsole(console.config, PlanningProvider())
    reopened.run_once()
    detail = reopened.detail(created["id"])
    assert detail["status"] == "failed"
    assert detail["report"]["failure_stage"] == "execution_policy"
    assert detail["report"]["validation_results"] == []
    assert changed_file.read_text(encoding="utf-8") == "user_change = True\n"


def test_submission_rejects_dirty_repository(tmp_path):
    repository, console = make_console(tmp_path)
    (repository / "src" / "app.py").write_text("uncommitted = True\n", encoding="utf-8")

    with pytest.raises(ValueError, match="clean repository"):
        console.submit("Change the application.")

def test_runs_console_exposes_authenticated_coding_intake_and_approval(tmp_path):
    _, coding = make_console(tmp_path)
    console = AgentConsole(
        tmp_path / "console", PlanningProvider, profile="test", coding_tasks=coding,
    )
    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(address + "/runs", timeout=5) as response:
                page = response.read().decode()
            token = re.search(r'const CONSOLE_TOKEN="([a-f0-9]{64})"', page)[1]

            def request(path, body=None, method="GET"):
                headers = {"X-Console-Token": token}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode()
                with urlopen(Request(
                    address + path, data=data, headers=headers, method=method,
                ), timeout=10) as response:
                    return response.status, json.load(response)

            status, created = request(
                "/api/coding-runs", {"goal": "Change the application value."}, "POST",
            )
            assert status == 201
            assert created["status"] == "awaiting_approval"
            status, detail = request("/api/coding-runs/" + created["id"])
            assert status == 200
            assert detail["proposal"]["fingerprint"] == created["proposal"]["fingerprint"]

            status, approved = request(
                "/api/coding-runs/" + created["id"] + "/approve",
                {
                    "expected_fingerprint": created["proposal"]["fingerprint"],
                    "write_scopes": created["proposal"]["write_scopes"],
                    "validation_profiles": created["proposal"]["validation_profiles"],
                },
                "POST",
            )
            assert status == 202
            assert approved["status"] == "approved"
            assert approved["queue_status"] == "pending"
            assert request("/api/coding-runs")[1]["runs"][0]["id"] == created["id"]
            cancel_path = "/api/coding-runs/" + created["id"] + "/cancel"
            with pytest.raises(HTTPError) as unauthenticated:
                urlopen(Request(address + cancel_path, data=b"{}", method="POST"), timeout=5)
            assert unauthenticated.value.code == 403
            status, cancelled = request(cancel_path, {}, "POST")
            assert status == 202
            assert cancelled["status"] == "cancelled"
            assert request(cancel_path, {}, "POST")[1]["status"] == "cancelled"
            assert request("/api/coding-runs")[1]["runs"][0]["status"] == "cancelled"
            assert coding.run_once() is None
            reopened = CodingTaskConsole(coding.config, PlanningProvider())
            assert reopened.detail(created["id"])["status"] == "cancelled"

        finally:
            server.shutdown()
            thread.join(timeout=5)

def test_coding_task_plan_and_approval_are_linked_to_shared_trace_store(tmp_path):
    _, original = make_console(tmp_path)
    trace_store = SQLiteTraceStore(tmp_path / "agent-runtime.sqlite")
    console = CodingTaskConsole(
        original.config, PlanningProvider(), trace_store=trace_store,
    )
    created = console.submit("Change the application value to 2.")
    console.approve(
        created["id"],
        expected_fingerprint=created["proposal"]["fingerprint"],
        write_scopes=created["proposal"]["write_scopes"],
        validation_profiles=created["proposal"]["validation_profiles"],
    )

    detail = console.detail(created["id"])
    assert detail["trace_id"] == created["id"]
    spans = trace_store.get_trace(created["id"])
    assert {span.name for span in spans} == {
        "coding_agent.plan", "coding_agent.approval",
    }
    assert all(span.trace_id == created["id"] for span in spans)


def test_rejected_plan_is_durable_and_cannot_be_approved(tmp_path):
    repository, console = make_console(tmp_path)
    created = console.submit("Change the application value.")
    run_id = created["id"]
    fingerprint = created["proposal"]["fingerprint"]
    with pytest.raises(ValueError, match="fingerprint"):
        console.reject(run_id, expected_fingerprint="stale")
    assert console.reject(run_id, expected_fingerprint=fingerprint)["status"] == "rejected"
    reopened = CodingTaskConsole(console.config, PlanningProvider())
    assert reopened.reject(run_id, expected_fingerprint=fingerprint)["status"] == "rejected"
    with pytest.raises(ValueError, match="not awaiting approval"):
        reopened.approve(
            run_id,
            expected_fingerprint=fingerprint,
            write_scopes=created["proposal"]["write_scopes"],
            validation_profiles=created["proposal"]["validation_profiles"],
        )
    assert (repository / "src" / "app.py").read_text().strip() == "value = 1"


def test_cancellation_during_patch_generation_prevents_file_changes(tmp_path):
    repository, console = make_console(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    class PausingProvider(PlanningProvider):
        def complete(self, messages, tools=()):
            payload = json.loads(messages[-1].content)
            if "task_untrusted_data" not in payload:
                return super().complete(messages, tools)
            entered.set()
            if not release.wait(timeout=20):
                raise RuntimeError("test did not release the patch provider")
            return Message(
                role="assistant",
                content=json.dumps({"patches": [
                    {"path": "src/app.py", "replacement_content": "value = 2\n"},
                ]}),
            )

    coding = CodingTaskConsole(console.config, PausingProvider())
    created = coding.submit("Change the application value to 2.")
    run_id = created["id"]
    coding.approve(
        run_id,
        expected_fingerprint=created["proposal"]["fingerprint"],
        write_scopes=created["proposal"]["write_scopes"],
        validation_profiles=created["proposal"]["validation_profiles"],
    )
    worker = threading.Thread(target=coding.run_once)
    worker.start()
    try:
        assert entered.wait(timeout=20)
        assert coding.cancel(run_id)["status"] == "cancelling"
        assert coding.list()["runs"][0]["status"] == "cancelling"
    finally:
        release.set()
        worker.join(timeout=20)
    assert not worker.is_alive()
    assert coding.detail(run_id)["status"] == "cancelled"
    assert coding.run_once() is None
    assert (repository / "src/app.py").read_text(encoding="utf-8") == "value = 1\n"


class _PatchProvider(PlanningProvider):
    def complete(self, messages, tools=()):
        if "task_untrusted_data" not in json.loads(messages[-1].content):
            return super().complete(messages, tools)
        return Message(
            role="assistant",
            content=json.dumps({"patches": [
                {"path": "src/app.py", "replacement_content": "value = 2\n"},
            ]}),
        )


class _ExitBeforePatchJournal(SQLiteCodingRunStore):
    def save_operation_fenced(self, record, lease, *, expected_version, now=None):
        if (
            record.kind is CodingOperationKind.PATCH_APPLICATION
            and record.status is CodingOperationStatus.SUCCEEDED
        ):
            os._exit(91)
        return super().save_operation_fenced(
            record, lease, expected_version=expected_version, now=now,
        )


def _crash_console_worker(repository, database):
    coding = CodingTaskConsole(_recovery_config(Path(repository), Path(database)), _PatchProvider())
    dispatcher = coding.host.dispatcher
    dispatcher.worker.store = dispatcher.store = _ExitBeforePatchJournal(database)
    dispatcher.worker.lease_seconds = 6
    dispatcher.queue_lease_seconds = 2
    dispatcher.worker.heartbeat_interval = 1
    dispatcher.worker.handler.task_lease_seconds = 4
    coding.run_once()


def _recovery_config(repository, database):
    return CodingConsoleConfig(
        repository=repository,
        repository_id="example/recovery",
        database=database,
        write_paths=("src/app.py",),
        validation_executable=sys.executable,
        validation_args=(
            "-c",
            "from pathlib import Path; "
            "assert Path('src/app.py').read_text().strip() == 'value = 2'",
        ),
        trusted_local=True,
    )


def test_console_recovers_after_process_exits_between_patch_and_journal(tmp_path):
    repository = tmp_path / "repository"
    make_repository(repository)
    database = tmp_path / "coding.sqlite"
    config = _recovery_config(repository, database)
    original = CodingTaskConsole(config, PlanningProvider())
    created = original.submit("Change the application value to 2.")
    run_id = created["id"]
    original.approve(
        run_id,
        expected_fingerprint=created["proposal"]["fingerprint"],
        write_scopes=created["proposal"]["write_scopes"],
        validation_profiles=created["proposal"]["validation_profiles"],
    )
    tests = Path(__file__).resolve().parent
    source = tests.parent / "agent_python" / "src"
    child = subprocess.run(
        [sys.executable, "-c", "import sys; from test_coding_console import "
         "_crash_console_worker; _crash_console_worker(*sys.argv[1:])",
         str(repository), str(database)],
        env={**os.environ, "PYTHONPATH": os.pathsep.join((str(tests), str(source)))},
        capture_output=True, text=True, check=False, timeout=25,
    )
    assert child.returncode == 91, child.stderr
    assert (repository / "src/app.py").read_text(encoding="utf-8") == "value = 2\n"

    reopened = CodingTaskConsole(config, PlanningProvider())
    assert reopened.detail(run_id)["status"] == "executing"
    recovery_claims = []
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        claimed = reopened.run_once()
        if claimed is not None:
            recovery_claims.append(claimed.task)
        result = reopened.detail(run_id)
        if result["status"] == "succeeded":
            break
        time.sleep(0.2)
    assert result["status"] == "succeeded", result
    assert recovery_claims[-1].attempts == 2
    assert result["proposal"]["fingerprint"] == created["proposal"]["fingerprint"]
    assert result["report"]["changed_paths"] == ["src/app.py"]
    assert result["report"]["applied_patches"][0]["recovered"] is True
    assert result["report"]["validation_results"][0]["exit_code"] == 0



def test_workflow_handoff_coding_intake_is_explicit_and_retains_source(tmp_path):
    repository, coding = make_console(tmp_path)
    console = AgentConsole(
        tmp_path / "console", PlanningProvider, profile="test", coding_tasks=coding,
    )
    agent = console.register(name="Reviewer", instructions="Review the evidence.")
    console.workflows.execute_step = lambda *_: (
        '{"summary":"reviewed","evidence":"source","verdict":"ready","conflicts":"none"}'
    )
    saved = console.workflows.save({
        "name": "Engineering review",
        "steps": [{
            "id": "review", "title": "Inspect code", "agent_id": agent.id,
            "agent_version": 1, "dependencies": [], "engineering_role": "reviewer",
            "result_fields": ["summary", "evidence", "verdict", "conflicts"],
        }],
    })
    run_id = "a" * 32
    console.workflows.submit(
        saved["id"], {"goal": "Inspect code", "version": 1, "run_id": run_id},
    )
    console.workflows.resume_next()
    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(address + "/runs", timeout=5) as response:
                page = response.read().decode()
                token = re.search(r'const CONSOLE_TOKEN="([a-f0-9]{64})"', page)[1]
            body = {
                "goal": "Change the application value.",
                "workflow_id": saved["id"], "workflow_run_id": run_id, "workflow_step_id": "review",
            }

            def submit(payload, *, authenticated=True):
                return urlopen(Request(
                    address + "/api/coding-runs", data=json.dumps(payload).encode(), method="POST",
                    headers={"Content-Type": "application/json",
                             **({"X-Console-Token": token} if authenticated else {})},
                ), timeout=10)

            with pytest.raises(HTTPError) as denied:
                submit(body, authenticated=False)
            assert denied.value.code == 403
            with pytest.raises(HTTPError) as invalid:
                submit({"goal": body["goal"], "workflow_id": saved["id"]})
            assert invalid.value.code == 400
            with pytest.raises(HTTPError) as forged:
                submit({**body, "workflow_step_id": "missing"})
            assert forged.value.code == 404
            assert coding.list()["runs"] == []
            with submit(body) as response:
                assert response.status == 201
                created = json.load(response)
            detail = coding.detail(created["id"])
            assert detail["status"] == "awaiting_approval"
            assert detail["engineering_handoff"]["workflow_run_id"] == run_id
            assert "output" not in detail["engineering_handoff"]
            proposal = asyncio.run(coding.host.load_proposal(created["id"]))
            context = json.loads(proposal.request.repository_context)
            assert context["engineering_handoff_untrusted_data"]["output"] == (
                '{"conflicts":"none","evidence":"source","summary":"reviewed","verdict":"ready"}'
            )
            assert coding.host.dispatcher.queue.load(created["id"]) is None
            assert (repository / "src/app.py").read_text() == "value = 1\n"
        finally:
            server.shutdown()
            thread.join(timeout=5)
