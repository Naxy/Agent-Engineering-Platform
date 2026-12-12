from __future__ import annotations

import json
import re
import threading
import time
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
