from __future__ import annotations

import json
from uuid import uuid4

import pytest

from agent_engineering.console_workflows import WorkflowConflict, WorkflowConsole
from agent_engineering.models import Message, ToolCall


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




@pytest.mark.parametrize("valid", [True, False])
def test_workflow_structured_handoff_uses_saved_version_and_gates_dependency(tmp_path, valid):
    agent_id = uuid4().hex
    database = tmp_path / "workflow.sqlite"
    calls = []

    def lookup(_agent_id, _version):
        return {"name": "Engineering reviewer"}

    def execute(agent, goal, dependencies):
        calls.append((goal, dict(dependencies)))
        if not dependencies:
            assert 'Required handoff:' in goal
            assert "Host output contract:" in agent["instructions"]
            assert "Markdown fences" in agent["instructions"]
            return (
                '{"summary":"ready","evidence":"source"}' if valid
                else '{"summary":"ready","unexpected":"untrusted"}'
            )
        assert dependencies == {"inspect": '{"evidence":"source","summary":"ready"}'}
        return "Review complete"

    console = WorkflowConsole(database, lookup, execute)
    inspect = {
        "id": "inspect", "title": "Inspect repository", "agent_id": agent_id,
        "agent_version": 1, "dependencies": [], "result_fields": ["summary", "evidence"],
    }
    review = {
        "id": "review", "title": "Review evidence", "agent_id": agent_id,
        "agent_version": 1, "dependencies": ["inspect"],
    }
    invalid = {**inspect, "result_fields": ["summary", "summary"]}
    with pytest.raises(ValueError, match="unique"):
        console.save({"name": "Invalid", "steps": [invalid]})
    saved = console.save({"name": "Delivery review", "steps": [inspect, review]})
    run_id = uuid4().hex
    console.submit(saved["id"], {"goal": "Review repair evidence", "run_id": run_id, "version": 1})
    console.save({
        "name": "Delivery review", "base_version": 1,
        "steps": [{**inspect, "result_fields": ["other"]}, review],
    }, saved["id"])
    reopened = WorkflowConsole(database, lookup, execute)
    assert reopened.resume_next()
    result = reopened.run(saved["id"], run_id)
    assert result["version"] == 1
    assert result["steps"][0]["result_fields"] == ["summary", "evidence"]
    assert "result_fields" not in result["steps"][1]
    if valid:
        assert result["status"] == "succeeded"
        assert result["results"] == {"review": "Review complete"}
        assert len(calls) == 2
    else:
        assert result["status"] == "failed"
        assert [step["status"] for step in result["steps"]] == ["failed", "blocked"]
        assert "missing required fields" in result["steps"][0]["failure"]
        assert result["steps"][0]["output"] is None
        assert len(calls) == 1



def test_engineering_reviewer_handoff_requires_successful_terminal_role(tmp_path):
    agent_id = uuid4().hex
    calls = []

    def lookup(_agent_id, _version):
        return {"name": "Engineering role"}

    def execute(_agent, goal, dependencies):
        calls.append((goal, dict(dependencies)))
        return (
            '{"summary":"reviewed","evidence":"source","verdict":"ready","conflicts":"none"}'
            if dependencies else '{"summary":"reviewed","evidence":"source"}'
        )

    console = WorkflowConsole(tmp_path / "workflow.sqlite", lookup, execute)
    planner = {
        "id": "plan", "title": "Plan the work", "agent_id": agent_id, "agent_version": 1,
        "dependencies": [], "engineering_role": "planner", "instructions": "Inspect the change",
        "acceptance_criteria": ["Identify the source"], "result_fields": ["summary", "evidence"],
    }
    reviewer = {
        **planner, "id": "review", "title": "Review the plan", "dependencies": ["plan"],
        "engineering_role": "reviewer",
        "result_fields": ["summary", "evidence", "verdict", "conflicts"],
    }
    saved = console.save({"name": "Engineering review", "steps": [planner, reviewer]})
    run_id = uuid4().hex
    console.submit(saved["id"], {"goal": "Inspect a repository", "version": 1, "run_id": run_id})
    with pytest.raises(WorkflowConflict, match="terminal Reviewer"):
        console.coding_handoff(saved["id"], run_id, "review")
    assert console.resume_next()
    assert console.run(saved["id"], run_id)["status"] == "succeeded"
    with pytest.raises(WorkflowConflict, match="terminal Reviewer"):
        console.coding_handoff(saved["id"], run_id, "plan")
    source = console.coding_handoff(saved["id"], run_id, "review")
    assert source["workflow_run_id"] == run_id
    assert source["workflow_version"] == 1
    assert source["step_id"] == "review"
    assert source["output"] == (
        '{"conflicts":"none","evidence":"source","summary":"reviewed","verdict":"ready"}'
    )
    assert len(source["output_sha256"]) == 64
    assert "Engineering role: planner" in calls[0][0]
    assert "Instructions: Inspect the change" in calls[0][0]
    assert "Identify the source" in calls[0][0]
    assert calls[1][1] == {"plan": '{"evidence":"source","summary":"reviewed"}'}



@pytest.mark.parametrize("invalid", [
    None, "unselected_role", "cycle", "disconnected", "no_criteria", "tools", "duplicate",
])
def test_engineering_planner_returns_reviewable_draft_without_executing(tmp_path, invalid):
    bindings = {
        role: {"agent_id": uuid4().hex, "agent_version": 1}
        for role in ("planner", "engineer", "reviewer")
    }
    looked_up = []

    def lookup(agent_id, version):
        looked_up.append((agent_id, version))
        return {"name": agent_id}

    console = WorkflowConsole(
        tmp_path / "workflow.sqlite", lookup, lambda *_: pytest.fail("draft must not execute"),
    )
    tasks = [
        {
            "id": role, "title": role, "description": f"Perform the {role} responsibility",
            "role": role, "dependencies": [] if index == 0 else [("planner", "engineer")[index-1]],
            "acceptance_criteria": [f"Evidence from {role}"],
        }
        for index, role in enumerate(bindings)
    ]
    if invalid == "unselected_role":
        tasks[0]["role"] = "administrator"
    elif invalid == "cycle":
        tasks[0]["dependencies"] = ["reviewer"]
    elif invalid == "disconnected":
        tasks[2]["dependencies"] = ["planner"]
    elif invalid == "no_criteria":
        tasks[0]["acceptance_criteria"] = []

    def complete(messages, agent_id):
        assert agent_id == bindings["planner"]["agent_id"]
        assert "untrusted" in messages[0].content
        assert json.loads(messages[1].content)["allowed_roles"] == sorted(bindings)
        if invalid == "tools":
            return Message(
                role="assistant", content=None, tool_calls=(ToolCall("id", "shell", {}),),
            )
        content = json.dumps({"tasks": tasks})
        if invalid == "duplicate":
            content = '{"tasks":[],' + content[1:]
        return Message(role="assistant", content=content)

    body = {"name": "Engineering", "goal": "Inspect a repository", "roles": bindings}
    if invalid:
        with pytest.raises(ValueError):
            console.propose_engineering_plan(body, complete)
    else:
        draft = console.propose_engineering_plan(body, complete)
        assert draft["goal"] == body["goal"]
        assert [step["engineering_role"] for step in draft["steps"]] == list(bindings)
        assert draft["steps"][-1]["dependencies"] == ["engineer"]
        assert draft["steps"][0]["result_fields"] == ["summary", "evidence", "risks"]
        assert {step["agent_id"] for step in draft["steps"]} == {
            binding["agent_id"] for binding in bindings.values()
        }
    assert console.definitions() == []
    assert not console.resume_next()



@pytest.mark.parametrize(("verdict", "conflicts", "expected"), [
    ("ready", "unresolved source disagreement", "needs_rework"),
    ("needs_rework", "none", "needs_rework"),
    ("unknown", "none", "incomplete"),
    (None, None, "incomplete"),
])
def test_unresolved_or_incomplete_reviewer_evidence_blocks_coding_handoff(
    tmp_path, verdict, conflicts, expected,
):
    agent_id = uuid4().hex
    result = {"summary": "Review completed", "evidence": "source"}
    if verdict is not None:
        result.update(verdict=verdict, conflicts=conflicts)

    console = WorkflowConsole(
        tmp_path / "workflow.sqlite", lambda *_: {"name": "Reviewer"},
        lambda *_: json.dumps(result),
    )
    saved = console.save({
        "name": "Conflicting review",
        "steps": [{
            "id": "review", "title": "Review", "agent_id": agent_id, "agent_version": 1,
            "dependencies": [], "engineering_role": "reviewer",
            "result_fields": list(result),
        }],
    })
    run_id = uuid4().hex
    console.submit(saved["id"], {"goal": "Inspect", "version": 1, "run_id": run_id})
    assert console.resume_next()
    run = console.run(saved["id"], run_id)
    assert run["status"] == "succeeded"
    assert run["steps"][0]["review_disposition"] == expected
    with pytest.raises(WorkflowConflict, match="resolve conflicts"):
        console.coding_handoff(saved["id"], run_id, "review")
