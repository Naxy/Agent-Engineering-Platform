import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from agent_engineering.authorization import SQLiteAuthorizationStore
from agent_engineering.queue import SQLiteRunQueue


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "queue.sqlite"
    queue = SQLiteRunQueue(path)
    for tenant, owner in (("one", "service"), ("two", "other")):
        queue.submit(tenant, tenant, tenant_id=tenant, submitted_by=owner, max_outstanding=10)
    queue.submit("peer", "task", tenant_id="one", submitted_by="other", max_outstanding=10)
    store = SQLiteAuthorizationStore(path)
    for tenant in ("one", "two"):
        store.add_tenant(tenant)
    store.set_principal("admin", "human")
    store.set_principal("service", "service")
    store.set_membership("one", "admin")
    store.set_membership("one", "service")
    return path


def create_grant(store, *, scope="owner", run_id=None, action="status"):
    return store.create_grant(
        "one",
        grantor_id="admin",
        grantee_id="service",
        action=action,
        scope_kind=scope,
        scope_run_id=run_id,
    )


def allows(store, grant, *, run_id="one", action="status"):
    return store.allows("one", grant, principal_id="service", action=action, run_id=run_id)


def test_restart_revocation_and_regrant(database):
    store = SQLiteAuthorizationStore(database)
    grant = create_grant(store)
    created = store.current_version()
    reopened = SQLiteAuthorizationStore(database)
    assert allows(reopened, grant)
    assert not allows(reopened, grant, run_id="two")
    assert not allows(reopened, grant, run_id="peer")
    assert not allows(reopened, grant, action="cancel")
    assert not reopened.allows("two", grant, principal_id="service", action="status", run_id="two")
    revoked = reopened.revoke_grant("one", grant, actor_id="admin")
    assert revoked == created + 1
    assert reopened.revoke_grant("one", grant, actor_id="admin") == revoked
    assert reopened.current_version() == revoked
    replacement = create_grant(reopened)
    assert replacement != grant
    assert not allows(reopened, grant)
    assert allows(reopened, replacement)
    assert reopened.grant_effective_at("one", grant, created)
    assert not reopened.grant_effective_at("one", grant, revoked)
    reopened.set_membership("one", "service", "disabled")
    assert not allows(reopened, replacement)
    reopened.set_membership("one", "service")
    assert allows(reopened, replacement)
    assert not allows(reopened, grant)
    reopened.set_principal("service", "service", "disabled")
    assert not allows(reopened, replacement)
    with pytest.raises(PermissionError):
        create_grant(reopened)
    assert SQLiteRunQueue(database).load("one") is not None


def test_scopes_actions_and_membership_constraints(database):
    store = SQLiteAuthorizationStore(database)
    start = store.current_version()
    for scope, run_id, action in (
        ("run", "two", "status"),
        ("run", None, "status"),
        ("tenant", "one", "status"),
        ("owner", None, "submit"),
        ("tenant", None, "unknown"),
    ):
        with pytest.raises(sqlite3.IntegrityError):
            create_grant(store, scope=scope, run_id=run_id, action=action)
    with pytest.raises(sqlite3.IntegrityError):
        store.set_membership("two", "missing")
    assert store.current_version() == start
    for scope, run_id in (("owner", None), ("tenant", None), ("run", "one")):
        assert allows(store, create_grant(store, scope=scope, run_id=run_id))
        with pytest.raises(sqlite3.IntegrityError):
            create_grant(store, scope=scope, run_id=run_id)
        assert allows(
            store, create_grant(store, scope=scope, run_id=run_id, action="result"), action="result"
        )
    grant = create_grant(store, scope="tenant", action="submit")
    assert allows(store, grant, action="submit", run_id=None)
    assert not allows(store, grant, action="submit")


@pytest.mark.parametrize("scope", ("owner", "run", "tenant"))
@pytest.mark.parametrize(
    ("action", "permitted"),
    (
        ("submit", {"tenant"}),
        ("status", {"owner", "run", "tenant"}),
        ("result", {"owner", "run", "tenant"}),
        ("cancel", {"owner", "run"}),
        ("resume", {"owner", "run"}),
        ("external_query", {"owner", "run"}),
        ("external_approve", {"run"}),
        ("external_reconcile", {"run"}),
        ("external_retry", {"run"}),
        ("external_execute", {"run"}),
    ),
)
def test_action_scope_matrix(database, action, permitted, scope):
    store = SQLiteAuthorizationStore(database)
    version = store.current_version()
    params = {"action": action, "scope": scope, "run_id": "peer" if scope == "run" else None}
    if scope not in permitted:
        with pytest.raises(sqlite3.IntegrityError, match="scope not permitted for action"):
            create_grant(store, **params)
        assert store.current_version() == version
        with closing(sqlite3.connect(database)) as db:
            for table in ("authorization_policy_versions", "authorization_change_audit"):
                assert db.execute(f"SELECT MAX(version) FROM {table}").fetchone() == (version,)
        return
    grant = create_grant(store, **params)
    assert store.current_version() == version + 1
    if action == "submit":
        assert allows(store, grant, action=action, run_id=None)
        assert not allows(store, grant, action=action, run_id="one")
    else:
        assert allows(store, grant, action=action, run_id="one") == (scope != "run")
        assert allows(store, grant, action=action, run_id="peer") == (scope != "owner")
        assert not allows(store, grant, action=action, run_id="two")
        assert not allows(store, grant, action=action, run_id=None)


def test_reopen_applies_scope_policy_to_existing_database(database):
    store = SQLiteAuthorizationStore(database)
    read_grant = create_grant(store, scope="tenant")
    # Simulate a database populated by the earlier C1 draft.
    with closing(sqlite3.connect(database)) as db:
        db.execute("DROP TRIGGER authorization_grant_scope_insert")
    old_grant = create_grant(store, scope="tenant", action="external_execute")
    version = store.current_version()

    reopened = SQLiteAuthorizationStore(database)
    assert allows(reopened, read_grant, run_id="peer")
    assert not allows(reopened, old_grant, action="external_execute")
    assert reopened.grant_effective_at("one", old_grant, version)
    assert reopened.current_version() == version
    with pytest.raises(sqlite3.IntegrityError, match="scope not permitted for action"):
        create_grant(reopened, scope="tenant", action="external_retry")
    assert reopened.revoke_grant("one", old_grant, actor_id="admin") == version + 1
    assert not reopened.grant_effective_at("one", old_grant, version + 1)


def test_concurrent_duplicate_has_one_committed_version(database):
    start = SQLiteAuthorizationStore(database).current_version()
    barrier = Barrier(2)

    def attempt():
        store = SQLiteAuthorizationStore(database)
        barrier.wait(timeout=10)
        try:
            return create_grant(store, scope="run", run_id="one")
        except sqlite3.IntegrityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sum(result is not None for result in results) == 1
    assert SQLiteAuthorizationStore(database).current_version() == start + 1


def test_audit_failure_rolls_back_and_history_rejects_replacement(database):
    store = SQLiteAuthorizationStore(database)
    grant = create_grant(store)
    version = store.current_version()
    with closing(sqlite3.connect(database)) as db:
        db.execute("""
            CREATE TRIGGER fail_audit BEFORE INSERT ON authorization_change_audit
            BEGIN SELECT RAISE(ABORT, 'test audit failure'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="test audit failure"):
            store.revoke_grant("one", grant, actor_id="admin")
        db.execute("DROP TRIGGER fail_audit")
        assert db.execute("SELECT max(version) FROM authorization_policy_versions").fetchone() == (
            version,
        )
        assert store.current_version() == version
        assert allows(store, grant)
        for recursive in (0, 1):
            db.execute(f"PRAGMA recursive_triggers = {recursive}")
            for sql in (
                "INSERT OR REPLACE INTO authorization_policy_versions VALUES (0, 'initialize')",
                "UPDATE authorization_policy_versions SET version = 100 WHERE version = 0",
                "DELETE FROM authorization_policy_versions WHERE version = 0",
                "INSERT OR REPLACE INTO authorization_current_policy VALUES (1, 0)",
                "UPDATE authorization_current_policy SET version = version + 2",
                "UPDATE authorization_current_policy SET version = version + 1",
                "DELETE FROM authorization_current_policy",
                "DELETE FROM authorization_change_audit",
                "UPDATE authorization_change_audit SET actor_id = NULL",
                "INSERT OR REPLACE INTO authorization_change_audit "
                "SELECT * FROM authorization_change_audit",
                "INSERT OR REPLACE INTO authorization_grants SELECT * FROM authorization_grants",
                "UPDATE authorization_grants SET action = 'cancel'",
                "DELETE FROM authorization_grants",
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    db.execute(sql)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert allows(SQLiteAuthorizationStore(database), grant)
