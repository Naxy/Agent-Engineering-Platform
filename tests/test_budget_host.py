from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agent_engineering.budget_admin import main as budget_admin_main
from agent_engineering.budget_host import (
    BudgetConfigurationError,
    BudgetHostConfig,
    TenantBudgetBindings,
    budget_policy_operation_id,
    budget_scope_for_tenant,
)
from agent_engineering.budget_models import BudgetAmounts, BudgetUsage
from agent_engineering.budget_operations import BudgetOperations
from agent_engineering.budget_store import (
    BudgetConflictError,
    BudgetReservationRejected,
    SQLiteBudgetStore,
)
from agent_engineering.execution import tool_ledger_worker_lease
from agent_engineering.model_pricing import ModelPrice
from agent_engineering.models import Message
from agent_engineering.queue import SQLiteRunQueue
from agent_engineering.token_usage import TokenUsage
from agent_engineering.worker import SQLiteWorkerLeaseStore


def write_config(path, *, model_requests=1):
    path.write_text(json.dumps({
        "version": 1,
        "model": "qwen-plus",
        "input_price_usd_per_million": "1.00",
        "output_price_usd_per_million": "2.00",
        "input_token_estimate": 100,
        "output_token_estimate": 50,
        "limits": {
            "model_requests": model_requests,
            "input_tokens": 1000,
            "output_tokens": 500,
            "cost_usd": "1.00",
        },
        "concurrent_limit": 2,
    }), encoding="utf-8")


class Provider:
    model = "qwen-plus"

    def __init__(self):
        self.calls = 0

    def complete(self, messages, tools=()):
        self.calls += 1
        return Message(
            role="assistant",
            content="ok",
            usage=TokenUsage(input_tokens=1, output_tokens=2),
        )


def test_budget_config_is_strict_and_requires_exact_provider_model(tmp_path):
    path = tmp_path / "budget.json"
    write_config(path)
    config = BudgetHostConfig.load(path)
    assert config.model == "qwen-plus"
    assert config.limits.model_requests == 1
    assert config.limits.cost_units == 1_000_000

    with pytest.raises(BudgetConfigurationError, match="does not match"):
        TenantBudgetBindings(tmp_path / "runtime.sqlite", config, model="another-model")

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["unexpected"] = True
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(BudgetConfigurationError, match="unexpected"):
        BudgetHostConfig.load(path)


def test_budget_binding_is_host_scoped_tenant_isolated_and_persistent(tmp_path):
    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)

    queue = SQLiteRunQueue(database)
    queue.submit(
        "a-first", "not a tenant selector", tenant_id="team-a", submitted_by="alice",
        require_owner=True,
    )
    queue.submit(
        "b-first", "not a tenant selector", tenant_id="team-b", submitted_by="alice",
        require_owner=True,
    )
    queue.submit(
        "a-second", "another input", tenant_id="team-a", submitted_by="alice", require_owner=True,
    )

    bindings = TenantBudgetBindings(database, config, model="qwen-plus")
    runtime = bindings.runtime()
    leases = SQLiteWorkerLeaseStore(database)
    provider = Provider()

    def execute(run_id):
        lease = leases.acquire(run_id, "test-worker", 30)
        assert lease is not None
        try:
            with tool_ledger_worker_lease(str(database), lease):
                return runtime.complete(
                    provider, (), (), run_id=run_id, route="agent", turn=1,
                    require_worker=True,
                )
        finally:
            leases.release(lease)

    assert execute("a-first").content == "ok"
    assert execute("b-first").content == "ok"
    with pytest.raises(BudgetReservationRejected):
        execute("a-second")
    assert provider.calls == 2

    scope_a = bindings.scope_for_run("a-first")
    scope_b = bindings.scope_for_run("b-first")
    root_a = scope_a.tenant_account_id
    root_b = scope_b.tenant_account_id
    store = SQLiteBudgetStore(database)
    assert store.get_account(scope_a, root_a).committed == BudgetAmounts(1, 1, 2, 5)
    assert store.get_account(scope_b, root_b).committed == BudgetAmounts(1, 1, 2, 5)
    assert BudgetOperations(database, scope_a).account(root_a)[0]["account_id"] == root_a
    assert BudgetOperations(database, scope_a).account(root_b) is None
    assert not BudgetOperations(database, scope_a).verify(subject="reservation")["findings"]
    assert not BudgetOperations(database, scope_b).verify(subject="reservation")["findings"]


def test_existing_tenant_policy_mismatch_fails_closed(tmp_path):
    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    queue = SQLiteRunQueue(database)
    queue.submit("run-one", "task", tenant_id="team-a", submitted_by="alice", require_owner=True)

    first = TenantBudgetBindings(database, config, model="qwen-plus")
    first.account_for_run("run-one")

    changed = replace(config, limits=BudgetUsage(model_requests=2, input_tokens=1000,
                                                 output_tokens=500, cost_units=1_000_000))
    second = TenantBudgetBindings(database, changed, model="qwen-plus")
    with pytest.raises(BudgetConfigurationError, match="policy differs"):
        second.account_for_run("run-one")

    changed_price = replace(config, price=ModelPrice("1.01", "2.00"))
    third = TenantBudgetBindings(database, changed_price, model="qwen-plus")
    with pytest.raises(BudgetConfigurationError, match="policy differs"):
        third.account_for_run("run-one")


def test_missing_queue_identity_uses_only_the_local_budget_scope(tmp_path):
    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    SQLiteRunQueue(database).submit("legacy-run", "local task")
    bindings = TenantBudgetBindings(database, config, model="qwen-plus")
    scope = bindings.scope_for_run("legacy-run")
    account = bindings.account_for_run("legacy-run")
    assert scope == budget_scope_for_tenant("local:")
    store = SQLiteBudgetStore(database)
    run = store.get_account(scope, account)
    assert run.subject_id == "legacy-run"
    assert run.kind.value == "run"
    assert run.parent_account_id.startswith("agent-")


def test_async_budget_binding_resolves_tenant_before_provider_dispatch(tmp_path):
    import asyncio

    class AsyncProvider:
        def __init__(self):
            self.calls = 0

        async def complete(self, messages, tools=()):
            self.calls += 1
            return Message(
                role="assistant",
                content="async ok",
                usage=TokenUsage(input_tokens=2, output_tokens=3),
            )

    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    queue = SQLiteRunQueue(database)
    queue.submit("async-a1", "a", tenant_id="team-a", submitted_by="alice", require_owner=True)
    queue.submit("async-b1", "b", tenant_id="team-b", submitted_by="alice", require_owner=True)
    queue.submit("async-a2", "c", tenant_id="team-a", submitted_by="alice", require_owner=True)

    bindings = TenantBudgetBindings(database, config, model="qwen-plus")
    runtime = bindings.runtime()
    leases = SQLiteWorkerLeaseStore(database)
    provider = AsyncProvider()

    async def execute(run_id):
        lease = leases.acquire(run_id, "async-worker", 30)
        assert lease is not None
        try:
            with tool_ledger_worker_lease(str(database), lease):
                return await runtime.complete_async(
                    provider, (), (), run_id=run_id, turn=1, require_worker=True,
                )
        finally:
            leases.release(lease)

    async def run():
        assert (await execute("async-a1")).content == "async ok"
        assert (await execute("async-b1")).content == "async ok"
        with pytest.raises(BudgetReservationRejected):
            await execute("async-a2")

    asyncio.run(run())
    assert provider.calls == 2


def test_operator_policy_change_preserves_usage_and_requires_expected_version(
    tmp_path, monkeypatch, capsys,
):
    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    queue = SQLiteRunQueue(database)
    queue.submit(
        "run-one", "first run", tenant_id="team-a", submitted_by="alice",
        require_owner=True,
    )
    bindings = TenantBudgetBindings(database, config, model="qwen-plus")
    bindings.account_for_run("run-one")
    runtime = bindings.runtime()
    leases = SQLiteWorkerLeaseStore(database)
    lease = leases.acquire("run-one", "worker", 30)
    assert lease is not None
    try:
        with tool_ledger_worker_lease(str(database), lease):
            runtime.complete(
                Provider(), (), (), run_id="run-one", route="agent", turn=1,
                require_worker=True,
            )
    finally:
        leases.release(lease)

    scope = bindings.scope_for_run("run-one")
    before = bindings.store.get_account(scope, scope.tenant_account_id)
    assert before is not None
    assert before.committed == BudgetAmounts(1, 1, 2, 5)

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    raw["input_price_usd_per_million"] = "1.01"
    raw["limits"]["model_requests"] = 2
    raw["limits"]["cost_usd"] = "2.00"
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    expected_version = before.version
    monkeypatch.setattr(
        "sys.argv",
        [
            "budget_admin", "reconfigure",
            "--database", str(database),
            "--tenant-id", "team-a",
            "--budget-config", str(config_path),
            "--expected-version", str(expected_version),
            "--confirm", "reconfigure",
        ],
    )
    assert budget_admin_main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "reconfigured"
    assert result["version"] == expected_version + 1

    updated_config = BudgetHostConfig.load(config_path)
    updated = TenantBudgetBindings(database, updated_config, model="qwen-plus")
    root = updated.store.get_account(scope, scope.tenant_account_id)
    assert root is not None
    assert root.committed == before.committed
    assert root.version == expected_version + 1
    assert updated.store.get_latest_account_configuration_id(
        scope, scope.tenant_account_id,
    ) == budget_policy_operation_id(scope, updated.policy_fingerprint)

    queue.submit(
        "run-two", "second run", tenant_id="team-a", submitted_by="alice",
        require_owner=True,
    )
    updated.account_for_run("run-two")
    lease = leases.acquire("run-two", "worker", 30)
    assert lease is not None
    try:
        with tool_ledger_worker_lease(str(database), lease):
            updated.runtime().complete(
                Provider(), (), (), run_id="run-two", route="agent", turn=1,
                require_worker=True,
            )
    finally:
        leases.release(lease)

    root = updated.store.get_account(scope, scope.tenant_account_id)
    assert root is not None
    assert root.committed == BudgetAmounts(2, 2, 4, 11)
    operations = BudgetOperations(database, scope)
    assert operations.verify(subject="account")["findings"] == []
    assert operations.verify(subject="reservation")["findings"] == []

    monkeypatch.setattr(
        "sys.argv",
        [
            "budget_admin", "reconfigure",
            "--database", str(database),
            "--tenant-id", "team-a",
            "--budget-config", str(config_path),
            "--expected-version", str(expected_version),
            "--confirm", "reconfigure",
        ],
    )
    assert budget_admin_main() == 0
    retry = json.loads(capsys.readouterr().out)
    assert retry["version"] == root.version

    low_operation = budget_policy_operation_id(scope, "a" * 64)
    with pytest.raises(BudgetConflictError, match="below already committed"):
        updated.store.reconfigure_account(
            scope, scope.tenant_account_id, expected_version=root.version,
            limits=BudgetUsage(model_requests=0), concurrent_limit=1,
            operation_id=low_operation,
        )

    raw["limits"]["model_requests"] = 3
    config_path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(
        "sys.argv",
        [
            "budget_admin", "reconfigure",
            "--database", str(database),
            "--tenant-id", "team-a",
            "--budget-config", str(config_path),
            "--expected-version", str(expected_version),
            "--confirm", "reconfigure",
        ],
    )
    assert budget_admin_main() == 2
    assert json.loads(capsys.readouterr().out) == {
        "error": "budget_policy_change_rejected"
    }


def test_operator_policy_change_refuses_pending_reservations_and_limit_below_usage(tmp_path):
    database = tmp_path / "runtime.sqlite"
    config_path = tmp_path / "budget.json"
    write_config(config_path)
    config = BudgetHostConfig.load(config_path)
    queue = SQLiteRunQueue(database)
    queue.submit(
        "run-one", "task", tenant_id="team-a", submitted_by="alice", require_owner=True,
    )
    bindings = TenantBudgetBindings(database, config, model="qwen-plus")
    bindings.account_for_run("run-one")
    scope = bindings.scope_for_run("run-one")
    account = bindings.store.get_account(scope, scope.tenant_account_id)
    assert account is not None

    bindings.store.reserve(
        scope, "pending-policy-change", scope.tenant_account_id, BudgetAmounts(1, 10, 5, 20),
    )
    with pytest.raises(BudgetConflictError, match="pending"):
        bindings.store.reconfigure_account(
            scope, scope.tenant_account_id, expected_version=account.version + 1,
            limits=BudgetUsage(model_requests=2), concurrent_limit=2,
            operation_id=budget_policy_operation_id(
                scope, "a" * 64,
            ),
        )
