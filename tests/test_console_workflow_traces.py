from __future__ import annotations

import json
import threading
from pathlib import Path
from urllib.request import urlopen
from uuid import uuid4

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.console_workflows import WorkflowConsole
from agent_engineering.tracing import SpanKind, SpanStatus, TraceSpan


def _agent(agent_id: str, version: int) -> dict:
    return {
        "id": agent_id,
        "version": version,
        "name": "Workflow Agent",
        "instructions": "Return the requested result.",
        "tools": [],
    }


def test_workflow_persists_multi_agent_trace_spans(tmp_path: Path) -> None:
    agent_id = uuid4().hex
    workflows = WorkflowConsole(
        tmp_path / "workflows.sqlite",
        lookup=_agent,
        execute_step=lambda definition, goal, dependencies: "completed step",
    )
    saved = workflows.save({
        "name": "Trace demo",
        "steps": [{
            "id": "research",
            "title": "Research",
            "agent_id": agent_id,
            "agent_version": 1,
            "dependencies": [],
        }],
    })
    run_id = uuid4().hex
    workflows.submit(saved["id"], {"goal": "Trace this run", "run_id": run_id, "version": 1})

    assert workflows.resume_next() is True
    run = workflows.run(saved["id"], run_id)
    assert run["status"] == "succeeded"
    execution_id = run["execution_id"]
    spans = workflows.trace_store.get_trace(execution_id)

    assert {span.name for span in spans} >= {
        "multi_agent.execution.resume",
        "multi_agent.task.execute",
    }
    parent = next(span for span in spans if span.name == "multi_agent.execution.resume")
    task = next(span for span in spans if span.name == "multi_agent.task.execute")
    assert task.parent_span_id == parent.span_id
    assert all(span.status is SpanStatus.OK for span in spans)
    assert dict(task.attributes)["task_id"] == "research"


def test_workflow_trace_http_api_returns_redacted_spans(tmp_path: Path) -> None:
    class Provider:
        def complete(self, messages, tools=()):
            raise AssertionError("provider must not be called")

    console = AgentConsole(tmp_path, Provider, profile="test")
    trace_id = "multi-agent:v1:" + "a" * 64
    span = TraceSpan.create(
        trace_id=trace_id,
        name="multi_agent.task.execute",
        kind=SpanKind.TASK,
        status=SpanStatus.OK,
        started_at="2026-12-13T00:00:00+00:00",
        ended_at="2026-12-13T00:00:00.010000+00:00",
        attributes={"task_id": "research", "prompt": "private prompt"},
    )
    console.workflows.trace_store.append(span)

    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(address + "/api/traces/" + trace_id, timeout=5) as response:
                payload = json.load(response)
            assert len(payload) == 1
            assert payload[0]["trace_id"] == trace_id
            assert payload[0]["attributes"]["task_id"] == "research"
            assert payload[0]["attributes"]["prompt"] == "[REDACTED]"
            assert payload[0]["duration_ms"] is not None
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_workflow_console_includes_trace_panel_and_safe_rendering() -> None:
    page = (
        Path(__file__).resolve().parents[1]
        / "agent_python" / "src" / "agent_engineering" / "workflow_console.html"
    ).read_text(encoding="utf-8")
    assert 'id="trace-spans"' in page
    assert '"/api/traces/"' in page
    assert "details.textContent" in page
    assert "details.innerHTML" not in page
