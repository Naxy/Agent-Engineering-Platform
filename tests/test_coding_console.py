from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import replace
from urllib.request import Request, urlopen

import pytest

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.coding_console import CodingConsoleConfig, CodingTaskConsole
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
def test_validation_command_change_requires_a_new_run(tmp_path, approved):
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
        replace(console.config, validation_args=("-V",)), PlanningProvider(),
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
