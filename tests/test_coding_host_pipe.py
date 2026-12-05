from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from queue import Queue

import pytest


@pytest.mark.parametrize("through_java", [False, True])
def test_offline_coding_host_over_process_pipes(tmp_path, through_java):
    root = Path(__file__).resolve().parents[1]
    demo = root / "examples" / "durable_coding_end_to_end.py"
    command = [sys.executable, str(demo), "--json-lines"]
    if through_java:
        java = os.environ.get("AEP_JAVA") or shutil.which("java")
        if not java:
            pytest.skip("Java 17+ JDK unavailable")
        command = [java, str(root / "examples" / "java" / "CodingHostPipe.java"), *command]
    env = {
        **os.environ,
        "PYTHONPATH": str(root / "agent_python" / "src"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=tmp_path, env=env, encoding="utf-8",
    ) as process:
        assert process.stdin is not None and process.stdout is not None
        responses: Queue[str] = Queue()

        def read_responses():
            for line in process.stdout:
                responses.put(line)
            responses.put("")

        reader = threading.Thread(target=read_responses, daemon=True)
        reader.start()

        def call(method, **params):
            request = {"version": 1, "id": method, "method": method, "params": params}
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
            line = responses.get(timeout=20)
            assert line, f"bridge closed before replying to {method}"
            response = json.loads(line)
            assert response["id"] == method
            assert "error" not in response, response
            return response["result"]

        try:
            planned = call("submit", run_id="integration", goal="Add an exclamation mark")
            assert call("proposal", run_id="integration") == planned
            pending = call("status", run_id="integration")
            assert pending["status"] == "awaiting_approval"
            assert pending["queue_status"] is None
            assert call("report", run_id="integration") is None
            call(
                "approve", run_id="integration", expected_fingerprint=planned["fingerprint"],
                write_scopes=planned["write_scopes"],
                validation_profiles=planned["validation_profiles"],
            )
            deadline = time.monotonic() + 15
            while (report := call("report", run_id="integration")) is None:
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert report["status"] == "succeeded"
            assert report["changed_paths"] == ["src/greeting.py"]
            assert report["validation_results"][0]["status"] == "passed"
            process.stdin.close()
            assert process.wait(timeout=15) == 0
            reader.join(timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
    assert list(tmp_path.glob("durable-coding-demo-*")) == []
