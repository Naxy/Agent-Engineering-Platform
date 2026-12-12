import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_engineering import (
    AsyncAgent,
    AsyncAgentWorker,
    AsyncRunDispatcher,
    AsyncToolRegistry,
    Message,
    SQLiteWorkerLeaseStore,
)
from agent_engineering.authorization import SQLiteAuthorizationStore
from agent_engineering.run_host_json import RunHostJsonAdapter


def call(adapter, method, *, actor="alice", permissions=None, tenant=None, **params):
    frame = {
        "principal": {
            "actor": actor, "permissions": [method] if permissions is None else permissions,
        },
        "request": {"version": 1, "id": "call", "method": method, "params": params},
    }
    if tenant is not None:
        frame["principal"]["tenant"] = tenant
    return json.loads(adapter.handle(json.dumps(frame).encode()))


def dispatcher_for(host, database, provider):
    agent = AsyncAgent(
        provider=provider, tools=AsyncToolRegistry(), checkpoint_store=host.checkpoints,
    )
    worker = AsyncAgentWorker(agent, SQLiteWorkerLeaseStore(database))
    return AsyncRunDispatcher(
        queue=host.queue, agent=agent, worker=worker, owner_id="test-host",
        enable_interventions=True,
    )


def test_scoped_submit_and_result_survive_separate_host_process_state(tmp_path):
    database = tmp_path / "durable.db"
    host = RunHostJsonAdapter(database)
    submitted = call(host, "submit", run_id="run-1", input="你好")
    assert submitted["result"]["status"] == "pending"
    assert call(host, "submit", run_id="run-1", input="你好") == submitted
    assert call(host, "submit", run_id="run-1", input="different")["error"] == "conflict"
    assert call(host, "status", run_id="run-1", actor="bob")["error"] == "not_found"
    assert call(host, "cancel", run_id="run-1", permissions=["status"])["error"] == "forbidden"
    assert call(host, "submit", run_id="bad/path", input="example")["error"] == "invalid_params"
    assert call(host, "result", run_id="run-1")["result"] is None

    class Provider:
        async def complete(self, messages, tools=()):
            return Message("assistant", messages[-1].content + "！")

    restarted = RunHostJsonAdapter(database)
    outcome = asyncio.run(dispatcher_for(restarted, database, Provider()).run_once())
    assert outcome.agent_result is not None
    assert call(host, "status", run_id="run-1")["result"]["status"] == "completed"
    assert call(host, "result", run_id="run-1")["result"] == {"run_id": "run-1", "output": "你好！"}
    assert call(host, "cancel", run_id="run-1")["error"] == "conflict"


def test_cancel_pending_is_idempotent_and_never_claimed(tmp_path):
    host = RunHostJsonAdapter(tmp_path / "durable.db")
    call(host, "submit", run_id="cancel-me", input="discard")
    cancelled = call(host, "cancel", run_id="cancel-me")
    assert cancelled["result"]["status"] == "cancelled"
    assert call(host, "cancel", run_id="cancel-me") == cancelled
    assert call(host, "result", run_id="cancel-me")["error"] == "conflict"
    assert host.queue.claim("worker", 10) is None


def test_cancel_claimed_stops_at_safe_boundary(tmp_path):
    async def scenario():
        database = tmp_path / "durable.db"
        host = RunHostJsonAdapter(database)
        entered = asyncio.Event()
        release = asyncio.Event()

        class Provider:
            async def complete(self, messages, tools=()):
                entered.set()
                await release.wait()
                return Message("assistant", "completed call")

        dispatcher = dispatcher_for(host, database, Provider())
        call(host, "submit", run_id="running", input="go")
        running = asyncio.create_task(dispatcher.run_once())
        await asyncio.wait_for(entered.wait(), timeout=3)
        assert call(host, "cancel", run_id="running")["result"]["status"] == "cancelling"
        release.set()
        outcome = await asyncio.wait_for(running, timeout=3)
        assert outcome.task.last_error == "RunCancelledError"
        assert outcome.agent_result is None
        assert call(host, "status", run_id="running")["result"]["status"] == "cancelled"
        assert await dispatcher.run_once() is None

    asyncio.run(scenario())


def test_worker_reclaim_finalizes_expired_cancellation(tmp_path):
    host = RunHostJsonAdapter(tmp_path / "durable.db")
    call(host, "submit", run_id="abandoned", input="go")
    lease = host.queue.claim("abandoned", 5, now=time.time())
    assert call(host, "cancel", run_id="abandoned")["result"]["status"] == "cancelling"
    assert host.queue.claim("second", 5, now=lease.lease_expires_at + 1) is None
    assert call(host, "status", run_id="abandoned")["result"]["status"] == "cancelled"


def test_tenant_quota_is_atomic_across_hosts_and_keeps_idempotency(tmp_path):
    database = tmp_path / "tenants.db"
    hosts = [RunHostJsonAdapter(database), RunHostJsonAdapter(database)]
    team = {"id": "team-a", "max_outstanding": 1}

    def submit(index):
        return call(hosts[index], "submit", tenant=team, run_id=f"run-{index}", input="a")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert sum(result.get("error") == "tenant_quota_exceeded" for result in results) == 1
    accepted = next(result["result"]["run_id"] for result in results if "result" in result)
    host = hosts[0]
    other = {"id": "team-b", "max_outstanding": 1}
    assert call(host, "status", tenant=other, run_id=accepted)["error"] == "not_found"
    assert call(host, "cancel", tenant=other, run_id=accepted)["error"] == "not_found"
    assert call(host, "status", run_id=accepted)["error"] == "not_found"
    assert call(host, "submit", tenant=other, run_id=accepted, input="b")["result"]
    assert call(host, "submit", actor="peer", tenant=team, run_id=accepted, input="a")["result"]
    assert call(host, "submit", actor="peer", tenant=team, run_id=accepted, input="b")[
        "error"
    ] == "conflict"
    assert call(host, "cancel", actor="peer", tenant=team, run_id=accepted)["result"]["status"] == (
        "cancelled"
    )
    assert call(host, "submit", tenant=team, run_id="after-cancel", input="a")["result"]


def test_legacy_run_namespace_remains_separate_from_enabled_tenants(tmp_path):
    host = RunHostJsonAdapter(tmp_path / "tenants.db")
    assert call(host, "submit", run_id="same", input="legacy")["result"]
    tenant = {"id": "alice", "max_outstanding": 1}
    assert call(host, "status", tenant=tenant, run_id="same")["error"] == "not_found"
    assert call(host, "submit", tenant=tenant, run_id="same", input="tenant")["result"]


def test_trusted_tenant_objects_require_owner_and_keep_legacy_rows_isolated(tmp_path):
    database = tmp_path / "owned.db"
    host = RunHostJsonAdapter(database)
    store = SQLiteAuthorizationStore(database)
    for tenant in ("team-a", "team-b"):
        store.add_tenant(tenant)
    for actor in ("alice", "peer"):
        store.set_principal(actor, "human")
        store.set_membership("team-a", actor)
    store.set_membership("team-b", "alice")
    team = {"id": "team-a", "max_outstanding": 5}
    assert call(host, "submit", tenant=team, run_id="older", input="legacy")["result"]

    def trusted(method, actor="alice", tenant="team-a", run_id="same", **fields):
        return json.loads(host.dispatch(
            "test", method, {"run_id": run_id, **fields}, actor, tenant, 5, trusted=True,
        ))

    assert trusted("status", run_id="older")["error"] == "not_found"
    assert trusted("submit", run_id="older", input="legacy")["error"] == "not_found"
    first = trusted("submit", input="owned")
    assert first["result"]["status"] == "pending"
    assert trusted("submit", input="owned") == first
    host = RunHostJsonAdapter(database)
    for method in ("status", "result", "cancel"):
        missing = trusted(method, run_id="missing")
        assert trusted(method, actor="peer") == missing
        assert trusted(method, tenant="team-b") == missing
    assert trusted("submit", actor="peer", input="owned")["error"] == "not_found"
    assert trusted("submit", actor="peer", input="different")["error"] == "not_found"
    assert trusted("submit", actor="peer", run_id="other", input="peer")["result"]
    assert trusted("submit", tenant="team-b", input="elsewhere")["result"]
    assert trusted("status")["result"]["status"] == "pending"
    assert trusted("result")["result"] is None
    assert trusted("cancel")["result"]["status"] == "cancelled"
    assert trusted("cancel")["result"]["status"] == "cancelled"
    assert call(host, "status", tenant=team, run_id="older")["result"]["status"] == "pending"
    assert call(host, "status", tenant=team, run_id="other")["error"] == "not_found"
    assert call(host, "submit", tenant=team, run_id="other", input="peer")["error"] == "not_found"


def test_trusted_concurrent_submit_binds_exactly_one_owner(tmp_path):
    database = tmp_path / "race.db"
    hosts = [RunHostJsonAdapter(database), RunHostJsonAdapter(database)]
    store = SQLiteAuthorizationStore(database)
    store.add_tenant("team")
    for actor in ("actor-0", "actor-1"):
        store.set_principal(actor, "human")
        store.set_membership("team", actor)

    def submit(index):
        return json.loads(hosts[index].dispatch(
            "test", "submit", {"run_id": "same", "input": "shared"},
            f"actor-{index}", "team", 10, trusted=True,
        ))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert sum("result" in response for response in results) == 1
    assert sum(response.get("error") == "not_found" for response in results) == 1


def test_service_submit_revocation_serializes_with_queue_write(tmp_path, monkeypatch):
    """A revocation cannot commit between authorization and the protected insert."""
    import sqlite3
    from contextlib import closing
    from threading import Event

    database = tmp_path / "service-race.db"
    host = RunHostJsonAdapter(database)
    store = SQLiteAuthorizationStore(database)
    store.add_tenant("team")
    for actor, kind in (("admin", "human"), ("bot", "service")):
        store.set_principal(actor, kind)
        store.set_membership("team", actor)
    grant = store.create_grant(
        "team", grantor_id="admin", grantee_id="bot",
        action="submit", scope_kind="tenant",
    )
    entered, release = Event(), Event()
    original = host.queue.submit

    def paused_submit(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def submit(identifier):
        return json.loads(host.dispatch(
            "test", "submit", {"run_id": identifier, "input": "work"},
            "bot", "team", 5, trusted=True, principal_kind="service",
        ))

    def probe_writer():
        with closing(sqlite3.connect(database, timeout=0)) as connection:
            with pytest.raises(sqlite3.OperationalError) as error:
                connection.execute("BEGIN IMMEDIATE")
            assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY

    monkeypatch.setattr(host.queue, "submit", paused_submit)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(submit, "before")
        try:
            assert entered.wait(5)
            pool.submit(probe_writer).result(timeout=5)
            revoked = pool.submit(store.revoke_grant, "team", grant, actor_id="admin")
        finally:
            release.set()
        assert pending.result(timeout=10)["result"]["status"] == "pending"
        revoked.result(timeout=10)
    assert submit("after")["error"] == "not_found"
