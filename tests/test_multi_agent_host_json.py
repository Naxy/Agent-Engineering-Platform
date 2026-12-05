from __future__ import annotations

import asyncio
import json
from io import BytesIO

from agent_engineering import (
    MultiAgentCoordinator,
    MultiAgentHostJsonAdapter,
    MultiAgentHostPrincipal,
    SQLiteTaskExecutionStore,
)


class _Role:
    def execute(self, task, dependencies):
        if task.task_id == "review":
            return "reviewed: " + dependencies["research"]
        return "evidence"


def _request(method, params, *, request_id="req-1"):
    return json.dumps({
        "version": 1, "id": request_id, "method": method, "params": params,
    }).encode("utf-8")


def _plan():
    return {
        "plan_id": "source-plan",
        "goal": "Research and review",
        "tasks": [
            {
                "task_id": "research",
                "title": "Research",
                "description": "Collect evidence",
            },
            {
                "task_id": "review",
                "title": "Review",
                "description": "Review the committed evidence",
                "dependencies": ["research"],
            },
        ],
    }


def _harness(tmp_path):
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(tmp_path / "multi-agent.sqlite"),
        {"researcher": _Role(), "reviewer": _Role()},
        owner_id="host-worker",
    )
    adapter = MultiAgentHostJsonAdapter(coordinator)
    principal = MultiAgentHostPrincipal(
        "service-user",
        frozenset({"submit", "resume", "status", "report"}),
        frozenset({"researcher", "reviewer"}),
    )
    return coordinator, adapter, principal


def test_multi_agent_json_host_flow_and_server_owned_role_authorization(tmp_path):
    coordinator, adapter, principal = _harness(tmp_path)

    async def exercise():
        forbidden = MultiAgentHostPrincipal(
            "reader", frozenset({"submit", "status", "report"}), frozenset({"researcher"}),
        )
        denied = json.loads(await adapter.handle(_request("submit", {
            "plan": _plan(),
            "assignments": [
                {"task_id": "research", "role": "reviewer"},
                {"task_id": "review", "role": "reviewer"},
            ],
        }), forbidden))
        assert denied["error"] == "forbidden"

        submitted = json.loads(await adapter.handle(_request("submit", {
            "plan": _plan(),
            "assignments": [
                {"task_id": "research", "role": "researcher"},
                {"task_id": "review", "role": "reviewer"},
            ],
        }), principal))
        execution_id = submitted["result"]["execution_id"]
        assert submitted["result"]["status"] == "submitted"

        status = json.loads(await adapter.handle(
            _request("status", {"execution_id": execution_id}), principal,
        ))
        assert status["result"]["ready"] == 1
        assert status["result"]["waiting"] == 1

        report = json.loads(await adapter.handle(
            _request("report", {"execution_id": execution_id}), principal,
        ))
        assert report["result"]["status"] == "in_progress"
        assert report["result"]["tasks"][0]["result"] is None

        completed = json.loads(await adapter.handle(
            _request("resume", {"execution_id": execution_id}), principal,
        ))
        assert completed["result"]["status"] == "succeeded"
        assert completed["result"]["tasks"][1]["result"] == "reviewed: evidence"

        reopened = MultiAgentCoordinator(
            SQLiteTaskExecutionStore(tmp_path / "multi-agent.sqlite"),
            {"researcher": _Role(), "reviewer": _Role()},
            owner_id="replacement-worker",
        )
        assert reopened.load_report(execution_id).status == "succeeded"

    asyncio.run(exercise())


def test_multi_agent_json_host_rejects_spoofed_fields_duplicate_keys_and_bad_plans(tmp_path):
    _, adapter, principal = _harness(tmp_path)

    async def exercise():
        spoofed = json.loads(await adapter.handle(_request("submit", {
            "plan": _plan(),
            "assignments": [
                {"task_id": "research", "role": "researcher", "approved_by": "admin"},
                {"task_id": "review", "role": "reviewer"},
            ],
        }), principal))
        assert spoofed["error"] == "invalid_params"

        invalid_plan = _plan()
        invalid_plan["tasks"][0]["status"] = "completed"
        invalid = json.loads(await adapter.handle(_request("submit", {
            "plan": invalid_plan,
            "assignments": [
                {"task_id": "research", "role": "researcher"},
                {"task_id": "review", "role": "reviewer"},
            ],
        }), principal))
        assert invalid["error"] == "invalid_params"

        duplicate = b'{"version":1,"id":"x","method":"status","method":"resume","params":{}}'
        assert json.loads(await adapter.handle(duplicate, principal))["error"] == "invalid_request"

        unknown = json.loads(await adapter.handle(_request("delete", {}), principal))
        assert unknown["error"] == "unknown_method"

        denied = json.loads(await adapter.handle(
            _request("resume", {"execution_id": "missing"}),
            MultiAgentHostPrincipal("reader", frozenset({"status"}), frozenset()),
        ))
        assert denied["error"] == "forbidden"

    asyncio.run(exercise())


def test_multi_agent_json_lines_closes_after_oversized_frame(tmp_path):
    _, adapter, principal = _harness(tmp_path)
    source = BytesIO(
        _request("status", {"execution_id": "missing"})
        + b"\n"
        + b" " * (160 * 1024 + 10)
        + b"\n"
        + _request("status", {"execution_id": "never-read"})
        + b"\n"
    )
    output = BytesIO()
    asyncio.run(adapter.serve_json_lines(source, output, principal))
    responses = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [item["error"] for item in responses] == ["not_found", "request_too_large"]
