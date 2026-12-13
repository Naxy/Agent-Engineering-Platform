from __future__ import annotations

from uuid import uuid4

import pytest

from agent_engineering.console_workflows import WorkflowConflict, WorkflowConsole


def test_workflow_versions_restart_and_failure_blocking(tmp_path):
    database = tmp_path / "workflows.sqlite"
    agent_id = uuid4().hex
    definitions = {"name": "Original"}
    calls = []

    def lookup(agent_id, version):
        return dict(definitions)

    def execute(agent, goal, dependencies):
        calls.append((agent["name"], dict(dependencies)))
        if "Workflow goal:\nfail" in goal:
            raise RuntimeError("Step failed")
        return "sum" if not dependencies else f"Reviewed {dependencies['sum']}"

    console = WorkflowConsole(database, lookup, execute)

    def step(name, dependencies):
        return {"id": name, "title": name, "agent_id": agent_id, "agent_version": 1,
                "dependencies": dependencies}

    with pytest.raises(ValueError, match="cycle"):
        console.save({"name": "Invalid", "steps": [step("sum", ["review"]),
                                                   step("review", ["sum"])]})
    workflow = console.save({
        "name": "Report", "steps": [step("sum", []), step("review", ["sum"])],
    })
    identifier = workflow["id"]
    run = {"goal": "calculate", "run_id": uuid4().hex, "version": 1}
    assert console.submit(identifier, run)["status"] == "pending"
    definitions["name"] = "New"
    new = {"base_version": 1, "name": "Report", "steps": [step("sum", [])]}
    assert console.save(new, identifier)["version"] == 2
    with pytest.raises(WorkflowConflict, match="changed"):
        console.save(new, identifier)
    assert console.submit(identifier, run)["status"] == "pending"
    with pytest.raises(WorkflowConflict, match="different input"):
        console.submit(identifier, {**run, "version": 2})

    reopened = WorkflowConsole(database, lookup, execute)
    assert reopened.resume_next()
    finished = reopened.run(identifier, run["run_id"])
    assert finished["version"] == 1
    assert finished["results"] == {"review": "Reviewed sum"}
    assert finished["status"] == "succeeded"
    assert [(span["step_id"], span["status"]) for span in finished["trace"]] == [
        ("sum", "ok"), ("review", "ok"),
    ]
    assert all(span["duration_ms"] >= 0 for span in finished["trace"])
    assert WorkflowConsole(database, lookup, execute).run(identifier, run["run_id"]) == finished
    assert calls == [("Original", {}), ("Original", {"sum": "sum"})]
    assert not reopened.resume_next()

    failed = {**run, "goal": "fail", "run_id": uuid4().hex}
    reopened.submit(identifier, failed)
    assert reopened.resume_next()
    report = reopened.run(identifier, failed["run_id"])
    assert report["status"] == "failed"
    assert [step["status"] for step in report["steps"]] == ["failed", "blocked"]
    assert [(span["step_id"], span["status"]) for span in report["trace"]] == [("sum", "error")]
    assert len(calls) == 3
    assert [item["status"] for item in reopened.history(identifier)] == ["failed", "succeeded"]

def test_workflow_passes_each_step_instruction_and_dependency_output(tmp_path):
    agent_id = uuid4().hex
    calls = []

    def lookup(_agent_id, _version):
        return {"name": "Analyst"}

    def execute(_agent, goal, dependencies):
        calls.append((goal, dict(dependencies)))
        return "source rows" if not dependencies else "reconciled totals"

    console = WorkflowConsole(tmp_path / "workflow.sqlite", lookup, execute)
    workflow = console.save({
        "name": "Reconcile",
        "steps": [
            {
                "id": "collect",
                "title": "Collect source rows",
                "agent_id": agent_id,
                "agent_version": 1,
                "dependencies": [],
            },
            {
                "id": "reconcile",
                "title": "Reconcile totals",
                "agent_id": agent_id,
                "agent_version": 1,
                "dependencies": ["collect"],
            },
        ],
    })
    run_id = uuid4().hex
    console.submit(
        workflow["id"],
        {"goal": "Reconcile the monthly order data", "run_id": run_id, "version": 1},
    )

    assert console.resume_next()
    result = console.run(workflow["id"], run_id)

    assert result["status"] == "succeeded"
    assert len(calls) == 2
    assert "Workflow goal:\nReconcile the monthly order data" in calls[0][0]
    assert "Step: Collect source rows" in calls[0][0]
    assert "Instructions: Collect source rows" in calls[0][0]
    assert "Step: Reconcile totals" in calls[1][0]
    assert "Instructions: Reconcile totals" in calls[1][0]
    assert calls[0][0] != calls[1][0]
    assert calls[0][1] == {}
    assert calls[1][1] == {"collect": "source rows"}

