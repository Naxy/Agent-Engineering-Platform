from __future__ import annotations

import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from agent_engineering.console_workflows import WorkflowConsole


def test_workflow_restart_after_execution_commit_before_run_finalization(tmp_path):
    database = tmp_path / "workflow.sqlite"
    marker = tmp_path / "step-calls"
    script = r"""
import os
import sys
from pathlib import Path
from uuid import uuid4

from agent_engineering.console_workflows import WorkflowConsole
from agent_engineering.multi_agent import MultiAgentCoordinator

database, marker = map(Path, sys.argv[1:])

def lookup(agent_id, version):
    return {"id": agent_id, "version": version, "name": "Recovery Agent"}

def execute(agent, goal, dependencies):
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("step-executed\n")
    return "durable step result"

console = WorkflowConsole(database, lookup, execute)
agent_id = uuid4().hex
workflow = console.save({
    "name": "Restart recovery",
    "steps": [{
        "id": "step1",
        "title": "Persist one result",
        "agent_id": agent_id,
        "agent_version": 1,
        "dependencies": [],
    }],
})
run_id = uuid4().hex
console.submit(workflow["id"], {
    "goal": "Complete the recovery check",
    "run_id": run_id,
    "version": 1,
})

resume = MultiAgentCoordinator.resume

def crash_after_durable_execution(self, execution_id, *, scope=None):
    report = resume(self, execution_id, scope=scope)
    if report.status == "succeeded":
        # Simulate a process exit after task results commit but before
        # WorkflowConsole marks workflow_runs.finished.
        os._exit(73)
    return report

MultiAgentCoordinator.resume = crash_after_durable_execution
assert console.resume_next()
"""
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "agent_python" / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database), str(marker)],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert completed.returncode == 73, completed.stderr
    assert marker.read_text(encoding="utf-8").splitlines() == ["step-executed"]

    from agent_engineering.console_workflows import WorkflowConsole

    def lookup(agent_id, version):
        return {"id": agent_id, "version": version, "name": "Recovery Agent"}

    def execute(agent, goal, dependencies):
        raise AssertionError("a committed Workflow step must not execute again")

    console = WorkflowConsole(database, lookup, execute)
    assert console.resume_next()
    assert not console.resume_next()
    with closing(console._connect()) as db:
        row = db.execute("SELECT id, workflow_id, finished FROM workflow_runs").fetchone()
    assert row["finished"] == 1
    report = console.run(row["workflow_id"], row["id"])
    assert report["status"] == "succeeded"
    assert report["steps"][0]["output"] == "durable step result"
    assert marker.read_text(encoding="utf-8").splitlines() == ["step-executed"]


def test_workflow_restart_after_execution_creation_before_first_claim(tmp_path):
    database = tmp_path / "workflow.sqlite"
    marker = tmp_path / "step-calls"
    script = r"""
import os
import sys
from pathlib import Path
from uuid import uuid4

from agent_engineering.console_workflows import WorkflowConsole
from agent_engineering.multi_agent import MultiAgentCoordinator

database, marker = map(Path, sys.argv[1:])

def lookup(agent_id, version):
    return {"id": agent_id, "version": version, "name": "Recovery Agent"}

def execute(agent, goal, dependencies):
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("step-executed\n")
    return "resumed after execution registration"

console = WorkflowConsole(database, lookup, execute)
agent_id = uuid4().hex
workflow = console.save({
    "name": "Resume after registration",
    "steps": [{
        "id": "step1",
        "title": "Execute after restart",
        "agent_id": agent_id,
        "agent_version": 1,
        "dependencies": [],
    }],
})
run_id = uuid4().hex
console.submit(workflow["id"], {
    "goal": "Resume the registered execution",
    "run_id": run_id,
    "version": 1,
})

def crash_before_first_claim(self, execution_id, *, scope=None):
    report = self.load_report(execution_id, scope=scope)
    assert report is not None and report.status == "in_progress"
    os._exit(74)

MultiAgentCoordinator.resume = crash_before_first_claim
assert console.resume_next()
"""
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "agent_python" / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database), str(marker)],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert completed.returncode == 74, completed.stderr
    assert not marker.exists()

    def lookup(agent_id, version):
        return {"id": agent_id, "version": version, "name": "Recovery Agent"}

    def execute(agent, goal, dependencies):
        with marker.open("a", encoding="utf-8") as stream:
            stream.write("step-executed\n")
        return "resumed after execution registration"

    console = WorkflowConsole(database, lookup, execute)
    assert console.resume_next()
    assert not console.resume_next()
    with closing(console._connect()) as db:
        row = db.execute(
            "SELECT id, workflow_id, execution_id, finished FROM workflow_runs"
        ).fetchone()
    assert row["execution_id"]
    assert row["finished"] == 1
    report = console.run(row["workflow_id"], row["id"])
    assert report["status"] == "succeeded"
    assert report["steps"][0]["output"] == "resumed after execution registration"
    assert marker.read_text(encoding="utf-8").splitlines() == ["step-executed"]


def test_workflow_restart_after_plan_persisted_before_outer_link(tmp_path):
    database = tmp_path / "workflow.sqlite"
    step_marker = tmp_path / "step-calls"
    execution_marker = tmp_path / "execution-id"
    script = r"""
import os
import sys
from pathlib import Path
from uuid import uuid4

from agent_engineering.console_workflows import WorkflowConsole
from agent_engineering.multi_agent import MultiAgentCoordinator

database, step_marker, execution_marker = map(Path, sys.argv[1:])

def lookup(agent_id, version):
    return {"id": agent_id, "version": version, "name": "Recovery Agent"}

def execute(agent, goal, dependencies):
    with step_marker.open("a", encoding="utf-8") as stream:
        stream.write("step-executed\n")
    return "recovered after outer link crash"

console = WorkflowConsole(database, lookup, execute)
agent_id = uuid4().hex
workflow = console.save({
    "name": "Recover after plan persistence",
    "steps": [{
        "id": "step1",
        "title": "Execute after re-registration",
        "agent_id": agent_id,
        "agent_version": 1,
        "dependencies": [],
    }],
})
console.submit(workflow["id"], {
    "goal": "Recover the execution link",
    "run_id": uuid4().hex,
    "version": 1,
})

submit = MultiAgentCoordinator.submit

def crash_after_plan_commit(self, plan, assignments, *, scope=None):
    execution_id = submit(self, plan, assignments, scope=scope)
    execution_marker.write_text(execution_id, encoding="utf-8")
    # The plan is durable, but WorkflowConsole has not stored execution_id yet.
    os._exit(76)

MultiAgentCoordinator.submit = crash_after_plan_commit
assert console.resume_next()
"""
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "agent_python" / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database), str(step_marker), str(execution_marker)],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert completed.returncode == 76, completed.stderr
    assert execution_marker.read_text(encoding="utf-8")
    assert not step_marker.exists()

    def lookup(agent_id, version):
        return {"id": agent_id, "version": version, "name": "Recovery Agent"}

    def execute(agent, goal, dependencies):
        with step_marker.open("a", encoding="utf-8") as stream:
            stream.write("step-executed\n")
        return "recovered after outer link crash"

    console = WorkflowConsole(database, lookup, execute)
    assert console.resume_next()
    with closing(console._connect()) as db:
        row = db.execute(
            "SELECT id, workflow_id, execution_id, finished FROM workflow_runs"
        ).fetchone()
        plan_count = db.execute("SELECT COUNT(*) FROM task_plans").fetchone()[0]
    assert row["execution_id"] == execution_marker.read_text(encoding="utf-8")
    assert row["finished"] == 1
    assert plan_count == 1
    report = console.run(row["workflow_id"], row["id"])
    assert report["status"] == "succeeded"
    assert step_marker.read_text(encoding="utf-8").splitlines() == ["step-executed"]


def test_workflow_restart_reclaims_interrupted_step_after_process_exit(tmp_path):
    database = tmp_path / "workflow.sqlite"
    marker = tmp_path / "step-attempts"
    script = r"""
import os
import sqlite3
import sys
from pathlib import Path
from uuid import uuid4

from agent_engineering.console_workflows import WorkflowConsole

database, marker = map(Path, sys.argv[1:])

def lookup(agent_id, version):
    return {"id": agent_id, "version": version, "name": "Recovery Agent"}

def execute(agent, goal, dependencies):
    if not marker.exists():
        with marker.open("a", encoding="utf-8") as stream:
            stream.write("started\n")
        with sqlite3.connect(database) as db:
            db.execute("UPDATE task_leases SET expires_at = 0")
        # Simulate abrupt process death while the task is RUNNING.
        os._exit(77)
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("completed\n")
    return "recovered after interrupted step"

console = WorkflowConsole(database, lookup, execute)
agent_id = uuid4().hex
workflow = console.save({
    "name": "Recover interrupted step",
    "steps": [{
        "id": "step1",
        "title": "Resume expired task lease",
        "agent_id": agent_id,
        "agent_version": 1,
        "dependencies": [],
    }],
})
console.submit(workflow["id"], {
    "goal": "Recover the running step",
    "run_id": uuid4().hex,
    "version": 1,
})
assert console.resume_next()
"""
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "agent_python" / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database), str(marker)],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert completed.returncode == 77, completed.stderr
    assert marker.read_text(encoding="utf-8").splitlines() == ["started"]

    def lookup(agent_id, version):
        return {"id": agent_id, "version": version, "name": "Recovery Agent"}

    def execute(agent, goal, dependencies):
        with marker.open("a", encoding="utf-8") as stream:
            stream.write("completed\n")
        return "recovered after interrupted step"

    console = WorkflowConsole(database, lookup, execute)
    assert console.resume_next()
    assert not console.resume_next()
    with closing(console._connect()) as db:
        row = db.execute(
            "SELECT id, workflow_id, finished FROM workflow_runs"
        ).fetchone()
    assert row["finished"] == 1
    report = console.run(row["workflow_id"], row["id"])
    assert report["status"] == "succeeded"
    assert report["steps"][0]["output"] == "recovered after interrupted step"
    # An interrupted external call may be retried; durable publication is once.
    assert marker.read_text(encoding="utf-8").splitlines() == ["started", "completed"]


def test_workflow_restart_before_execution_plan_creation(tmp_path):
    database = tmp_path / "workflow.sqlite"
    marker = tmp_path / "step-calls"
    script = r"""
import os
import sys
from pathlib import Path
from uuid import uuid4

from agent_engineering.console_workflows import WorkflowConsole

database, marker = map(Path, sys.argv[1:])

def lookup(agent_id, version):
    return {"id": agent_id, "version": version, "name": "Recovery Agent"}

def execute(agent, goal, dependencies):
    with marker.open("a", encoding="utf-8") as stream:
        stream.write("step-executed\n")
    return "recovered before plan creation"

console = WorkflowConsole(database, lookup, execute)
agent_id = uuid4().hex
workflow = console.save({
    "name": "Recover before plan creation",
    "steps": [{
        "id": "step1",
        "title": "Create plan after restart",
        "agent_id": agent_id,
        "agent_version": 1,
        "dependencies": [],
    }],
})
console.submit(workflow["id"], {
    "goal": "Recover before execution registration",
    "run_id": uuid4().hex,
    "version": 1,
})

def crash_before_plan(run_id, goal, steps):
    os._exit(78)

WorkflowConsole._plan = staticmethod(crash_before_plan)
assert console.resume_next()
"""
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "agent_python" / "src")
    env["PYTHONPATH"] = source + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        [sys.executable, "-c", script, str(database), str(marker)],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    assert completed.returncode == 78, completed.stderr
    assert not marker.exists()

    def lookup(agent_id, version):
        return {"id": agent_id, "version": version, "name": "Recovery Agent"}

    def execute(agent, goal, dependencies):
        with marker.open("a", encoding="utf-8") as stream:
            stream.write("step-executed\n")
        return "recovered before plan creation"

    console = WorkflowConsole(database, lookup, execute)
    assert console.resume_next()
    with closing(console._connect()) as db:
        row = db.execute(
            "SELECT id, workflow_id, finished FROM workflow_runs"
        ).fetchone()
        plan_count = db.execute("SELECT COUNT(*) FROM task_plans").fetchone()[0]
    assert row["finished"] == 1
    assert plan_count == 1
    report = console.run(row["workflow_id"], row["id"])
    assert report["status"] == "succeeded"
    assert marker.read_text(encoding="utf-8").splitlines() == ["step-executed"]
