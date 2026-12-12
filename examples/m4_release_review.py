"""Compare a durable multi-role release review with a single-agent review of M3."""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

from agent_engineering import (
    Message,
    ModelRoleAgent,
    MultiAgentCoordinator,
    SQLiteTaskExecutionStore,
    Task,
    TaskAssignment,
    TaskPlan,
)
from agent_engineering.provider import OpenAICompatibleChatClient

_RULES = (
    "Return only a JSON object. Use keys patch, replay_exits, live_exit, accepted as requested "
    "by the task. patch is 'by_key' if the final replay diff rejects duplicate keys regardless "
    "of value, else 'other'. replay_exits is the ordered list of exit codes, live_exit is the "
    "live exit code, and accepted is true only if both deliveries were accepted."
)
_EXPECTED = {"patch": "by_key", "replay_exits": [1, 0], "live_exit": 0, "accepted": True}


class EvidenceProvider:
    """Repeatable local analysis of the release artifacts using the same role interface."""

    def complete(self, messages, tools=()) -> Message:
        payload = json.loads(messages[-1].content)
        if payload["task_id"] == "review":
            findings = [json.loads(item) for item in payload["dependency_results"].values()]
            result = {key: value for finding in findings for key, value in finding.items()}
        else:
            evidence = json.loads(payload["description"])
            result = {}
            if "diff" in evidence:
                result["patch"] = "by_key" if "previous_key == key" in evidence["diff"] else "other"
            result.update({key: evidence[key] for key in _EXPECTED if key in evidence})
        return Message(role="assistant", content=json.dumps(result))


def _inputs(evidence: Path) -> tuple[dict, dict]:
    rows = [json.loads(line) for line in evidence.read_text(encoding="utf-8").splitlines()]
    replay = [row for row in rows if row["event"] == "review" and row["mode"] == "replay"]
    live = [row for row in rows if row["event"] == "review" and row["mode"] == "live"]
    deliveries = {row["mode"]: row["status"] for row in rows if row["event"] == "delivery"}
    return {"diff": replay[-1]["diff"]}, {
        "replay_exits": [row["validation"][-1]["exit_code"] for row in replay],
        "live_exit": live[-1]["validation"][-1]["exit_code"],
        "accepted": deliveries == {"replay": "accepted", "live": "accepted"},
    }


def _score(text: str | None) -> dict[str, bool]:
    try:
        value = json.loads(text or "")
    except json.JSONDecodeError:
        value = {}
    return {
        key: isinstance(value, dict)
        and type(value.get(key)) is type(expected)
        and value.get(key) == expected
        for key, expected in _EXPECTED.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="New SQLite file to retain review evidence")
    parser.add_argument("--env-file", type=Path, help="Use the same live provider for both reviews")
    args = parser.parse_args()
    if args.env_file:
        load_dotenv(args.env_file)
        provider = OpenAICompatibleChatClient(timeout=120)
    else:
        provider = EvidenceProvider()
    evidence = Path(__file__).resolve().parents[1] / "docs" / "m3-execution.jsonl"
    implementation, validation = _inputs(evidence)
    plan = TaskPlan(
        "m4-release-review",
        "Audit the M3 product release's implementation and test evidence.",
        tasks=(
            Task("implementation", "Inspect the patch", json.dumps(implementation)),
            Task("validation", "Inspect the tests and acceptance", json.dumps(validation)),
            Task("review", "Synthesize the release review", "Combine both committed findings.",
                 dependencies=("implementation", "validation")),
        ),
    )
    assignments = (
        TaskAssignment("implementation", "engineer"),
        TaskAssignment("validation", "tester"),
        TaskAssignment("review", "reviewer"),
    )
    agents = {
        "engineer": ModelRoleAgent(provider, f"{_RULES} Return only the patch key."),
        "tester": ModelRoleAgent(provider, f"{_RULES} Return the three keys other than patch."),
        "reviewer": ModelRoleAgent(provider, f"{_RULES} Combine both findings into all four keys."),
    }
    args.database.touch(exist_ok=False)
    store = SQLiteTaskExecutionStore(args.database)
    coordinator = MultiAgentCoordinator(store, agents, owner_id="submitter")
    execution = coordinator.submit(plan, assignments)
    # Reproduce an interrupted claim without waiting for wall-clock lease expiry.
    interrupted = store.claim_task(
        execution, "implementation", "interrupted", 1, now=time.time() - 10,
    )
    if interrupted is None:
        raise RuntimeError("could not seed the interrupted claim")
    before = coordinator.load_status(execution)
    start = time.perf_counter()
    MultiAgentCoordinator(
        SQLiteTaskExecutionStore(args.database), agents, owner_id="replacement",
    ).resume(execution)
    multi_seconds = time.perf_counter() - start
    observer = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(args.database, read_only=True), {}, owner_id="observer",
    )
    report = observer.load_report(execution)
    after = observer.load_status(execution)
    if report is None or before is None or after is None:
        raise RuntimeError("release review evidence is unavailable")
    start = time.perf_counter()
    single = ModelRoleAgent(provider, f"{_RULES} Return all four keys.").execute(
        Task("single", "Audit the M3 release", json.dumps({**implementation, **validation})), {},
    )
    single_seconds = time.perf_counter() - start
    multi_checks = _score(report.tasks[-1].result)
    single_checks = _score(single)
    print(json.dumps({
        "mode": "live" if args.env_file else "local",
        "multi": {"report": asdict(report), "checks": multi_checks, "seconds": multi_seconds},
        "single": {"result": single, "checks": single_checks, "seconds": single_seconds},
        "recovery": {"before": asdict(before), "after": asdict(after)},
    }, ensure_ascii=True))
    passed = (
        before.reclaimable == 1 and after.reclaimable == 0 and report.status == "succeeded"
        and all(multi_checks.values()) and all(single_checks.values())
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
