import asyncio
import hashlib
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace

import pytest

from agent_engineering.agent import Agent
from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_tools import AsyncFunctionTool, AsyncToolRegistry
from agent_engineering.checkpoint import CheckpointLeaseRejected, SQLiteFencedCheckpointStore
from agent_engineering.execution import (
    SQLiteExecutionLedger,
    ToolExecutionContext,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
    tool_ledger_worker_lease,
)
from agent_engineering.external_tool_ledger import (
    ExternalOperationConflict,
    ExternalOutcome,
    ExternalToolScope,
    OperationIdentity,
    OperationState,
    SQLiteExternalToolLedger,
)
from agent_engineering.external_tools import (
    ExternalToolBinding,
    ExternalToolContract,
    SideEffectCapability,
)
from agent_engineering.tools import FunctionTool, ToolError, ToolRegistry
from agent_engineering.worker import SQLiteWorkerLeaseStore

PROOF = hashlib.sha256(b"fake receipt").hexdigest()
SCOPE = ExternalToolScope("tenant", "service", "run")
OPERATOR = ExternalToolScope("tenant", "operator", "run", administer=True)
CTX = ToolExecutionContext.create("run", "call")


@pytest.fixture
def storage(tmp_path):
    path = tmp_path / "runs.sqlite"
    leases = SQLiteWorkerLeaseStore(path)
    ledger = SQLiteExternalToolLedger(path)
    return path, leases, ledger


def contract(dispatch, **changes):
    return replace(
        ExternalToolContract(
            "v1", SideEffectCapability.IDEMPOTENT_WRITE, "orders", dispatch, retention_seconds=60
        ),
        **changes,
    )


def binding(ledger, adapter):
    return ExternalToolBinding(ledger, lambda run: SCOPE, adapter)


def identity():
    return OperationIdentity.create(SCOPE, CTX, "submit", "v1", "{}", "orders")


def success():
    return ExternalOutcome(OperationState.SUCCEEDED, PROOF, {"receipt": "accepted"})


def test_lost_response_recovers_without_redispatch(storage):
    path, leases, ledger = storage
    calls = []

    def dispatch(request, arguments):
        calls.append(request.target_key)
        with closing(sqlite3.connect(path, timeout=0)) as db, db:
            db.execute("BEGIN IMMEDIATE")  # I/O never holds a ledger transaction.
        raise OSError("authorization: sensitive")

    def lookup(request):
        assert request.target_key == calls[0]
        return success()

    runtime = binding(ledger, contract(dispatch, lookup=lookup))
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "one", 20)):
        with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown") as failed:
            runtime.execute(CTX, "submit", {})
        assert "sensitive" not in str(failed.value)
        assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
        assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
        with pytest.raises(ExternalOperationConflict):
            runtime.execute(CTX, "submit", {"changed": True})
    assert len(calls) == 1


def test_intent_and_claim_have_distinct_crash_recovery(storage):
    path, leases, ledger = storage
    old = leases.acquire("run", "old", 20)
    first = identity()
    with tool_ledger_worker_lease(str(path), old):
        intent = ledger.register(SCOPE, first, approval=False)
        assert intent.state == OperationState.INTENT_RECORDED
    leases.release(old)
    owner = leases.acquire("run", "owner", 20)
    with tool_ledger_worker_lease(str(path), owner):
        claim = ledger.claim(SCOPE, first.operation_id)
        assert claim.state == OperationState.EXECUTING
        assert ledger.claim(SCOPE, first.operation_id) is None
    leases.release(owner)
    replacement = leases.acquire("run", "replacement", 20)
    with tool_ledger_worker_lease(str(path), replacement):
        uncertain = ledger.recover(SCOPE, claim)
        assert uncertain.state == OperationState.OUTCOME_UNKNOWN
        assert ledger.claim(SCOPE, first.operation_id) is None
        assert ledger.reconcile(SCOPE, uncertain, success()).state == OperationState.SUCCEEDED
    with (
        tool_ledger_worker_lease(str(path), owner),
        pytest.raises(CheckpointLeaseRejected),
    ):
        ledger.complete(SCOPE, claim, success())


def test_tenant_scope_and_approval_bind_identity(storage):
    import time

    path, leases, ledger = storage
    idn = identity()
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        assert ledger.register(SCOPE, idn, approval=True).state == (
            OperationState.AWAITING_APPROVAL
        )
        assert ledger.claim(SCOPE, idn.operation_id) is None
        with pytest.raises(ExternalOperationConflict):
            ledger.register(SCOPE, idn, approval=False)
        with pytest.raises(ExternalOperationConflict):
            ledger.register(SCOPE, idn, approval=True, approval_policy_version="v2")
        assert ledger.load(replace(OPERATOR, tenant_id="other"), idn.operation_id) is None
        for invalid_scope, digest in (
            (SCOPE, idn.payload_digest),
            (replace(OPERATOR, tenant_id="other"), idn.payload_digest),
            (replace(OPERATOR, actor_id=SCOPE.actor_id), idn.payload_digest),
            (OPERATOR, PROOF),
        ):
            with pytest.raises(ExternalOperationConflict):
                ledger.approve(
                    invalid_scope,
                    idn.operation_id,
                    digest,
                    allow=True,
                    expires_at=time.time() + 100,
                )
        approved = ledger.approve(
            OPERATOR, idn.operation_id, idn.payload_digest, allow=True, expires_at=time.time() + 100
        )
        assert approved.state == OperationState.APPROVED
        assert ledger.claim(SCOPE, idn.operation_id).state == OperationState.EXECUTING


def test_migration_keeps_legacy_running_and_schema_rolls_back(tmp_path):
    path = tmp_path / "legacy.sqlite"
    leases = SQLiteWorkerLeaseStore(path)
    legacy = SQLiteExecutionLedger(path)
    legacy.start(
        ToolExecutionRecord(
            "run", "call", CTX.idempotency_key, "submit", ToolExecutionStatus.RUNNING
        )
    )
    ledger = SQLiteExternalToolLedger(path)
    SQLiteExternalToolLedger(path)
    assert legacy.load(CTX.idempotency_key).status == ToolExecutionStatus.RUNNING
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        with pytest.raises(ExternalOperationConflict, match="legacy"):
            ledger.register(SCOPE, identity(), approval=False)

    broken = tmp_path / "broken.sqlite"
    with closing(sqlite3.connect(broken)) as db, db:
        db.execute("CREATE TABLE external_tool_events (bad TEXT)")
    with pytest.raises(ExternalOperationConflict):
        SQLiteExternalToolLedger(broken)
    with closing(sqlite3.connect(broken)) as db:
        assert db.execute("SELECT name FROM sqlite_schema").fetchall() == [
            ("external_tool_events",),
        ]


def test_sync_agent_routes_allowlisted_tools_through_protocol(storage):
    path, leases, ledger = storage
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            "submit",
            "submit",
            {},
            lambda: pytest.fail("legacy handler used"),
            external=binding(ledger, contract(lambda invocation, arguments: success())),
        )
    )
    agent = Agent(
        provider=None,
        tools=registry,
        execution_ledger=SQLiteExecutionLedger(path),
        checkpoint_store=SQLiteFencedCheckpointStore(path),
    )
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        assert agent._execute_tool("run", "call", "submit", {}) == {"receipt": "accepted"}
        with pytest.raises(ToolOutcomeUnknown, match="bound"):
            agent.execution_ledger.start(
                ToolExecutionRecord(
                    "run", "call", CTX.idempotency_key, "submit", ToolExecutionStatus.RUNNING
                ),
            )
        agent.allowed_tools = frozenset()
        with pytest.raises(ToolError, match="not allowed"):
            agent._execute_tool("run", "new", "submit", {})


def test_async_agent_cancellation_keeps_dispatch_unresolved(storage):
    path, leases, ledger = storage
    registry = AsyncToolRegistry()
    called = threading.Event()
    release = threading.Event()

    def remote(invocation, arguments):
        called.set()
        release.wait(3)
        return success()

    async def unused():
        pytest.fail("legacy handler used")

    registry.register(
        AsyncFunctionTool(
            "submit",
            "submit",
            {},
            unused,
            external=binding(ledger, contract(remote)),
        )
    )
    agent = AsyncAgent(
        provider=None,
        tools=registry,
        execution_ledger=SQLiteExecutionLedger(path),
        checkpoint_store=SQLiteFencedCheckpointStore(path),
    )

    async def run():
        with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
            task = asyncio.create_task(agent._run_tool("run", "call", "submit", {}))
            assert await asyncio.to_thread(called.wait, 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()

    asyncio.run(run())
    assert ledger.load(SCOPE, identity().operation_id).state == OperationState.OUTCOME_UNKNOWN


def test_negative_lookup_never_authorizes_retry_without_quiescence(storage):
    path, leases, ledger = storage
    keys = []

    def dispatch(invocation, arguments):
        keys.append(invocation.target_key)
        return ExternalOutcome(OperationState.OUTCOME_UNKNOWN) if len(keys) == 1 else success()

    runtime = binding(
        ledger,
        contract(
            dispatch, lookup=lambda invocation: ExternalOutcome(OperationState.OUTCOME_UNKNOWN)
        ),
    )
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        for state in ("outcome_unknown", "reconciliation_required"):
            with pytest.raises(ToolOutcomeUnknown, match=state):
                runtime.execute(CTX, "submit", {})
        operation = ledger.load(SCOPE, identity().operation_id)
        with pytest.raises(ValueError, match="quiescence"):
            ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF)
        with pytest.raises(ExternalOperationConflict):
            runtime.authorize_retry(
                OPERATOR,
                operation,
                tool_name="submit",
                evidence=ExternalOutcome(OperationState.OUTCOME_UNKNOWN),
            )
        proof = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)
        new_intent = runtime.authorize_retry(
            OPERATOR, operation, tool_name="submit", evidence=proof
        )
        assert new_intent.state == OperationState.INTENT_RECORDED
        assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
        assert keys[0] == keys[1]
        assert ledger.load(SCOPE, identity().operation_id).attempt == 2


def test_pre_dispatch_cancellation_denial_expiry_and_immutable_audit(storage, monkeypatch):
    import time

    path, leases, ledger = storage
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 300)):
        for call, terminal in (
            ("cancel", OperationState.CANCELLED_BEFORE_DISPATCH),
            ("deny", OperationState.REJECTED),
            ("expire", OperationState.APPROVAL_EXPIRED),
        ):
            context = ToolExecutionContext.create("run", call)
            item = OperationIdentity.create(SCOPE, context, "submit", "v1", "{}", "orders")
            ledger.register(SCOPE, item, approval=True)
            view = ledger.inspect(OPERATOR, item.operation_id)
            if call == "cancel":
                ledger.cancel(OPERATOR, item.operation_id)
            elif call == "deny":
                ledger.approve(
                    OPERATOR, item.operation_id, view.payload_digest, allow=False, expires_at=0
                )
            else:
                ledger.approve(
                    OPERATOR,
                    item.operation_id,
                    view.payload_digest,
                    allow=True,
                    expires_at=time.time() + 10,
                )
                future = time.time() + 20
                with monkeypatch.context() as patch:
                    patch.setattr(time, "time", lambda stamp=future: stamp)
                    assert ledger.claim(SCOPE, item.operation_id) is None
            assert ledger.claim(SCOPE, item.operation_id) is None
            events = ledger.audit(OPERATOR, item.operation_id, after_version=1)
            assert events[-1].state == terminal
            with pytest.raises(ExternalOperationConflict):
                ledger.approve(
                    OPERATOR,
                    item.operation_id,
                    view.payload_digest,
                    allow=True,
                    expires_at=time.time() + 20,
                )
    with closing(sqlite3.connect(path)) as db, db, pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM external_tool_events")


def test_timeout_retains_uncertainty_when_original_call_is_still_in_flight(storage):
    path, leases, ledger = storage
    dispatched, finish = threading.Event(), threading.Event()

    def remote(invocation, arguments):
        dispatched.set()
        finish.wait(2)
        return success()

    runtime = binding(ledger, contract(remote, timeout_seconds=0.05))
    try:
        with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
            with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown"):
                runtime.execute(CTX, "submit", {})
            assert dispatched.is_set()
            with pytest.raises(ToolOutcomeUnknown, match="reconciliation_required"):
                runtime.execute(CTX, "submit", {})
            operation = ledger.load(SCOPE, identity().operation_id)
            assert operation.attempt == 1
            assert operation.result_content is None
    finally:
        finish.set()


def test_migration_failure_rolls_back_all_new_tables(tmp_path, monkeypatch):
    from agent_engineering import external_tool_ledger

    path = tmp_path / "rollback.sqlite"
    SQLiteExecutionLedger(path)
    monkeypatch.setattr(
        external_tool_ledger,
        "_SCHEMA",
        (*external_tool_ledger._SCHEMA, "SELECT no_such_column"),
    )
    with pytest.raises(sqlite3.OperationalError):
        SQLiteExternalToolLedger(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name",
        ).fetchall() == [("tool_executions",)]


def test_payload_and_evidence_are_bounded_and_strict(storage):
    from agent_engineering.models import parse_tool_arguments

    path, leases, ledger = storage
    for malformed in ('{"a": 1, "a": 2}', '{"a": NaN}', "[1]"):
        with pytest.raises((ValueError, TypeError)):
            parse_tool_arguments(malformed)
    attempts = []

    def remote(invocation, arguments):
        attempts.append(invocation)
        return ExternalOutcome(OperationState.SUCCEEDED, PROOF, {"too_long": "x" * 256})

    runtime = binding(ledger, contract(remote, request_limit=32, result_limit=64))
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        for invalid in ({1: "integer key"}, {"large": "x" * 100}, {"a": float("inf")}):
            with pytest.raises(ValueError):
                runtime.execute(CTX, "submit", invalid)
        assert not attempts
        with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown"):
            runtime.execute(CTX, "submit", {})
        assert ledger.load(SCOPE, identity().operation_id).result_content is None


def test_simultaneous_claims_dispatch_once(storage):
    from concurrent.futures import ThreadPoolExecutor

    path, leases, ledger = storage
    owner = leases.acquire("run", "worker", 20)
    arrived = threading.Barrier(2)
    calls = []
    runtime = binding(ledger, contract(lambda request, args: (calls.append(request), success())[1]))

    def attempt():
        with tool_ledger_worker_lease(str(path), owner):
            arrived.wait(3)
            try:
                return runtime.execute(CTX, "submit", {})
            except ToolOutcomeUnknown:
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        outcomes = list(workers.map(lambda unused: attempt(), range(2)))
    assert {"receipt": "accepted"} in outcomes
    assert len(calls) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_public_worker_resume_replays_reconciled_result(storage, asynchronous):
    from agent_engineering.checkpoint import RunStatus
    from agent_engineering.models import Message, ToolCall
    from agent_engineering.worker import AgentWorker, AsyncAgentWorker

    path, leases, ledger = storage
    calls = []
    checkpoint = SQLiteFencedCheckpointStore(path)

    def dispatch(request, arguments):
        calls.append(request.target_key)
        return ExternalOutcome(OperationState.OUTCOME_UNKNOWN)

    runtime = binding(ledger, contract(dispatch, lookup=lambda request: success()))

    def reply(messages):
        if messages[-1].role == "tool":
            assert "accepted" in messages[-1].content
            return Message("assistant", "done")
        return Message("assistant", tool_calls=(ToolCall("call", "submit", {}),))

    class SyncProvider:
        def complete(self, messages, tools=()):
            return reply(messages)

    class AsyncProvider:
        async def complete(self, messages, tools=()):
            return reply(messages)

    async def unused():
        pytest.fail("legacy handler used")

    if asynchronous:
        registry = AsyncToolRegistry()
        registry.register(AsyncFunctionTool("submit", "submit", {}, unused, external=runtime))
        agent = AsyncAgent(provider=AsyncProvider(), tools=registry, checkpoint_store=checkpoint)
        agent.initialize_run("submit", run_id="run")

        async def run():
            with pytest.raises(ToolOutcomeUnknown):
                await AsyncAgentWorker(agent, leases, owner_id="first").resume("run")
            assert checkpoint.load("run").status == RunStatus.RUNNING
            await AsyncAgentWorker(agent, leases, owner_id="second").resume("run")

        asyncio.run(run())
    else:
        registry = ToolRegistry()
        registry.register(FunctionTool("submit", "submit", {}, lambda: None, external=runtime))
        agent = Agent(provider=SyncProvider(), tools=registry, checkpoint_store=checkpoint)
        agent.initialize_run("submit", run_id="run")
        with pytest.raises(ToolOutcomeUnknown):
            AgentWorker(agent, leases, owner_id="first").resume("run")
        assert checkpoint.load("run").status == RunStatus.RUNNING
        AgentWorker(agent, leases, owner_id="second").resume("run")

    completed = checkpoint.load("run")
    assert completed.status == RunStatus.COMPLETED
    assert sum(message.role == "tool" for message in completed.messages) == 1
    assert len(calls) == 1


def test_manual_resolution_of_abandoned_dispatch_is_fenced(storage):
    path, leases, ledger = storage
    owner = leases.acquire("run", "worker", 20)
    idn = identity()
    with tool_ledger_worker_lease(str(path), owner):
        ledger.register(SCOPE, idn, approval=False)
        claim = ledger.claim(SCOPE, idn.operation_id)
        with pytest.raises(ExternalOperationConflict, match="active Worker"):
            ledger.require_manual_review(OPERATOR, idn.operation_id)
    leases.release(owner)
    record = ledger.require_manual_review(OPERATOR, idn.operation_id)
    assert record.state == OperationState.RECONCILIATION_REQUIRED
    outcome = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)
    assert ledger.reconcile(OPERATOR, record, outcome).state == OperationState.FAILED_NO_EFFECT
    with tool_ledger_worker_lease(str(path), owner), pytest.raises(CheckpointLeaseRejected):
        ledger.complete(SCOPE, claim, success())


def test_loopback_target_commit_then_disconnect_is_reconciled(storage):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.error import URLError
    from urllib.request import Request, urlopen

    path, leases, ledger = storage
    applied = set()
    writes = []

    class Target(BaseHTTPRequestHandler):
        def do_POST(self):
            key = self.headers["Idempotency-Key"]
            writes.append(key)
            applied.add(key)
            self.close_connection = True  # Target applied before the response was lost.

        def do_GET(self):
            key = self.headers["Idempotency-Key"]
            self.send_response(200 if key in applied else 404)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Target) as server:
        listener = threading.Thread(target=server.serve_forever, daemon=True)
        listener.start()
        address = f"http://127.0.0.1:{server.server_port}"

        def dispatch(invocation, arguments):
            request = Request(
                address, method="POST", headers={"Idempotency-Key": invocation.target_key}
            )
            with urlopen(request, timeout=invocation.timeout_seconds):
                return success()

        def lookup(invocation):
            request = Request(address, headers={"Idempotency-Key": invocation.target_key})
            try:
                with urlopen(request, timeout=invocation.timeout_seconds):
                    return success()
            except URLError:
                return ExternalOutcome(OperationState.OUTCOME_UNKNOWN)

        runtime = binding(ledger, contract(dispatch, lookup=lookup))
        try:
            with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
                with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown"):
                    runtime.execute(CTX, "submit", {})
                assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
        finally:
            server.shutdown()
            listener.join(3)
    assert len(writes) == len(applied) == 1


def test_failure_before_intent_commit_does_not_contact_target(storage, monkeypatch):
    path, leases, ledger = storage

    def failed_audit(*args, **kwargs):
        raise sqlite3.OperationalError("injected failure after intent insert")

    runtime = binding(ledger, contract(lambda *args: pytest.fail("target called without intent")))
    monkeypatch.setattr(ledger, "_audit", failed_audit)
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        with pytest.raises(sqlite3.OperationalError, match="injected failure"):
            runtime.execute(CTX, "submit", {})
    assert ledger.load(SCOPE, identity().operation_id) is None


def test_terminal_remote_rejection_replays_no_dispatch(storage):
    from agent_engineering.execution import ToolExecutionPreviouslyFailed

    path, leases, ledger = storage
    calls = []

    def rejected(invocation, arguments):
        calls.append(invocation)
        return ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)

    runtime = binding(ledger, contract(rejected))
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 20)):
        for _ in range(2):
            with pytest.raises(ToolExecutionPreviouslyFailed, match="failed_no_effect"):
                runtime.execute(CTX, "submit", {})
    assert len(calls) == 1


@pytest.mark.parametrize("source", ["lookup", "manual"])
def test_confirmed_no_effect_requires_authorized_retry_with_same_identity(storage, source):
    from agent_engineering.execution import ToolExecutionPreviouslyFailed

    path, leases, ledger = storage
    proof = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)
    requests = []

    def dispatch(request, arguments):
        requests.append((request.operation_id, request.target_key, arguments))
        return ExternalOutcome(OperationState.OUTCOME_UNKNOWN) if len(requests) == 1 else success()

    def lookup(request):
        assert (request.operation_id, request.target_key) == requests[0][:2]
        return proof

    runtime = binding(ledger, contract(dispatch, lookup=lookup if source == "lookup" else None))
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 30)):
        with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown"):
            runtime.execute(CTX, "submit", {})
        operation_id = requests[0][0]
        if source == "manual":
            record = ledger.require_manual_review(OPERATOR, operation_id)
            ledger.reconcile(OPERATOR, record, proof)
        for _ in range(2):
            with pytest.raises(ToolExecutionPreviouslyFailed, match="failed_no_effect"):
                runtime.execute(CTX, "submit", {})
        observed = ledger.load(SCOPE, operation_id)
        assert observed.state == OperationState.FAILED_NO_EFFECT
        assert len(requests) == 1
        with pytest.raises(ExternalOperationConflict, match="authorized"):
            runtime.authorize_retry(SCOPE, observed, tool_name="submit", evidence=proof)
        with pytest.raises(ExternalOperationConflict, match="does not match"):
            runtime.authorize_retry(
                OPERATOR,
                observed,
                tool_name="submit",
                evidence=replace(proof, evidence_digest="f" * 64),
            )
        intent = runtime.authorize_retry(OPERATOR, observed, tool_name="submit", evidence=proof)
        assert intent.operation_id == operation_id
        assert intent.attempt == 1
        assert intent.retention_expires_at == observed.retention_expires_at
        with pytest.raises(ExternalOperationConflict, match="retry unavailable"):
            runtime.authorize_retry(OPERATOR, observed, tool_name="submit", evidence=proof)
        assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
        finished = ledger.load(SCOPE, operation_id)
        assert finished.attempt == 2
        assert finished.retention_expires_at == observed.retention_expires_at
    assert requests == [requests[0], requests[0]]


@pytest.mark.parametrize("expiry_point", ["before_lookup", "during_lookup", "before_claim"])
def test_retention_expiry_blocks_key_recovery_and_retry(storage, monkeypatch, expiry_point):
    import time

    path, leases, ledger = storage
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    dispatches, lookups = [], []
    proof = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)

    def dispatch(request, arguments):
        dispatches.append(request)
        return ExternalOutcome(OperationState.OUTCOME_UNKNOWN)

    def lookup(request):
        lookups.append(request)
        if expiry_point == "during_lookup":
            clock[0] += 10
        return proof

    adapter = contract(dispatch, lookup=lookup, retention_seconds=10)
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 120)):
        with pytest.raises(ToolOutcomeUnknown, match="outcome_unknown"):
            binding(ledger, adapter).execute(CTX, "submit", {})
        operation_id = dispatches[0].operation_id
        deadline = clock[0] + 10
        reopened = SQLiteExternalToolLedger(path)
        runtime = binding(reopened, adapter)
        observed = reopened.load(SCOPE, operation_id)
        assert (observed.retention_seconds, observed.retention_expires_at) == (10, deadline)
        with pytest.raises(ExternalOperationConflict, match="retention conflict"):
            binding(reopened, replace(adapter, retention_seconds=20)).execute(CTX, "submit", {})
        if expiry_point == "before_claim":
            record = reopened.require_manual_review(OPERATOR, operation_id)
            record = reopened.reconcile(OPERATOR, record, proof)
            runtime.authorize_retry(OPERATOR, record, tool_name="submit", evidence=proof)
        if expiry_point != "during_lookup":
            clock[0] = deadline
        with pytest.raises(ToolOutcomeUnknown, match="expired or unverified"):
            runtime.execute(CTX, "submit", {})
        assert len(lookups) == (1 if expiry_point == "during_lookup" else 0)
        assert len(dispatches) == 1
        record = reopened.require_manual_review(OPERATOR, operation_id)
        assert record.state == OperationState.RECONCILIATION_REQUIRED
        assert record.attempt == 1
        (event,) = reopened.audit(OPERATOR, operation_id, after_version=record.version - 1)
        assert event.state == OperationState.RECONCILIATION_REQUIRED
        assert event.recorded_at == deadline
        confirmed = reopened.reconcile(OPERATOR, record, proof)
        assert confirmed.state == OperationState.FAILED_NO_EFFECT
        with pytest.raises(ExternalOperationConflict, match="expired or unverified"):
            runtime.authorize_retry(OPERATOR, confirmed, tool_name="submit", evidence=proof)


def test_v1_upgrade_preserves_prior_dispatch_without_inventing_retention(tmp_path):
    from agent_engineering import external_tool_ledger

    path = tmp_path / "v1.sqlite"
    leases = SQLiteWorkerLeaseStore(path)
    old = identity()
    with closing(sqlite3.connect(path)) as db, db:
        for statement in external_tool_ledger._SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO external_tool_schema VALUES (1, 1)")
        db.execute(
            """INSERT INTO external_tool_operations
               (operation_id, tenant_id, actor_id, run_id, tool_call_id, tool_name,
                contract_version, target_key, payload_digest, state, version, attempt,
                approval_required, approval_policy_version, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'outcome_unknown', 1, 1, 0, 'v1', 10, 20)""",
            (
                old.operation_id,
                SCOPE.tenant_id,
                SCOPE.actor_id,
                SCOPE.run_id,
                CTX.tool_call_id,
                old.tool_name,
                old.contract_version,
                old.target_key,
                old.payload_digest,
            ),
        )
    ledger = SQLiteExternalToolLedger(path)

    def never(*args):
        pytest.fail("unknown retention must not contact the target")

    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 30)):
        runtime = binding(ledger, contract(never, lookup=never))
        with pytest.raises(ToolOutcomeUnknown, match="expired or unverified"):
            runtime.execute(CTX, "submit", {})
        preserved = ledger.load(SCOPE, old.operation_id)
        assert preserved.attempt == 1
        assert preserved.retention_seconds == 60
        assert preserved.retention_expires_at is None
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT version FROM external_tool_schema").fetchone() == (2,)


def test_approved_operation_retry_requires_fresh_approval(storage):
    import time

    from agent_engineering.execution import ToolExecutionPreviouslyFailed

    path, leases, ledger = storage
    requests = []
    proof = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)

    def dispatch(request, arguments):
        requests.append(request)
        return proof if len(requests) == 1 else success()

    runtime = replace(
        binding(ledger, contract(dispatch)), approval_required=lambda scope, name: True
    )
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 30)):
        with pytest.raises(ToolOutcomeUnknown, match="awaiting_approval"):
            runtime.execute(CTX, "submit", {})
        operation_id = identity().operation_id
        view = ledger.inspect(OPERATOR, operation_id)
        ledger.approve(
            OPERATOR, operation_id, view.payload_digest, allow=True, expires_at=time.time() + 30
        )
        with pytest.raises(ToolExecutionPreviouslyFailed, match="failed_no_effect"):
            runtime.execute(CTX, "submit", {})
        confirmed = ledger.load(SCOPE, operation_id)
        intent = runtime.authorize_retry(OPERATOR, confirmed, tool_name="submit", evidence=proof)
        assert intent.state == OperationState.AWAITING_APPROVAL
        with pytest.raises(ToolOutcomeUnknown, match="awaiting_approval"):
            runtime.execute(CTX, "submit", {})
        assert len(requests) == 1
        ledger.approve(
            OPERATOR, operation_id, view.payload_digest, allow=True, expires_at=time.time() + 30
        )
        assert runtime.execute(CTX, "submit", {}) == {"receipt": "accepted"}
    assert requests[0] == requests[1]


@pytest.mark.parametrize("entry", ["approval", "worker_waiting", "worker_approved", "operator"])
def test_expired_approval_gated_retry_can_be_manually_reconciled(storage, monkeypatch, entry):
    import time

    from agent_engineering.execution import ToolExecutionPreviouslyFailed

    path, leases, ledger = storage
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    dispatches, lookups = [], []
    proof = ExternalOutcome(OperationState.FAILED_NO_EFFECT, PROOF, quiescent=True)

    def dispatch(request, arguments):
        dispatches.append(request)
        return proof

    def lookup(request):
        lookups.append(request)
        return proof

    runtime = replace(
        binding(ledger, contract(dispatch, lookup=lookup, retention_seconds=10)),
        approval_required=lambda scope, name: True,
    )
    with tool_ledger_worker_lease(str(path), leases.acquire("run", "worker", 120)):
        with pytest.raises(ToolOutcomeUnknown, match="awaiting_approval"):
            runtime.execute(CTX, "submit", {})
        operation_id = identity().operation_id
        payload_digest = ledger.inspect(OPERATOR, operation_id).payload_digest

        def approve():
            return ledger.approve(
                OPERATOR,
                operation_id,
                payload_digest,
                allow=True,
                expires_at=clock[0] + 30,
            )

        assert approve().state == OperationState.APPROVED
        with pytest.raises(ToolExecutionPreviouslyFailed, match="failed_no_effect"):
            runtime.execute(CTX, "submit", {})
        confirmed = ledger.load(SCOPE, operation_id)
        pending = runtime.authorize_retry(OPERATOR, confirmed, tool_name="submit", evidence=proof)
        assert pending.state == OperationState.AWAITING_APPROVAL
        if entry == "worker_approved":
            pending = approve()
            assert pending.state == OperationState.APPROVED

        clock[0] = pending.retention_expires_at
        if entry == "approval":
            assert approve().state == OperationState.RECONCILIATION_REQUIRED
        elif entry == "operator":
            assert ledger.require_manual_review(OPERATOR, operation_id).state == (
                OperationState.RECONCILIATION_REQUIRED
            )
        with pytest.raises(ToolOutcomeUnknown, match="expired or unverified"):
            runtime.execute(CTX, "submit", {})

        review = ledger.require_manual_review(OPERATOR, operation_id)
        assert review.state == OperationState.RECONCILIATION_REQUIRED
        assert review.attempt == 1
        (event,) = ledger.audit(OPERATOR, operation_id, after_version=pending.version)
        assert event.state == OperationState.RECONCILIATION_REQUIRED
        assert event.recorded_at == clock[0]
        assert event.actor_id == (
            OPERATOR.actor_id if entry in ("approval", "operator") else SCOPE.actor_id
        )
        assert ledger.reconcile(OPERATOR, review, proof).state == OperationState.FAILED_NO_EFFECT
        with pytest.raises(ExternalOperationConflict, match="expired or unverified"):
            runtime.authorize_retry(
                OPERATOR,
                ledger.load(SCOPE, operation_id),
                tool_name="submit",
                evidence=proof,
            )
    assert len(dispatches) == 1
    assert not lookups
