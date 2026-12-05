from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("decision", [None, "decline", "approve"])
def test_durable_coding_demo_runs_offline_in_isolated_workspace(tmp_path, decision):
    repo = Path(__file__).resolve().parents[1]
    demo = repo / "examples" / "durable_coding_end_to_end.py"
    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR") if key in os.environ}
    env.update(
        PYTHONPATH=str(repo / "agent_python" / "src"),
        TMPDIR=str(tmp_path),
        TEMP=str(tmp_path),
        TMP=str(tmp_path),
    )
    args = [sys.executable, str(demo)]
    if decision is not None:
        args.append("--review")
    completed = subprocess.run(
        args, cwd=tmp_path, env=env, capture_output=True, encoding="utf-8",
        input=f"{decision}\n" if decision is not None else "", timeout=30, check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    events = [json.loads(line) for line in completed.stdout.splitlines()]
    proposal = events[0]
    assert proposal["event"] == "proposal"
    assert proposal["write_scopes"] == {"punctuate": ["src/greeting.py"]}
    assert proposal["plan"]["tasks"][1]["dependencies"] == ["inspect"]
    assert events[1] == {"event": "approval_required", "workspace_changed": False}
    if decision == "approve":
        assert [event["event"] for event in events[2:]] == ["submitted", "report"]
        report = events[-1]["report"]
        assert report["status"] == "succeeded"
        assert report["plan_fingerprint"] == proposal["fingerprint"]
        assert report["changed_paths"] == ["src/greeting.py"]
        assert [outcome["status"] for outcome in report["task_outcomes"]] == [
            "completed", "completed",
        ]
        assert report["validation_results"][0]["profile_name"] == "check-greeting"
        assert report["validation_results"][0]["status"] == "passed"
        assert '+    return f"Hello, {name}!"\n' in report["review"]["patches"][0]["diff"]
        assert report["git_operations_performed"] is False
    elif decision == "decline":
        assert events[2:] == [{"event": "approval_declined"}]
    else:
        assert len(events) == 2
    assert list(tmp_path.iterdir()) == []
