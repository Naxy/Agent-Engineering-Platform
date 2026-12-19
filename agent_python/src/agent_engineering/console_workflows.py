"""Versioned browser workflows backed by the existing durable task coordinator."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from agent_engineering.budget_store import task_budget_lease
from agent_engineering.multi_agent import (
    MultiAgentCoordinator,
    TaskAssignment,
    role_result_instruction,
    validate_role_result,
    validate_role_result_fields,
)
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.tracing import SQLiteTraceStore

_IDENTIFIER = re.compile(r"[a-f0-9]{32}")
_STEP_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{0,31}")


class WorkflowConflict(ValueError):
    """The submitted workflow revision is stale."""


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"expected non-empty text up to {limit} characters")
    return value.strip()


@dataclass(frozen=True)
class _StepAgent:
    definition: dict
    goal: str
    execute_step: Callable[[dict, str, Mapping[str, str], str], str]
    workflow_run_id: str
    budget_database: Path
    result_fields: tuple[str, ...] = ()

    def _execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        step_goal = (
            f"Workflow goal:\n{self.goal}\n\n"
            f"Step: {task.title}\n"
            f"Instructions: {task.description}"
        )
        if self.result_fields:
            step_goal += "\n\nRequired handoff: " + role_result_instruction(self.result_fields)
        run_id = hashlib.sha256(
            f"{self.workflow_run_id}:{task.task_id}".encode()
        ).hexdigest()[:32]
        try:
            inspect.signature(self.execute_step).bind(
                self.definition, step_goal, dependencies, run_id,
            )
        except (TypeError, ValueError):
            output = self.execute_step(self.definition, step_goal, dependencies)
        else:
            output = self.execute_step(self.definition, step_goal, dependencies, run_id)
        return validate_role_result(output, self.result_fields)

    def execute(self, task: Task, dependencies: Mapping[str, str]) -> str:
        return self._execute(task, dependencies)

    def execute_with_context(self, task: Task, dependencies: Mapping[str, str], context) -> str:
        with task_budget_lease(self.budget_database, context.ensure_current):
            return self._execute(task, dependencies)


class WorkflowConsole:
    def __init__(
        self, database: Path, lookup: Callable[[str, int], dict],
        execute_step: Callable[[dict, str, Mapping[str, str], str], str],
        *, execution_database: Path | None = None,
    ) -> None:
        self.database = database
        self.lookup = lookup
        self.execute_step = execute_step
        self.execution_database = Path(execution_database or database)
        self.store = SQLiteTaskExecutionStore(self.execution_database)
        self.trace_store = SQLiteTraceStore(database)
        self.owner = uuid4().hex
        self.reader = MultiAgentCoordinator(self.store, {}, owner_id="workflow-reader")
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workflow_definitions (
                    id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
                    steps TEXT NOT NULL, PRIMARY KEY(id, version)
                );
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, version INTEGER NOT NULL,
                    goal TEXT NOT NULL, steps TEXT NOT NULL, created_at REAL NOT NULL,
                    execution_id TEXT, finished INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS workflow_history
                    ON workflow_runs(workflow_id, created_at DESC);
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _definition(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "version": row["version"], "name": row["name"],
                "steps": json.loads(row["steps"])}

    @staticmethod
    def _latest(db: sqlite3.Connection, workflow_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM workflow_definitions WHERE id = ? ORDER BY version DESC LIMIT 1",
            (workflow_id,),
        ).fetchone()
        if row is None:
            raise KeyError(workflow_id)
        return row

    def definitions(self) -> list[dict]:
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT * FROM workflow_definitions w
                WHERE version = (SELECT MAX(version) FROM workflow_definitions WHERE id=w.id)
                ORDER BY name, id
            """).fetchall()
        return [self._definition(row) for row in rows]

    def save(self, body: dict, workflow_id: str | None = None) -> dict:
        fields = {"name", "steps"} if workflow_id is None else {"name", "steps", "base_version"}
        if body.keys() != fields:
            raise ValueError("invalid workflow fields")
        name = _text(body["name"], 80)
        raw_steps = body["steps"]
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 12:
            raise ValueError("workflow requires 1–12 steps")
        steps = []
        for raw in raw_steps:
            required = {"id", "title", "agent_id", "agent_version", "dependencies"}
            if not isinstance(raw, dict) or not required <= raw.keys() <= required | {
                "result_fields",
            }:
                raise ValueError("invalid step fields")
            result_fields = raw.get("result_fields", [])
            if not isinstance(result_fields, list):
                raise ValueError("result_fields must be an array")
            validate_role_result_fields(tuple(result_fields))
            step_id = _text(raw["id"], 32)
            if not _STEP_ID.fullmatch(step_id):
                raise ValueError("step ID must begin with a letter and use letters, digits, - or _")
            dependencies = raw["dependencies"]
            if not isinstance(dependencies, list) or any(
                not isinstance(item, str) or not _STEP_ID.fullmatch(item) for item in dependencies
            ):
                raise ValueError("dependencies must contain valid step IDs")
            agent_id = _text(raw["agent_id"], 32)
            version = raw["agent_version"]
            if not _IDENTIFIER.fullmatch(agent_id) or type(version) is not int or version < 1:
                raise ValueError("step requires a valid Agent version")
            self.lookup(agent_id, version)
            steps.append({
                "id": step_id, "title": _text(raw["title"], 80), "agent_id": agent_id,
                "agent_version": version, "dependencies": dependencies,
            })
            if result_fields:
                steps[-1]["result_fields"] = result_fields
        self._plan("validate", name, steps)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            revision = 1
            if workflow_id is None:
                workflow_id = uuid4().hex
            else:
                latest = self._latest(db, workflow_id)
                base = body["base_version"]
                if type(base) is not int or base != latest["version"]:
                    raise WorkflowConflict("Workflow changed. Refresh and try again.")
                revision = latest["version"] + 1
            db.execute("INSERT INTO workflow_definitions VALUES (?, ?, ?, ?)",
                       (workflow_id, revision, name, json.dumps(steps)))
        return {"id": workflow_id, "version": revision, "name": name, "steps": steps}

    def submit(self, workflow_id: str, body: dict) -> dict:
        if body.keys() != {"goal", "run_id", "version"}:
            raise ValueError("invalid workflow run fields")
        goal = _text(body["goal"], 4000)
        run_id = _text(body["run_id"], 32)
        version = body["version"]
        if not _IDENTIFIER.fullmatch(run_id) or type(version) is not int or version < 1:
            raise ValueError("invalid run ID or workflow version")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            if existing is not None:
                if (existing["workflow_id"], existing["version"], existing["goal"]) != (
                    workflow_id, version, goal,
                ):
                    raise WorkflowConflict("Run ID is already bound to different input.")
                return self._view(existing)
            row = db.execute(
                "SELECT * FROM workflow_definitions WHERE id = ? AND version = ?",
                (workflow_id, version),
            ).fetchone()
            if row is None:
                raise KeyError(workflow_id)
            steps = json.loads(row["steps"])
            for step in steps:
                step["agent"] = self.lookup(step["agent_id"], step["agent_version"])
            db.execute("""
                INSERT INTO workflow_runs (id, workflow_id, version, goal, steps, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (run_id, workflow_id, version, goal, json.dumps(steps), time.time()))
        return self.run(workflow_id, run_id)

    @staticmethod
    def _plan(run_id: str, goal: str, steps: list[dict]) -> TaskPlan:
        return TaskPlan(run_id, goal, tuple(
            Task(step["id"], step["title"], step["title"], tuple(step["dependencies"]))
            for step in steps
        ))

    def _view(self, row: sqlite3.Row, *, detail: bool = True) -> dict:
        execution = row["execution_id"]
        report = self.reader.load_report(execution) if execution else None
        summary = {
            "id": row["id"], "version": row["version"], "created_at": row["created_at"],
            "status": report.status if report else "pending",
            "execution_id": execution,
        }
        if not detail:
            return summary
        outcomes = {task.task_id: task for task in report.tasks} if report else {}
        blocked = set(report.blocked_task_ids) if report else set()
        steps = []
        for step in json.loads(row["steps"]):
            outcome = outcomes.get(step["id"])
            steps.append({
                "id": step["id"], "title": step["title"], "agent": step["agent"]["name"],
                "agent_version": step["agent_version"], "dependencies": step["dependencies"],
                "status": "blocked" if step["id"] in blocked else (
                    outcome.status.value if outcome else "pending"
                ),
                "output": outcome.result if outcome else None,
                "failure": outcome.error if outcome else None,
            })
            if step.get("result_fields"):
                steps[-1]["result_fields"] = step["result_fields"]
        prerequisites = {item for step in steps for item in step["dependencies"]}
        return {
            **summary, "goal": row["goal"], "steps": steps,
            "results": {step["id"]: step["output"] for step in steps
                        if step["id"] not in prerequisites and step["status"] == "completed"},
        }

    def run(self, workflow_id: str, run_id: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE id=? AND workflow_id=?",
                             (run_id, workflow_id)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return self._view(row)

    def history(self, workflow_id: str) -> list[dict]:
        with closing(self._connect()) as db:
            self._latest(db, workflow_id)
            rows = db.execute(
                "SELECT * FROM workflow_runs WHERE workflow_id=? "
                "ORDER BY created_at DESC, id DESC LIMIT 50", (workflow_id,),
            ).fetchall()
        return [self._view(row, detail=False) for row in rows]

    def resume_next(self) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE finished=0 ORDER BY created_at LIMIT 1"
            ).fetchone()
        if row is None:
            return False
        steps = json.loads(row["steps"])
        agents = {
            step["id"]: _StepAgent(
                step["agent"], row["goal"], self.execute_step, row["id"],
                self.execution_database, tuple(step.get("result_fields", [])),
            ) for step in steps
        }
        coordinator = MultiAgentCoordinator(
            self.store, agents, owner_id=self.owner, trace_store=self.trace_store,
        )
        execution = row["execution_id"]
        if not execution:
            execution = coordinator.submit(
                self._plan(row["id"], row["goal"], steps),
                tuple(TaskAssignment(step["id"], step["id"]) for step in steps),
            )
            with closing(self._connect()) as db, db:
                db.execute("UPDATE workflow_runs SET execution_id=? WHERE id=?",
                           (execution, row["id"]))
        report = coordinator.resume(execution)
        if report.status != "in_progress":
            with closing(self._connect()) as db, db:
                db.execute("UPDATE workflow_runs SET finished=1 WHERE id=?", (row["id"],))
        return True
