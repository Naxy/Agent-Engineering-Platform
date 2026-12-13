from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

import pytest

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.models import Message


class InstructionProvider:
    def complete(self, messages, tools=()):
        assert not tools
        return Message(role="assistant", content=f"{messages[0].content} / {messages[-1].content}")


def test_http_registry_and_run_survive_restart(tmp_path):
    def run_console():
        return AgentConsole(tmp_path, InstructionProvider, profile="test")

    console = run_console()
    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        token = None

        def request(path, body=None, headers=None):
            request_headers = dict(headers or {})
            if body is not None:
                request_headers["Content-Type"] = "application/json"
                if token is not None:
                    request_headers["X-Console-Token"] = token
            data = json.dumps(body).encode() if body is not None else None
            with urlopen(Request(address + path, data, request_headers), timeout=5) as response:
                if response.headers.get_content_type() == "text/html":
                    return response.status, response.read().decode()
                return response.status, json.load(response)

        try:
            form = {"name": "Reviewer", "instructions": "Review this"}
            with pytest.raises(HTTPError, match="403"):
                request("/api/agents", form)
            with pytest.raises(HTTPError, match="403"):
                request("/api/agents", headers={"Host": "example.invalid"})
            status, page = request("/")
            assert status == 200
            token = re.search(r'<script nonce="([a-f0-9]{64})">', page)[1]
            status, agent = request("/api/agents", form)
            assert status == 201
            with pytest.raises(HTTPError, match="409"):
                request("/api/agents", form)
            _, other = request("/api/agents", {**form, "name": "Writer"})
            assert len(request("/api/agents")[1]) == 2
            path = f"/api/agents/{agent['id']}/runs"
            identifier = uuid4().hex
            body = {"prompt": "one test", "run_id": identifier}
            assert request(path, body) == (202, {"id": identifier, "status": "pending"})
            assert request(path, body) == (202, {"id": identifier, "status": "pending"})
            with pytest.raises(HTTPError, match="409"):
                request(path, {**body, "prompt": "different"})
            with pytest.raises(HTTPError, match="404"):
                request(f"/api/agents/{other['id']}/runs/{identifier}")
            # Start a fresh console and worker against the pending run.
            server.console = run_console()
            stop = threading.Event()
            worker = threading.Thread(target=server.console.run_worker, args=(stop,))
            worker.start()
            try:
                deadline = time.monotonic() + 8
                while True:
                    _, run = request(f"{path}/{identifier}")
                    if run["status"] == "completed":
                        break
                    assert run["status"] != "dead" and time.monotonic() < deadline
                    stop.wait(0.05)
                assert run["attempts"] == 1
                assert run["output"] == "Review this / one test"
            finally:
                stop.set()
                worker.join(timeout=5)
        finally:
            server.shutdown()
            thread.join(timeout=5)

    reopened = run_console()
    assert reopened.status(agent["id"], identifier)["output"] == "Review this / one test"
    with pytest.raises(ValueError, match="different provider"):
        AgentConsole(tmp_path, InstructionProvider, profile="another")



def test_memory_http_api_is_agent_scoped_and_supports_search_and_delete(tmp_path):
    console = AgentConsole(tmp_path, InstructionProvider, profile="test")
    first = console.register("First", "Remember project facts")
    second = console.register("Second", "Separate memory")
    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with urlopen(address + "/") as response:
                page = response.read().decode()
            token = re.search(r'<script nonce="([a-f0-9]{64})">', page)[1]

            def request(path, body=None, method="GET"):
                headers = {"X-Console-Token": token}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode()
                with urlopen(Request(
                    address + path, data=data, headers=headers, method=method,
                ), timeout=5) as response:
                    return response.status, json.load(response)

            first_path = f"/api/agents/{first.id}/memories"
            second_path = f"/api/agents/{second.id}/memories"
            status, saved = request(first_path, {
                "content": "Project delivery is product first", "source": "roadmap",
            }, "POST")
            assert status == 201
            assert request(first_path)[1][0]["id"] == saved["id"]
            assert request(second_path)[1] == []
            status, found = request(first_path + "/search", {"query": "product first"}, "POST")
            assert status == 200 and found[0]["id"] == saved["id"]
            status, deleted = request(first_path + "/" + saved["id"], method="DELETE")
            assert status == 200 and deleted["deleted"] is True
            assert request(first_path + "/search", {"query": "product first"}, "POST")[1] == []
        finally:
            server.shutdown()
            thread.join(timeout=5)

def test_legacy_pending_run_retains_its_version_after_edit(tmp_path):
    agent_id = uuid4().hex
    with closing(sqlite3.connect(tmp_path / "registry.sqlite")) as db, db:
        db.execute(
            "CREATE TABLE definitions (id TEXT PRIMARY KEY, name TEXT UNIQUE, instructions TEXT)"
        )
        db.execute("INSERT INTO definitions VALUES (?, ?, ?)", (agent_id, "Agent", "Original"))

    console = AgentConsole(tmp_path, InstructionProvider, profile="test")
    original, revised, cancelled = (uuid4().hex for _ in range(3))
    console.submit(agent_id, "first", original)
    console.revise(agent_id, base_version="1", name="Edited", instructions="New")
    assert console.submit(agent_id, "first", original)["status"] == "pending"
    console.submit(agent_id, "second", revised)
    console.submit(agent_id, "third", cancelled)
    assert console.cancel(agent_id, cancelled)["status"] == "cancelled"
    assert [(item.version, item.name) for item in console.versions(agent_id)] == [
        (2, "Edited"), (1, "Agent"),
    ]

    stop = threading.Event()
    worker = threading.Thread(target=console.run_worker, args=(stop,))
    worker.start()
    try:
        deadline = time.monotonic() + 8
        while console.status(agent_id, revised)["status"] != "completed":
            assert time.monotonic() < deadline
            stop.wait(0.05)
    finally:
        stop.set()
        worker.join(timeout=5)

    reopened = AgentConsole(tmp_path, InstructionProvider, profile="test")
    assert reopened.status(agent_id, original)["output"] == "Original / first"
    assert reopened.status(agent_id, revised)["output"] == "New / second"
    history = {item["id"]: (item["version"], item["status"])
               for item in reopened.history(agent_id)}
    assert history == {
        original: (1, "completed"), revised: (2, "completed"), cancelled: (2, "cancelled"),
    }

def test_knowledge_base_browser_page_and_authenticated_http_api(tmp_path):
    console = AgentConsole(tmp_path, InstructionProvider, profile="test")
    with ConsoleServer(0, console) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            def request(path, body=None, token=None, method=None):
                headers = {}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode()
                if token:
                    headers["X-Console-Token"] = token
                req = Request(address + path, data, headers, method=method)
                with urlopen(req, timeout=5) as response:
                    if response.headers.get_content_type() == "text/html":
                        return response.status, response.read().decode()
                    return response.status, json.load(response)

            status, page = request("/knowledge")
            assert status == 200
            assert "Agent Knowledge Base" in page
            token = re.search(r'<script nonce="([a-f0-9]{64})">', page)[1]
            with pytest.raises(HTTPError, match="403"):
                request("/api/knowledge", {"title": "Policy", "content": "Travel receipts"})
            status, document = request(
                "/api/knowledge",
                {"title": "Travel policy", "content": "Travel expenses need receipts."},
                token,
            )
            assert status == 201
            assert request("/api/knowledge")[1][0]["id"] == document["id"]
            with pytest.raises(HTTPError, match="403"):
                request("/api/knowledge-search", {"query": "travel receipts"})
            with pytest.raises(HTTPError, match="400"):
                request(
                    "/api/knowledge-search",
                    {"query": "travel receipts", "limit": "5"},
                    token,
                )
            with pytest.raises(HTTPError, match="400"):
                request(
                    "/api/knowledge-search",
                    {"query": "travel receipts", "unexpected": True},
                    token,
                )
            matches = request("/api/knowledge-search", {"query": "travel receipts"}, token)[1]
            assert matches[0]["source_id"] == document["id"]
            status, updated = request(
                "/api/knowledge/" + document["id"],
                {"title": "Updated policy", "content": "Meals need manager approval."}, token,
            )
            assert status == 200
            assert request("/api/knowledge-search", {"query": "travel receipts"}, token)[1] == []
            request("/api/knowledge/" + document["id"], token=token, method="DELETE")
            assert request("/api/knowledge")[1] == []
        finally:
            server.shutdown()
            thread.join(timeout=5)
