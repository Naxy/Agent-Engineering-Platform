from __future__ import annotations

import asyncio
import json
from dataclasses import replace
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
        assert reopened.load_report(execution_id, scope=principal.execution_scope).status == (
            "succeeded"
        )
        assert reopened.load_report(execution_id) is None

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


def test_shared_store_enforces_immutable_tenant_and_role_scope(tmp_path):
    coordinator, adapter, principal = _harness(tmp_path)
    tenant_a = replace(principal, tenant_id="tenant-a")
    tenant_b = replace(principal, tenant_id="tenant-b")
    peer = replace(tenant_b, actor="tenant-b-peer")
    restricted = replace(peer, allowed_roles=frozenset({"researcher"}))
    other_namespace = replace(principal, tenant_id=principal.actor)
    params = {"plan": _plan(), "assignments": [
        {"task_id": "research", "role": "researcher"},
        {"task_id": "review", "role": "reviewer"},
    ]}

    async def call(method, payload, principal):
        return json.loads(await adapter.handle(_request(method, payload), principal))

    async def exercise():
        submissions = await asyncio.gather(*(
            call("submit", params, actor) for actor in (tenant_a, tenant_b, tenant_b, principal)
        ))
        ids = [item["result"]["execution_id"] for item in submissions]
        assert ids[1] == ids[2]
        assert len(set(ids)) == 3
        execution = {"execution_id": ids[1]}
        probes = [
            call(method, execution, actor)
            for method in ("status", "resume", "report")
            for actor in (tenant_a, restricted)
        ]
        assert all(item["error"] == "not_found" for item in await asyncio.gather(*probes))
        assert (await call("report", {"execution_id": "forged"}, peer))["error"] == "not_found"
        assert (await call("status", {"execution_id": ids[3]}, other_namespace))[
            "error"
        ] == "not_found"
        assert (await call("status", execution, peer))["result"]["ready"] == 1
        assert (await call("resume", execution, peer))["result"]["status"] == "succeeded"
        await call("submit", params, tenant_a)
        assert (await call("report", execution, peer))["result"]["status"] == "succeeded"

    asyncio.run(exercise())

    from agent_engineering import TaskAssignment
    from agent_engineering.multi_agent_host_json import _task_plan

    legacy_id = coordinator.submit(
        _task_plan(_plan()),
        (TaskAssignment("research", "researcher"), TaskAssignment("review", "reviewer")),
    )
    assert coordinator.load_report(legacy_id) is not None
    for method in ("status", "resume", "report"):
        assert asyncio.run(call(method, {"execution_id": legacy_id}, tenant_a))[
            "error"
        ] == "not_found"


def test_host_json_caller_cannot_supply_or_override_role_result_contracts(tmp_path):
    _, adapter, principal = _harness(tmp_path)

    async def exercise():
        return json.loads(await adapter.handle(_request("submit", {
            "plan": _plan(),
            "assignments": [
                {"task_id": "research", "role": "researcher"},
                {"task_id": "review", "role": "reviewer"},
            ],
            "contracts": {"researcher": {
                "name": "caller-controlled", "version": 99,
            }},
        }), principal))

    response = asyncio.run(exercise())
    assert response["error"] == "invalid_params"
