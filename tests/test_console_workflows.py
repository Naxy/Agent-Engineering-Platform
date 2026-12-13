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
        if goal == "fail":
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
    assert calls == [("Original", {}), ("Original", {"sum": "sum"})]
    assert not reopened.resume_next()

    failed = {**run, "goal": "fail", "run_id": uuid4().hex}
    reopened.submit(identifier, failed)
    assert reopened.resume_next()
    report = reopened.run(identifier, failed["run_id"])
    assert report["status"] == "failed"
    assert [step["status"] for step in report["steps"]] == ["failed", "blocked"]
    assert len(calls) == 3
    assert [item["status"] for item in reopened.history(identifier)] == ["failed", "succeeded"]
