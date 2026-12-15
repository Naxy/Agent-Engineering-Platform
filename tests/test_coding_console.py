from __future__ import annotations

import json
import subprocess

import pytest

from agent_engineering.coding_console import CodingConsoleConfig, CodingTaskConsole
from agent_engineering.models import Message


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


def test_submission_rejects_dirty_repository(tmp_path):
    repository, console = make_console(tmp_path)
    (repository / "src" / "app.py").write_text("uncommitted = True\n", encoding="utf-8")

    with pytest.raises(ValueError, match="clean repository"):
        console.submit("Change the application.")
