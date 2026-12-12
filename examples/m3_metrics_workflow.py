"""Run M3 against the platform's real metrics module in a disposable Git clone."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from agent_engineering.coding_workflow import run_workflow
from agent_engineering.models import Message
from agent_engineering.provider import OpenAICompatibleChatClient
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.validation import ValidationProfile

BASE = "29d09e982e7e736648c25b8fad174c5d8e764298"
PATH = "agent_python/src/agent_engineering/metrics.py"
GOAL = (
    "Reject duplicate metric label keys in MetricPoint direct construction, even when values "
    "differ. Preserve label sorting, existing validations and the public API."
)
CHECK = """\
import sys
sys.path.insert(0, "agent_python/src")
from agent_engineering.metrics import MetricKind, MetricPoint

def point(labels):
    return MetricPoint("test", MetricKind.COUNTER, 1, "2026-12-12T00:00:00Z", labels)

for duplicate in (("status", "ok"), ("status", "other")):
    try:
        point((("status", "ok"), duplicate))
    except ValueError:
        pass
    else:
        raise AssertionError(f"duplicate label key must be rejected: {duplicate}")

assert point((("status", "ok"), ("event_type", "done"))).labels == (
    ("event_type", "done"), ("status", "ok")
)
print("Duplicate-key and ordering checks passed")
"""


class ReplayProvider:
    """Deterministic model responses for the pinned metrics task."""

    def __init__(self) -> None:
        self.repair = False

    def complete(self, messages, tools=()) -> Message:
        payload = json.loads(messages[-1].content)
        if "repository_context_untrusted_data" in payload:
            context = json.loads(payload["repository_context_untrusted_data"])
            feedback = context["previous_validation_untrusted_data"]
            if feedback:
                assert "duplicate label key must be rejected" in feedback
            self.repair = bool(feedback)
            response = {"tasks": [{
                "id": "metric-labels",
                "title": "Reject repeated label keys",
                "description": GOAL if not feedback else (
                    "Repair duplicate detection to compare keys even when values differ."
                ),
                "dependencies": [],
                "acceptance_criteria": ["Distinct labels retain their ordering."],
                "write_paths": [PATH],
            }]}
        else:
            snapshot = payload["file_snapshots_untrusted_data"][0]["content"]
            if self.repair:
                old = "            if (key, value) in normalized:"
                new = "            if any(previous_key == key for previous_key, _ in normalized):"
            else:
                old = "            normalized.append((key, value))"
                new = (
                    "            if (key, value) in normalized:\n"
                    '                raise ValueError(f"duplicate metric label: {key}")\n' + old
                )
            assert snapshot.count(old) == 1
            response = {"patches": [{
                "path": PATH, "replacement_content": snapshot.replace(old, new, 1),
            }]}
        return Message(role="assistant", content=json.dumps(response))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory outside the source repository")
    parser.add_argument("--env-file", type=Path, help="Use a live Chat Completions provider")
    args = parser.parse_args()
    output = args.output.resolve()
    source = Path(__file__).resolve().parents[1]
    if output.is_relative_to(source):
        parser.error("output must be outside the source repository")
    output.mkdir(parents=True, exist_ok=False)
    root = output / "checkout"
    subprocess.run(
        ["git", "clone", "--quiet", "--local", "--no-hardlinks", str(source), str(root)],
        check=True,
    )
    subprocess.run(["git", "-C", str(root), "switch", "--quiet", "--detach", BASE], check=True)
    check = output / "check.py"
    check.write_text(CHECK, encoding="utf-8")
    if args.env_file:
        load_dotenv(args.env_file)
        provider = OpenAICompatibleChatClient(timeout=120)
    else:
        provider = ReplayProvider()
    return asyncio.run(run_workflow(
        LocalRepositoryWorkspace(root), output / "run.sqlite", GOAL, (PATH,), (),
        ValidationProfile("metrics-contract", sys.executable, ("-I", str(check))),
        provider,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
