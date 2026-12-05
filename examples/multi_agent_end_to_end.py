"""Run two independent research tasks and a dependent review offline."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import agent_engineering as ae


class ResearchProvider:
    def complete(self, messages, tools=()) -> ae.Message:
        task = json.loads(messages[-1].content)
        return ae.Message(role="assistant", content=f"Finding for {task['title']}.")


class ReviewProvider:
    def complete(self, messages, tools=()) -> ae.Message:
        task = json.loads(messages[-1].content)
        findings = task["dependency_results"]
        return ae.Message(role="assistant", content=" ".join(findings.values()))


def main() -> int:
    plan = ae.TaskPlan(
        plan_id="offline-review",
        goal="Collect independent evidence and review it together",
        tasks=(
            ae.Task("docs", "Documentation", "Identify the documented contract."),
            ae.Task("tests", "Tests", "Identify the tested behavior."),
            ae.Task(
                "review", "Review", "Combine the documented and tested behavior.",
                dependencies=("docs", "tests"),
            ),
        ),
    )
    assignments = (
        ae.TaskAssignment("docs", "researcher"),
        ae.TaskAssignment("tests", "researcher"),
        ae.TaskAssignment("review", "reviewer"),
    )
    agents = {
        "researcher": ae.ModelRoleAgent(ResearchProvider(), "Return one concise finding."),
        "reviewer": ae.ModelRoleAgent(ReviewProvider(), "Summarize the committed findings."),
    }
    with TemporaryDirectory(prefix="multi-agent-demo-") as directory:
        database = Path(directory) / "collaboration.sqlite"
        submitter = ae.MultiAgentCoordinator(
            ae.SQLiteTaskExecutionStore(database), agents, owner_id="offline-submitter",
        )
        execution_id = submitter.submit(plan, assignments)
        worker = ae.MultiAgentCoordinator(
            ae.SQLiteTaskExecutionStore(database), agents, owner_id="offline-demo",
        )
        worker.resume(execution_id)
        observer = ae.MultiAgentCoordinator(
            ae.SQLiteTaskExecutionStore(database), {}, owner_id="offline-observer",
        )
        report = observer.load_report(execution_id)
        if report is None:
            return 1
        print(json.dumps(asdict(report), ensure_ascii=False))
        return 0 if report.status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
