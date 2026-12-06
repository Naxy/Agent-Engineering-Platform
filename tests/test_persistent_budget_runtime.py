import asyncio
from dataclasses import replace
from threading import Lock

import pytest
from test_budget_reservation import build_store
from test_budget_store import TENANT

from agent_engineering import (
    Agent,
    AsyncAgent,
    AsyncAgentWorker,
    AsyncRunDispatcher,
    AsyncToolRegistry,
    BudgetAmounts,
    BudgetReservationRejected,
    BudgetUsage,
    Message,
    ModelPrice,
    ModelRoleAgent,
    MultiAgentCoordinator,
    PersistentBudgetOutcomeUnknown,
    PersistentBudgetRuntime,
    SQLiteFencedCheckpointStore,
    SQLiteRunQueue,
    SQLiteTaskExecutionStore,
    SQLiteWorkerLeaseStore,
    Task,
    TaskAssignment,
    TaskPlan,
    ToolRegistry,
)
from agent_engineering.budget_models import ReservationState
from agent_engineering.context import ContextManager
from agent_engineering.token_usage import TokenUsage


def binding(store, leaf="t"):
    return PersistentBudgetRuntime(store, TENANT, lambda _: leaf, ModelPrice(1, 1), 4, 6)


class Provider:
    def __init__(self):
        self.usage = TokenUsage(input_tokens=2, output_tokens=3)
        self.calls = 0
        self.lock = Lock()

    def complete(self, messages, tools=()):
        with self.lock:
            self.calls += 1
        return Message(role="assistant", content="answer", usage=self.usage)


def test_sync_runtime_enforces_budget_before_provider_and_accounts_actual(tmp_path):
    store = build_store(
        tmp_path / "budget.sqlite", constrained="t", limits=BudgetUsage(model_requests=1),
    )
    provider = Provider()
    agent = Agent(provider=provider, tools=ToolRegistry(), persistent_budget=binding(store))
    assert agent.run("hello") == "answer"
    assert store.get_account(TENANT, "t").committed == BudgetAmounts(1, 2, 3, 5)
    with pytest.raises(BudgetReservationRejected):
        agent.run("another")
    assert provider.calls == 1


def test_unknown_usage_and_dispatched_replay_preserve_capacity(tmp_path):
    store = build_store(tmp_path / "budget.sqlite")
    provider = Provider()
    runtime = binding(store)
    runtime._admit("run", "agent", 1, False)
    with pytest.raises(PersistentBudgetOutcomeUnknown, match="already dispatched"):
        runtime.complete(provider, (), (), run_id="run", route="agent", turn=1)
    assert provider.calls == 0
    provider.usage = TokenUsage(input_tokens=7)
    with pytest.raises(PersistentBudgetOutcomeUnknown, match="reconciliation"):
        runtime.complete(provider, (), (), run_id="run", route="agent", turn=2)
    assert provider.calls == 1
    pending = store.list_pending(TENANT)
    assert len(pending) == 2
    assert all(item.state is ReservationState.OUTCOME_UNKNOWN for item in pending)
    assert store.get_account(TENANT, "t").reserved == BudgetAmounts(2, 11, 12, 20)


def test_budgeted_agent_refuses_unmetered_summarizer(tmp_path):
    class UnexpectedSummarizer:
        def summarize(self, *args, **kwargs):
            pytest.fail("unbudgeted summarizer reached")

    store = build_store(tmp_path / "budget.sqlite")
    provider = Provider()
    agent = Agent(
        provider=provider, tools=ToolRegistry(), persistent_budget=binding(store),
        context_manager=ContextManager(
            max_tokens=100, summarizer=UnexpectedSummarizer(), summary_max_tokens=20,
        ),
    )
    with pytest.raises(ValueError, match="summary budget"):
        agent.run("hello")
    assert provider.calls == 0


def test_async_dispatcher_and_worker_use_same_database_budget(tmp_path):
    async def run():
        class AsyncProvider:
            async def complete(self, messages, tools=()):
                return Message(
                    role="assistant", content="answer",
                    usage=TokenUsage(input_tokens=1, output_tokens=2),
                )

        path = tmp_path / "budget.sqlite"
        store = build_store(path)
        store.create_account(
            TENANT, replace(store.get_account(TENANT, "r"), account_id="run-2", subject_id="run-2"),
            operation_id="open-run-2",
        )
        agent = AsyncAgent(
            provider=AsyncProvider(), tools=AsyncToolRegistry(),
            checkpoint_store=SQLiteFencedCheckpointStore(path),
            persistent_budget=binding(store, "run-2"),
        )
        worker = AsyncAgentWorker(
            agent, SQLiteWorkerLeaseStore(path), owner_id="worker",
            lease_seconds=15, heartbeat_interval=1,
        )
        dispatcher = AsyncRunDispatcher(
            queue=SQLiteRunQueue(path), agent=agent, worker=worker, owner_id="dispatcher",
        )
        await dispatcher.submit("hello", run_id="run-2")
        result = await dispatcher.run_once()
        assert result.error is None
        assert store.get_account(TENANT, "run-2").committed == BudgetAmounts(1, 1, 2, 3)
    asyncio.run(run())


def test_async_cancellation_preserves_dispatch_marker(tmp_path):
    async def run():
        entered = asyncio.Event()

        class Blocking:
            async def complete(self, messages, tools=()):
                entered.set()
                await asyncio.Event().wait()

        store = build_store(tmp_path / "budget.sqlite")
        agent = AsyncAgent(
            provider=Blocking(), tools=AsyncToolRegistry(), persistent_budget=binding(store),
        )
        task = asyncio.create_task(agent.run("hello"))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pending, = store.list_pending(TENANT)
        assert pending.state is ReservationState.OUTCOME_UNKNOWN
        assert store.get_account(TENANT, "t").reserved == BudgetAmounts(1, 4, 6, 10)
    asyncio.run(run())


def test_concurrent_model_roles_respect_shared_budget(tmp_path):
    path = tmp_path / "roles.sqlite"
    store = build_store(path, constrained="t", limits=BudgetUsage(model_requests=1))
    provider = Provider()
    coordinator = MultiAgentCoordinator(
        SQLiteTaskExecutionStore(path),
        {"model": ModelRoleAgent(provider, "Read inputs", persistent_budget=binding(store))},
        owner_id="owner",
    )
    plan = TaskPlan("plan", "Budget", (Task("a", "A", "one"), Task("b", "B", "two")))
    report = coordinator.run(plan, (TaskAssignment("a", "model"), TaskAssignment("b", "model")))
    assert report.status == "failed"
    assert provider.calls == 1
    assert store.get_account(TENANT, "t").committed == BudgetAmounts(1, 2, 3, 5)


def test_fenced_admission_after_expiry_leaves_no_reservation(tmp_path):
    from agent_engineering.checkpoint import CheckpointLeaseRejected
    from agent_engineering.execution import tool_ledger_worker_lease

    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    leases = SQLiteWorkerLeaseStore(path)
    old = leases.acquire("subject", "stale", 1, now=1)
    provider = Provider()
    with tool_ledger_worker_lease(str(path), old), pytest.raises(CheckpointLeaseRejected):
        binding(store, "r").complete(
            provider, (), (), run_id="subject", route="agent", turn=1, require_worker=True,
        )
    assert store.list_pending(TENANT) == ()
    assert provider.calls == 0

def test_summary_uses_separate_attempt_and_explicit_price(tmp_path):
    from agent_engineering.persistent_budget import context_summary_budget
    from agent_engineering.summarization import ProviderContextSummarizer

    store = build_store(tmp_path / "budget.sqlite")
    provider = Provider()
    summary = ProviderContextSummarizer(provider)
    with context_summary_budget(binding(store), "run", 1, False):
        assert summary.summarize((Message(role="user", content="report"),)) == "answer"
        with pytest.raises(PersistentBudgetOutcomeUnknown):
            summary.summarize((Message(role="user", content="report"),))
    assert provider.calls == 1
    assert store.get_account(TENANT, "t").committed == BudgetAmounts(1, 2, 3, 5)


def test_sync_dispatcher_and_worker_admit_and_settle_resume(tmp_path):
    from agent_engineering import AgentWorker, RunDispatcher

    path = tmp_path / "budget.sqlite"
    store = build_store(path)
    provider = Provider()
    agent = Agent(
        provider=provider, tools=ToolRegistry(),
        checkpoint_store=SQLiteFencedCheckpointStore(path),
        persistent_budget=binding(store, "r"),
    )
    worker = AgentWorker(
        agent, SQLiteWorkerLeaseStore(path), owner_id="worker",
        lease_seconds=15, heartbeat_interval=1,
    )
    dispatcher = RunDispatcher(
        queue=SQLiteRunQueue(path), agent=agent, worker=worker, owner_id="dispatcher",
    )
    dispatcher.submit("hello", run_id="subject")
    result = dispatcher.run_once()
    assert result.error is None
    assert provider.calls == 1
    assert store.get_account(TENANT, "r").committed == BudgetAmounts(1, 2, 3, 5)
