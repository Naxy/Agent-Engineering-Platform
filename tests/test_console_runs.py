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
