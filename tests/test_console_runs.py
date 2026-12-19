from __future__ import annotations

import re
import threading
from urllib.request import urlopen

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.models import Message


class RunsProvider:
    def complete(self, messages, tools=()):
        return Message(role="assistant", content="ok")


def test_unified_runs_page_is_served_and_uses_existing_history_apis(tmp_path):
    console = AgentConsole(tmp_path, RunsProvider, profile="test")
    with ConsoleServer(0, console) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            address = f"http://127.0.0.1:{server.server_port}"
            with urlopen(address + "/runs", timeout=5) as response:
                page = response.read().decode("utf-8")
                assert response.status == 200
                assert response.headers.get_content_type() == "text/html"
            assert "Unified Run History" in page
            assert 'href="/"' in page
            assert 'href="/workflows"' in page
            assert 'href="/knowledge"' in page
            assert 'fetch(path)' in page
            assert 'api("/api/agents")' in page
            assert 'api("/api/workflows")' in page
            assert re.search(r'"/api/agents/"\s*\+\s*item\.agent_id\s*\+\s*"/runs/"'
                             r'\s*\+\s*item\.id', page)
            assert re.search(r'"/api/workflows/"\s*\+\s*item\.workflow_id\s*\+\s*"/runs/"'
                             r'\s*\+\s*item\.id', page)
            assert "__CONSOLE_TOKEN__" not in page
            assert "nonce=" in page
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_all_product_consoles_link_to_unified_runs_page():
    from importlib.resources import files

    package = files("agent_engineering")
    for name in (
        "agent_console.html",
        "workflow_console.html",
        "knowledge_console.html",
    ):
        page = package.joinpath(name).read_text("utf-8")
        assert 'href="/runs"' in page


def test_unified_runs_page_exposes_workflow_trace_inspection_safely():
    from importlib.resources import files

    page = files("agent_engineering").joinpath("runs_console.html").read_text("utf-8")
    assert 'id="trace"' in page
    assert 'api("/api/traces/"+detail.execution_id)' in page
    assert "metadata.textContent" in page
    assert "metadata.innerHTML" not in page


def test_coding_history_http_api_is_read_only_and_repository_scoped(tmp_path, monkeypatch):
    import json
    import re
    import threading
    from datetime import UTC, datetime
    from urllib.request import Request, urlopen
    from uuid import uuid4

    from agent_engineering.coding_plan import CodingTaskRequest
    from agent_engineering.coding_run_store import SQLiteCodingRunStore
    from agent_engineering.durable_coding import CodingRunRecord, CodingRunStatus

    database = tmp_path / "durable-coding.sqlite"
    now = datetime.now(UTC)
    store = SQLiteCodingRunStore(database)
    run_id = uuid4().hex
    store.create_run(CodingRunRecord(
        run_id, "owner/repository",
        CodingTaskRequest("owner/repository", "private goal", "private context"),
        None, None, CodingRunStatus.QUEUED, "queued", 0, now, now,
    ))
    monkeypatch.setenv("AEP_CODING_RUN_DATABASE", str(database))
    monkeypatch.setenv("AEP_CODING_REPOSITORY_ID", "owner/repository")
    console = AgentConsole(tmp_path / "console", RunsProvider, profile="test")
    with ConsoleServer(0, console) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            address = f"http://127.0.0.1:{server.server_port}"
            with urlopen(address + "/", timeout=5) as response:
                page = response.read().decode()
            token = re.search(r'<script nonce="([a-f0-9]{64})">', page)[1]

            def get(path):
                request = Request(address + path, headers={"X-Console-Token": token})
                with urlopen(request, timeout=5) as response:
                    return response.status, json.load(response)

            status, listing = get("/api/coding-runs")
            assert status == 200 and listing["enabled"] is True
            assert [item["id"] for item in listing["runs"]] == [run_id]
            status, detail = get("/api/coding-runs/" + run_id)
            assert status == 200
            assert detail["status"] == "queued"
            assert detail["report"] is None
            assert "private" not in json.dumps(detail)
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_runs_page_renders_structured_coding_delivery_report():
    from importlib.resources import files

    page = files("agent_engineering").joinpath("runs_console.html").read_text("utf-8")
    for text in (
        "Delivery report", "Changed files", "Validation evidence", "Bounded repair",
        "Reviewed patch evidence", "Plan fingerprint", "Base SHA",
    ):
        assert text in page


def test_runs_page_exposes_human_delivery_review_controls():
    from importlib.resources import files

    page = files("agent_engineering").joinpath("runs_console.html").read_text("utf-8")
    assert "renderHumanReview" in page
    assert "Accept delivery" in page
    assert "Reject delivery" in page
    assert "Request rework" in page
    assert '"/api/coding-runs/"+encodeURIComponent(item.id)+"/review"' in page


def test_coding_human_review_http_route_is_token_protected_and_validated(tmp_path):
    import json
    import re
    import threading
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    class FakeCodingTasks:
        def list(self):
            return {"enabled": True, "runs": []}

        def human_review(self, run_id, *, decision, comment=""):
            from agent_engineering.coding_host import CodingHostConflict

            if decision == "rejected":
                raise CodingHostConflict("a different human disposition is already recorded")
            return {"run_id": run_id, "decision": decision, "comment": comment}

    console = AgentConsole(tmp_path, RunsProvider, profile="test")
    console.coding_tasks = FakeCodingTasks()
    with ConsoleServer(0, console) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            address = f"http://127.0.0.1:{server.server_port}"
            with urlopen(address + "/runs", timeout=5) as response:
                page = response.read().decode()
            token = re.search(r'<script nonce="([a-f0-9]{64})">', page)[1]
            body = json.dumps({"decision": "accepted", "comment": "Looks good."}).encode()
            request = Request(
                address + "/api/coding-runs/run-1/review", data=body,
                headers={"Content-Type": "application/json"}, method="POST",
            )
            try:
                urlopen(request, timeout=5)
                raise AssertionError("missing console token must be rejected")
            except HTTPError as error:
                assert error.code == 403
            request = Request(
                address + "/api/coding-runs/run-1/review", data=body,
                headers={"Content-Type": "application/json", "X-Console-Token": token},
                method="POST",
            )
            with urlopen(request, timeout=5) as response:
                assert response.status == 200
                assert json.load(response) == {
                    "run_id": "run-1", "decision": "accepted", "comment": "Looks good.",
                }
            invalid = json.dumps({"decision": "ship_it"}).encode()
            request = Request(
                address + "/api/coding-runs/run-1/review", data=invalid,
                headers={"Content-Type": "application/json", "X-Console-Token": token},
                method="POST",
            )
            try:
                urlopen(request, timeout=5)
                raise AssertionError("invalid decision must be rejected")
            except HTTPError as error:
                assert error.code == 400
            conflict = json.dumps({"decision": "rejected"}).encode()
            request = Request(
                address + "/api/coding-runs/run-1/review", data=conflict,
                headers={"Content-Type": "application/json", "X-Console-Token": token},
                method="POST",
            )
            try:
                urlopen(request, timeout=5)
                raise AssertionError("conflicting disposition must return conflict")
            except HTTPError as error:
                assert error.code == 409
        finally:
            server.shutdown()
            thread.join(timeout=5)
