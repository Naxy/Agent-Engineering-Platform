from __future__ import annotations

import runpy
from pathlib import Path


def test_observability_demo_runs_without_external_services(capsys) -> None:
    repository_root = Path(__file__).resolve().parents[1]
    module = runpy.run_path(
        str(repository_root / "examples" / "observability_end_to_end.py")
    )

    module["main"]()
    output = capsys.readouterr().out

    assert "Agent execution" in output
    assert "Task execution" in output
    assert "Trace summary" in output
    assert "Metrics summary" in output
    assert "Demo complete" in output
    assert '"name": "agent.run"' in output
    assert '"name": "tool.format_greeting"' in output
    assert '"name": "task.execute"' in output
