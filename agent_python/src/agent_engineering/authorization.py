"""Phase 11.3-C1 authorization storage for trusted deployment code."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

# Used both by the insert guard and by current authorization decisions. The
# guard also applies to databases initialized before the scope policy existed.
_ALLOWED_SCOPE = """
    CASE
        WHEN {row}.action = 'submit' THEN {row}.scope_kind = 'tenant'
        WHEN {row}.action IN ('status', 'result')
            THEN {row}.scope_kind IN ('owner', 'run', 'tenant')
        WHEN {row}.action IN ('cancel', 'resume', 'external_query')
            THEN {row}.scope_kind IN ('owner', 'run')
        WHEN {row}.action IN (
            'external_approve', 'external_reconcile', 'external_retry', 'external_execute'
        ) THEN {row}.scope_kind = 'run'
        ELSE 0
    END
"""

_SCHEMA = (
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_authorization_run_scope
       ON agent_run_queue_tenants(tenant_id, run_id)""",
    """CREATE TABLE IF NOT EXISTS authorization_tenants (
           tenant_id TEXT PRIMARY KEY NOT NULL CHECK (trim(tenant_id) <> '')
       )""",
    """CREATE TABLE IF NOT EXISTS authorization_principals (
           principal_id TEXT PRIMARY KEY NOT NULL CHECK (trim(principal_id) <> ''),
           kind TEXT NOT NULL CHECK (kind IN ('human', 'service')),
           state TEXT NOT NULL CHECK (state IN ('active', 'disabled'))
       )""",
    """CREATE TABLE IF NOT EXISTS authorization_memberships (
           tenant_id TEXT NOT NULL REFERENCES authorization_tenants,
           principal_id TEXT NOT NULL REFERENCES authorization_principals,
           state TEXT NOT NULL CHECK (state IN ('active', 'disabled')),
           PRIMARY KEY (tenant_id, principal_id)
       )""",
    """CREATE TABLE IF NOT EXISTS authorization_policy_versions (
           version INTEGER PRIMARY KEY CHECK (version >= 0),
           change_type TEXT NOT NULL CHECK (change_type IN (
               'initialize', 'tenant_added', 'principal_changed', 'membership_changed',
               'grant_created', 'grant_revoked'
           )),
           CHECK ((version = 0) = (change_type = 'initialize'))
       )""",
    """CREATE TABLE IF NOT EXISTS authorization_current_policy (
           singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
           version INTEGER NOT NULL REFERENCES authorization_policy_versions
       )""",
    """CREATE TABLE IF NOT EXISTS authorization_grants (
           grant_id TEXT PRIMARY KEY NOT NULL CHECK (trim(grant_id) <> ''),
           tenant_id TEXT NOT NULL,
           grantee_id TEXT NOT NULL,
           grantor_id TEXT NOT NULL,
           action TEXT NOT NULL CHECK (action IN (
               'submit', 'status', 'result', 'cancel', 'resume',
               'external_query', 'external_approve', 'external_reconcile', 'external_retry',
               'external_execute'
           )),
           scope_kind TEXT NOT NULL CHECK (scope_kind IN ('owner', 'run', 'tenant')),
           scope_run_id TEXT,
           created_version INTEGER NOT NULL REFERENCES authorization_policy_versions,
           revoked_version INTEGER REFERENCES authorization_policy_versions,
           CHECK (created_version > 0),
           CHECK (revoked_version IS NULL OR revoked_version > created_version),
           CHECK ((scope_kind = 'run') = (scope_run_id IS NOT NULL)),
           FOREIGN KEY (tenant_id, grantee_id) REFERENCES authorization_memberships,
           FOREIGN KEY (tenant_id, grantor_id) REFERENCES authorization_memberships,
           FOREIGN KEY (tenant_id, scope_run_id)
               REFERENCES agent_run_queue_tenants(tenant_id, run_id)
       )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_authorization_active_run_grant
       ON authorization_grants(tenant_id, grantee_id, action, scope_run_id)
       WHERE revoked_version IS NULL AND scope_kind = 'run'""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_authorization_active_general_grant
       ON authorization_grants(tenant_id, grantee_id, action, scope_kind)
       WHERE revoked_version IS NULL AND scope_kind IN ('owner', 'tenant')""",
    """CREATE TABLE IF NOT EXISTS authorization_change_audit (
           version INTEGER PRIMARY KEY CHECK (version > 0)
               REFERENCES authorization_policy_versions,
           tenant_id TEXT REFERENCES authorization_tenants,
           principal_id TEXT REFERENCES authorization_principals,
           actor_id TEXT REFERENCES authorization_principals,
           grant_id TEXT REFERENCES authorization_grants
       )""",
)

_GUARDS = (
    f"""CREATE TRIGGER IF NOT EXISTS authorization_grant_scope_insert
        BEFORE INSERT ON authorization_grants
        WHEN NOT ({_ALLOWED_SCOPE.format(row="NEW")})
        BEGIN SELECT RAISE(ABORT, 'scope not permitted for action'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_version_insert
       BEFORE INSERT ON authorization_policy_versions
       WHEN NEW.version <> COALESCE(
           (SELECT version + 1 FROM authorization_current_policy WHERE singleton = 1), 0
       ) OR EXISTS (SELECT 1 FROM authorization_policy_versions WHERE version = NEW.version)
       BEGIN SELECT RAISE(ABORT, 'invalid policy version insert'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_pointer_insert
       BEFORE INSERT ON authorization_current_policy
       WHEN NEW.version <> 0 OR EXISTS (SELECT 1 FROM authorization_current_policy)
       BEGIN SELECT RAISE(ABORT, 'invalid policy pointer insert'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_pointer_update
       BEFORE UPDATE ON authorization_current_policy
       WHEN NEW.singleton <> OLD.singleton OR NEW.version <> OLD.version + 1
         OR NOT EXISTS (SELECT 1 FROM authorization_change_audit WHERE version = NEW.version)
       BEGIN SELECT RAISE(ABORT, 'invalid policy pointer step'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_audit_insert
       BEFORE INSERT ON authorization_change_audit
       WHEN NEW.version <> (SELECT version + 1 FROM authorization_current_policy)
         OR EXISTS (SELECT 1 FROM authorization_change_audit WHERE version = NEW.version)
       BEGIN SELECT RAISE(ABORT, 'invalid authorization audit insert'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_grant_insert
       BEFORE INSERT ON authorization_grants
       WHEN NEW.revoked_version IS NOT NULL
         OR NEW.created_version <> (SELECT version + 1 FROM authorization_current_policy)
         OR EXISTS (
           SELECT 1 FROM authorization_grants g WHERE g.grant_id = NEW.grant_id OR (
               g.revoked_version IS NULL AND g.tenant_id = NEW.tenant_id
               AND g.grantee_id = NEW.grantee_id AND g.action = NEW.action
               AND g.scope_kind = NEW.scope_kind AND g.scope_run_id IS NEW.scope_run_id
           )
         )
       BEGIN SELECT RAISE(ABORT, 'invalid or duplicate grant insert'); END""",
    """CREATE TRIGGER IF NOT EXISTS authorization_grant_update
       BEFORE UPDATE ON authorization_grants
       WHEN NEW.grant_id IS NOT OLD.grant_id OR NEW.tenant_id IS NOT OLD.tenant_id
         OR NEW.grantee_id IS NOT OLD.grantee_id OR NEW.grantor_id IS NOT OLD.grantor_id
         OR NEW.action IS NOT OLD.action OR NEW.scope_kind IS NOT OLD.scope_kind
         OR NEW.scope_run_id IS NOT OLD.scope_run_id
         OR NEW.created_version IS NOT OLD.created_version
         OR OLD.revoked_version IS NOT NULL OR NEW.revoked_version IS NULL
         OR NEW.revoked_version <> (SELECT version + 1 FROM authorization_current_policy)
       BEGIN SELECT RAISE(ABORT, 'invalid grant update'); END""",
)


class SQLiteAuthorizationStore:
    """Manage authorization in an initialized queue database.

    Only trusted provisioning code may invoke management methods. This is
    persistence for previously authorized administrator actions, not a public API.
    """

    def __init__(self, database: str | Path) -> None:
        self.database = str(database)
        with self.transaction(write=True) as db:
            for statement in _SCHEMA:
                db.execute(statement)
            if db.execute("SELECT 1 FROM authorization_current_policy").fetchone() is None:
                db.execute("INSERT INTO authorization_policy_versions VALUES (0, 'initialize')")
                db.execute("INSERT INTO authorization_current_policy VALUES (1, 0)")
            for statement in _GUARDS:
                db.execute(statement)
            for table, operations in (
                ("authorization_policy_versions", ("UPDATE", "DELETE")),
                ("authorization_change_audit", ("UPDATE", "DELETE")),
                ("authorization_current_policy", ("DELETE",)),
                ("authorization_grants", ("DELETE",)),
            ):
                for operation in operations:
                    db.execute(f"""
                        CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                        BEFORE {operation} ON {table}
                        BEGIN SELECT RAISE(ABORT, 'authorization history is immutable'); END
                    """)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Share the policy snapshot with related operations on the same database."""
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA recursive_triggers = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _version(db: sqlite3.Connection) -> int:
        return db.execute(
            "SELECT version FROM authorization_current_policy WHERE singleton = 1"
        ).fetchone()[0]

    def current_version(self) -> int:
        with self.transaction() as db:
            return self._version(db)

    def _begin_change(self, db: sqlite3.Connection, change_type: str) -> int:
        version = self._version(db) + 1
        db.execute(
            "INSERT INTO authorization_policy_versions VALUES (?, ?)", (version, change_type)
        )
        return version

    @staticmethod
    def _finish_change(
        db: sqlite3.Connection,
        version: int,
        *,
        tenant_id: str | None = None,
        principal_id: str | None = None,
        actor_id: str | None = None,
        grant_id: str | None = None,
    ) -> None:
        db.execute(
            "INSERT INTO authorization_change_audit VALUES (?, ?, ?, ?, ?)",
            (version, tenant_id, principal_id, actor_id, grant_id),
        )
        db.execute("UPDATE authorization_current_policy SET version = ?", (version,))

    def add_tenant(self, tenant_id: str) -> int:
        with self.transaction(write=True) as db:
            version = self._begin_change(db, "tenant_added")
            db.execute("INSERT INTO authorization_tenants VALUES (?)", (tenant_id,))
            self._finish_change(db, version, tenant_id=tenant_id)
            return version

    def set_principal(self, principal_id: str, kind: str, state: str = "active") -> int:
        with self.transaction(write=True) as db:
            existing = db.execute(
                "SELECT kind, state FROM authorization_principals WHERE principal_id = ?",
                (principal_id,),
            ).fetchone()
            if existing == (kind, state):
                return self._version(db)
            if existing is not None and existing[0] != kind:
                raise ValueError("principal kind is immutable")
            version = self._begin_change(db, "principal_changed")
            db.execute(
                """
                INSERT INTO authorization_principals VALUES (?, ?, ?)
                ON CONFLICT(principal_id) DO UPDATE SET state = excluded.state
                """,
                (principal_id, kind, state),
            )
            self._finish_change(db, version, principal_id=principal_id)
            return version

    def set_membership(self, tenant_id: str, principal_id: str, state: str = "active") -> int:
        """Suspend or restore membership without changing any grant's revocation state."""
        with self.transaction(write=True) as db:
            if db.execute(
                """
                SELECT 1 FROM authorization_memberships
                WHERE tenant_id = ? AND principal_id = ? AND state = ?
                """,
                (tenant_id, principal_id, state),
            ).fetchone():
                return self._version(db)
            version = self._begin_change(db, "membership_changed")
            db.execute(
                """
                INSERT INTO authorization_memberships VALUES (?, ?, ?)
                ON CONFLICT(tenant_id, principal_id) DO UPDATE SET state = excluded.state
                """,
                (tenant_id, principal_id, state),
            )
            self._finish_change(db, version, tenant_id=tenant_id, principal_id=principal_id)
            return version

    @staticmethod
    def active_member(
        db: sqlite3.Connection,
        tenant_id: str,
        principal_id: str,
        *,
        kind: str | None = None,
    ) -> bool:
        return (
            db.execute(
                """
            SELECT 1 FROM authorization_memberships m
            JOIN authorization_principals p USING (principal_id)
            WHERE m.tenant_id = ? AND m.principal_id = ?
              AND m.state = 'active' AND p.state = 'active'
              AND (? IS NULL OR p.kind = ?)
            """,
                (tenant_id, principal_id, kind, kind),
            ).fetchone()
            is not None
        )

    def create_grant(
        self,
        tenant_id: str,
        *,
        grantor_id: str,
        grantee_id: str,
        action: str,
        scope_kind: str,
        scope_run_id: str | None = None,
    ) -> str:
        """Persist a grant after the caller has authorized the administrator for this tenant."""
        with self.transaction(write=True) as db:
            if not all(
                self.active_member(db, tenant_id, member) for member in (grantor_id, grantee_id)
            ):
                raise PermissionError("grant requires active tenant members")
            version = self._begin_change(db, "grant_created")
            grant_id = uuid4().hex
            db.execute(
                """
                INSERT INTO authorization_grants VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    grant_id,
                    tenant_id,
                    grantee_id,
                    grantor_id,
                    action,
                    scope_kind,
                    scope_run_id,
                    version,
                ),
            )
            self._finish_change(
                db,
                version,
                tenant_id=tenant_id,
                principal_id=grantee_id,
                actor_id=grantor_id,
                grant_id=grant_id,
            )
            return grant_id

    def revoke_grant(self, tenant_id: str, grant_id: str, *, actor_id: str) -> int:
        """Revoke a grant after the caller checks the actor's tenant administrator authority.

        The store verifies active membership and grant tenancy. Active membership
        alone does not authorize management, so callers must perform that check first.
        """
        with self.transaction(write=True) as db:
            if not self.active_member(db, tenant_id, actor_id):
                raise PermissionError("revocation requires an active tenant member")
            grant = db.execute(
                """
                SELECT grantee_id, revoked_version FROM authorization_grants
                WHERE grant_id = ? AND tenant_id = ?
                """,
                (grant_id, tenant_id),
            ).fetchone()
            if grant is None:
                raise KeyError(grant_id)
            grantee_id, revoked_version = grant
            if revoked_version is not None:
                return revoked_version
            version = self._begin_change(db, "grant_revoked")
            db.execute(
                "UPDATE authorization_grants SET revoked_version = ? WHERE grant_id = ?",
                (version, grant_id),
            )
            self._finish_change(
                db,
                version,
                tenant_id=tenant_id,
                principal_id=grantee_id,
                actor_id=actor_id,
                grant_id=grant_id,
            )
            return version

    def grant_effective_at(self, tenant_id: str, grant_id: str, version: int) -> bool:
        """Check a historical grant interval independently of current membership."""
        with self.transaction() as db:
            if not 0 <= version <= self._version(db):
                raise ValueError("unknown committed policy version")
            return (
                db.execute(
                    """
                SELECT 1 FROM authorization_grants
                WHERE tenant_id = ? AND grant_id = ? AND created_version <= ?
                  AND (revoked_version IS NULL OR ? < revoked_version)
                """,
                    (tenant_id, grant_id, version, version),
                ).fetchone()
                is not None
            )

    def allows(
        self,
        tenant_id: str,
        grant_id: str,
        *,
        principal_id: str,
        action: str,
        run_id: str | None = None,
    ) -> bool:
        """Inspect one grant in a read snapshot, without performing a protected write."""
        with self.transaction() as db:
            if grant_id is None or not self.active_member(db, tenant_id, principal_id):
                return False
            return self.has_grant(
                db,
                tenant_id,
                principal_id,
                action,
                run_id=run_id,
                grant_id=grant_id,
            )

    @staticmethod
    def has_grant(
        db: sqlite3.Connection,
        tenant_id: str,
        principal_id: str,
        action: str,
        *,
        run_id: str | None,
        grant_id: str | None = None,
    ) -> bool:
        """Match a grant in the caller's snapshot after active membership is checked."""
        return (
            db.execute(
                f"""
            SELECT 1 FROM authorization_grants g
            LEFT JOIN agent_run_queue_tenants r ON r.tenant_id = g.tenant_id AND r.run_id = ?
            JOIN authorization_current_policy p
              ON g.created_version <= p.version
             AND (g.revoked_version IS NULL OR p.version < g.revoked_version)
            WHERE g.tenant_id = ? AND (? IS NULL OR g.grant_id = ?)
              AND g.grantee_id = ? AND g.action = ?
              AND ({_ALLOWED_SCOPE.format(row="g")})
              AND ((g.action = 'submit' AND ? IS NULL) OR (
                g.action <> 'submit' AND r.run_id IS NOT NULL AND (
                   g.scope_kind = 'tenant'
                   OR (g.scope_kind = 'owner' AND r.submitted_by = g.grantee_id)
                   OR (g.scope_kind = 'run' AND r.run_id = g.scope_run_id)
                )
              ))
            """,
                (run_id, tenant_id, grant_id, grant_id, principal_id, action, run_id),
            ).fetchone()
            is not None
        )
