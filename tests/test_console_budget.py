from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agent_engineering.agent_console import AgentConsole
from agent_engineering.budget_host import BudgetConfigurationError, BudgetHostConfig
from agent_engineering.budget_models import BudgetAmounts, BudgetUsage
from agent_engineering.checkpoint import (
    AgentRunState,
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.console_budget import AgentConsoleBudgetBindings
from agent_engineering.execution import (
    SQLiteExecutionLedger,
    ToolExecutionRecord,
    ToolExecutionStatus,
    tool_ledger_worker_lease,
)
from agent_engineering.models import Message
from agent_engineering.budget_store import BudgetReservationRejected, SQLiteBudgetStore
from agent_engineering.model_pricing import ModelPrice
from agent_engineering.token_usage import TokenUsage
from agent_engineering.budget_store import task_budget_lease
from agent_engineering.task_execution_store import SQLiteTaskExecutionStore
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.worker import SQLiteWorkerLeaseStore


class Provider:
    model = "qwen-plus"

    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools=()):
        self.calls += 1
        return Message(
            role="assistant",
            content="budgeted",
            usage=TokenUsage(input_tokens=12, output_tokens=8),
        )


def write_config(path, *, requests=10):
    path.write_text(json.dumps({
        "version": 1,
        "model": "qwen-plus",
        "input_price_usd_per_million": "1.00",
        "output_price_usd_per_million": "2.00",
        "input_token_estimate": 100,
        "output_token_estimate": 50,
        "limits": {
            "model_requests": requests,
            "input_tokens": 10000,
            "output_tokens": 5000,
            "cost_usd": "1.00",
        },
        "concurrent_limit": 3,
    }), encoding="utf-8")


def execute_with_lease(bindings, leases, database, provider, run_id):
    lease = leases.acquire(run_id, "console-budget-worker", 30)
    assert lease is not None
    try:
        with tool_ledger_worker_lease(str(database), lease):
            return bindings.runtime().complete(
                provider, (), (), run_id=run_id, route="agent", turn=1,
                require_worker=True,
            )
    finally:
        leases.release(lease)


def test_agent_console_versions_share_one_tenant_and_agent_budget(tmp_path):
    database = tmp_path / "agent-runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path, requests=1)
    config = BudgetHostConfig.load(config_path)
    SQLiteFencedCheckpointStore(database)
    leases = SQLiteWorkerLeaseStore(database)
    bindings = AgentConsoleBudgetBindings(
        database, config, model="qwen-plus", tenant_id="team-alpha",
    )
    agent_id = "a" * 32
    bindings.bind_run("1" * 32, agent_id)
    bindings.bind_run("2" * 32, agent_id)  # Same Agent identity, newer definition version.
    provider = Provider()

    assert execute_with_lease(
        bindings, leases, database, provider, "1" * 32,
    ).content == "budgeted"
    with pytest.raises(BudgetReservationRejected):
        execute_with_lease(bindings, leases, database, provider, "2" * 32)

    scope = bindings.scope_for_run("1" * 32)
    root = bindings.store.get_snapshot(scope, scope.tenant_account_id)
    assert root is not None
    assert root.committed == BudgetAmounts(1, 12, 8, 28)
    assert provider.calls == 1

    summary = bindings.summary()
    assert summary["usage"]["committed"]["model_requests"] == 1
    assert summary["usage"]["remaining"]["model_requests"] == 0
    assert any(event["event_type"] == "reject" for event in summary["events"])


def test_workflow_steps_use_same_tenant_budget_without_forging_worker_lease(tmp_path):
    database = tmp_path / "agent-runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path, requests=1)
    bindings = AgentConsoleBudgetBindings(
        database, BudgetHostConfig.load(config_path), model="qwen-plus",
        tenant_id="team-alpha",
    )
    bindings.bind_run("3" * 32, "b" * 32, source="workflow")
    provider = Provider()
    tasks = SQLiteTaskExecutionStore(database)
    tasks.save(TaskPlan(
        "workflow-plan", "goal", (Task("step1", "Review", "Review policy"),),
    ))
    lease = tasks.acquire("workflow-plan", "step1", "workflow-worker", 30)
    assert lease is not None

    def ensure_current():
        if not tasks.is_current(lease):
            raise RuntimeError("workflow task lease was lost")

    with task_budget_lease(database, ensure_current):
        result = bindings.runtime().complete(
            provider, (), (), run_id="3" * 32, route="agent", turn=1,
            require_worker=False,
        )
    assert result.content == "budgeted"
    assert provider.calls == 1
    scope = bindings.scope_for_run("3" * 32)
    root = bindings.store.get_snapshot(scope, scope.tenant_account_id)
    assert root is not None
    assert root.committed.model_requests == 1


def test_run_binding_is_host_owned_and_immutable(tmp_path):
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    bindings = AgentConsoleBudgetBindings(
        tmp_path / "agent-runtime.sqlite", BudgetHostConfig.load(config_path),
        model="qwen-plus", tenant_id="team-alpha",
    )
    bindings.bind_run("4" * 32, "c" * 32)
    with pytest.raises(BudgetConfigurationError, match="already bound"):
        bindings.bind_run("4" * 32, "d" * 32)
    with pytest.raises(BudgetConfigurationError, match="host-owned"):
        bindings.account_for_run("5" * 32)


def test_console_budget_identity_cannot_be_silently_reassigned(tmp_path):
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    database = tmp_path / "agent-runtime.sqlite"
    AgentConsoleBudgetBindings(
        database, config, model="qwen-plus", tenant_id="team-alpha",
    )
    with pytest.raises(BudgetConfigurationError, match="identity differs"):
        AgentConsoleBudgetBindings(
            database, config, model="qwen-plus", tenant_id="team-beta",
        )


def test_legacy_per_version_runtime_state_is_migrated_once_and_preserved(tmp_path):
    run_id = "e" * 32
    legacy = tmp_path / f"{'f' * 32}.sqlite"
    workflows = tmp_path / "workflows.sqlite"
    legacy_workflows = __import__(
        "agent_engineering.console_workflows", fromlist=["WorkflowConsole"],
    ).WorkflowConsole(workflows, lambda agent, version: {}, lambda *args: "ok")
    legacy_workflows.store.save(TaskPlan(
        "legacy-workflow-plan", "goal", (Task("step1", "Review", "Review policy"),),
    ))
    task_lease = legacy_workflows.store.acquire(
        "legacy-workflow-plan", "step1", "legacy-workflow-worker", 30,
    )
    assert task_lease is not None
    checkpoint = SQLiteFencedCheckpointStore(legacy)
    checkpoint.save(AgentRunState(
        run_id=run_id,
        status=RunStatus.RUNNING,
        messages=(Message(role="user", content="resume me"),),
    ))
    leases = SQLiteWorkerLeaseStore(legacy)
    lease = leases.acquire(run_id, "legacy-worker", 30)
    assert lease is not None
    ledger = SQLiteExecutionLedger(legacy)
    record = ToolExecutionRecord(
        run_id, "call-1", "idempotency-1", "calculator", ToolExecutionStatus.RUNNING,
    )
    ledger.start(record)

    console = AgentConsole(
        tmp_path, Provider, profile="migration-test", model="qwen-plus",
    )
    migrated = console.runtime_checkpoint_store.load(run_id)
    assert migrated is not None
    assert migrated.messages[0].content == "resume me"
    assert console.runtime_lease_store.load(run_id) == lease
    assert console.workflows.store.load("legacy-workflow-plan") is not None
    assert console.workflows.store.is_current(task_lease)
    with SQLiteExecutionLedger(console.runtime_database)._connect() as db:
        assert db.execute(
            "SELECT status FROM tool_executions WHERE idempotency_key = ?",
            ("idempotency-1",),
        ).fetchone()[0] == "running"

    # A second startup skips the immutable legacy snapshot instead of conflicting
    # with checkpoint updates made in the new shared runtime database.
    console.runtime_checkpoint_store.save_fenced(
        AgentRunState(
            run_id=run_id,
            status=RunStatus.RUNNING,
            messages=(Message(role="user", content="resumed"),),
            version=migrated.version,
        ),
        lease=lease,
    )
    restarted = AgentConsole(
        tmp_path, Provider, profile="migration-test", model="qwen-plus",
    )
    assert restarted.runtime_checkpoint_store.load(run_id).messages[0].content == "resumed"
