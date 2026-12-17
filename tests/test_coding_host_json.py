from __future__ import annotations

import asyncio
import json
from io import BytesIO

from test_coding_agent import make_harness

from agent_engineering import CodingHostJsonAdapter, CodingHostPrincipal, CodingHostService


def _message(method, **params):
    return json.dumps({"version": 1, "id": "request", "method": method, "params": params}).encode()


def test_json_host_flow_enforces_permissions_and_uses_host_identity(tmp_path):
    _, proposal, _, _, generator, agent = make_harness(tmp_path)
    service = CodingHostService(
        tmp_path / "host.sqlite", agent, repository_id="repo-1", owner_id="worker",
    )
    adapter = CodingHostJsonAdapter(service)
    reader = CodingHostPrincipal("reader", frozenset({"status"}))
    operator = CodingHostPrincipal(
        "trusted-operator",
        frozenset({"submit", "approve", "status", "proposal", "report", "human_review"}),
    )

    async def call(method, principal=operator, **params):
        return json.loads(await adapter.handle(_message(method, run_id="run", **params), principal))

    async def exercise():
        assert (await call("status", reader))["error"] == "not_found"
        assert (await call("submit", reader, goal=proposal.request.goal))["error"] == "forbidden"
        planned = (await call("submit", goal=proposal.request.goal))["result"]
        assert (await call("proposal"))["result"] == planned
        assert (await call("status", reader))["result"]["status"] == "awaiting_approval"
        assert (await call("report", reader))["error"] == "forbidden"
        assert (await call("human_review", reader, decision="accepted"))["error"] == "forbidden"
        assert (await call("approve", expected_fingerprint="stale"))["error"] == "conflict"
        assert (await call(
            "approve", expected_fingerprint=planned["fingerprint"], approved_by="spoofed"
        ))["error"] == "invalid_params"
        assert await service.dispatcher.run_once() is None
        decision = dict(
            expected_fingerprint=planned["fingerprint"], write_scopes=planned["write_scopes"],
            validation_profiles=planned["validation_profiles"],
        )
        assert (await call("approve", **decision))["result"]["queue_status"] == "pending"
        assert service.dispatcher.store.load_run("run").approval.approved_by == operator.actor
        assert (await service.dispatcher.run_once()).task.status.value == "completed"
        assert (await call("report"))["result"]["status"] == "succeeded"
        disposition = await call(
            "human_review", decision="accepted", comment="Reviewed by operator.",
        )
        assert disposition["result"]["actor"] == operator.actor
        assert disposition["result"]["decision"] == "accepted"
        assert (await call("status"))["result"]["status"] == "accepted"
        assert (await call("report"))["result"]["human_review"] == disposition["result"]
        assert (await call("approve", **decision))["result"]["queue_status"] == "completed"
        assert len(generator.calls) == 1

    asyncio.run(exercise())


def test_json_lines_rejects_bad_frames_and_does_not_dispatch_after_oversize(tmp_path):
    _, _, _, _, _, agent = make_harness(tmp_path)
    adapter = CodingHostJsonAdapter(CodingHostService(
        tmp_path / "host.sqlite", agent, repository_id="repo-1", owner_id="worker",
    ))
    principal = CodingHostPrincipal("reader", frozenset({"status"}))
    output = BytesIO()
    source = BytesIO(b"\n".join([
        b'{"version":1,"version":1,"id":"a","method":"status","params":{}}',
        _message("status", run_id=True),
        _message("status", run_id="missing"),
        b" " * (64 * 1024 + 10),
        _message("status", run_id="never-dispatched"),
    ]))
    asyncio.run(adapter.serve_json_lines(source, output, principal))
    assert [json.loads(line)["error"] for line in output.getvalue().splitlines()] == [
        "invalid_request", "invalid_params", "not_found", "request_too_large",
    ]
