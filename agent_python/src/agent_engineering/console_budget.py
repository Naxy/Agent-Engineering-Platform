"""Shared host-owned budget bindings for the standalone Agent Console."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from agent_engineering.budget_host import (
    BudgetConfigurationError,
    BudgetHostConfig,
    _identifier,
    budget_policy_operation_id,
    budget_scope_for_tenant,
)
from agent_engineering.budget_models import (
    BudgetAccount,
    BudgetAmounts,
    BudgetReadScope,
    BudgetScopeKind,
    BudgetUsage,
)
from agent_engineering.budget_store import BudgetConflictError, SQLiteBudgetStore
from agent_engineering.persistent_budget import PersistentBudgetRuntime

_AGENT_ID = re.compile(r"[a-f0-9]{32}")


class AgentConsoleBudgetBindings:
    """Bind console-generated runs to one shared tenant budget, never request input."""

    def __init__(
        self,
        database: str | Path,
        config: BudgetHostConfig,
        *,
        model: str,
        tenant_id: str,
        actor_id: str = "local-operator",
    ) -> None:
        if model != config.model:
            raise BudgetConfigurationError(
                "budget pricing model does not match the configured provider model"
            )
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 128:
            raise BudgetConfigurationError("a trusted host actor identity is required")
        self.database = Path(database).resolve()
        self.config = config
        self.model = model
        self.tenant_id = tenant_id
        self.actor_id = actor_id
        self.scope = budget_scope_for_tenant(tenant_id)
        self.store = SQLiteBudgetStore(self.database)
        self.policy_fingerprint = hashlib.sha256(
            json.dumps({
                "model": config.model,
                "input_usd": str(config.price.input_usd),
                "output_usd": str(config.price.output_usd),
                "cached_input_usd": (
                    None if config.price.cached_input_usd is None
                    else str(config.price.cached_input_usd)
                ),
                "input_token_estimate": config.input_token_estimate,
                "output_token_estimate": config.output_token_estimate,
                "limits": config.limits.to_dict(),
                "concurrent_limit": config.concurrent_limit,
            }, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self._initialize_identity()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database, timeout=10)

    def _initialize_identity(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_console_budget_identity (
                    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                    tenant_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    model TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_console_budget_runs (
                    run_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    source TEXT NOT NULL CHECK (source IN ('agent', 'workflow')),
                    created_at TEXT NOT NULL
                )
            """)
            current = db.execute(
                "SELECT tenant_id, actor_id, model FROM agent_console_budget_identity "
                "WHERE singleton = 1"
            ).fetchone()
            expected = (self.tenant_id, self.actor_id, self.model)
            if current is None:
                db.execute(
                    "INSERT INTO agent_console_budget_identity VALUES (1, ?, ?, ?)", expected,
                )
            elif tuple(current) != expected:
                raise BudgetConfigurationError(
                    "Agent Console budget identity differs from durable runtime; "
                    "use a separately migrated runtime directory"
                )

    def bind_run(self, run_id: str, agent_id: str, *, source: str = "agent") -> None:
        if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
            raise BudgetConfigurationError("invalid host-generated budget run ID")
        if not isinstance(agent_id, str) or _AGENT_ID.fullmatch(agent_id) is None:
            raise BudgetConfigurationError("invalid Agent identity for budget binding")
        if source not in {"agent", "workflow"}:
            raise BudgetConfigurationError("invalid budget run source")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """INSERT OR IGNORE INTO agent_console_budget_runs
                   (run_id, agent_id, source, created_at) VALUES (?, ?, ?, ?)""",
                (run_id, agent_id, source, datetime.now(UTC).isoformat()),
            )
            row = db.execute(
                "SELECT agent_id, source FROM agent_console_budget_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None or tuple(row) != (agent_id, source):
                raise BudgetConfigurationError(
                    "run ID is already bound to another Agent or execution source"
                )

    def _agent_for_run(self, run_id: str) -> str:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT agent_id FROM agent_console_budget_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            raise BudgetConfigurationError(
                "run is missing its host-owned Agent Console budget binding"
            )
        return str(row[0])

    def scope_for_run(self, run_id: str) -> BudgetReadScope:
        self._agent_for_run(run_id)
        return self.scope

    def _ensure_account(self, expected: BudgetAccount) -> None:
        existing = self.store.get_account(self.scope, expected.account_id)
        operation = (
            budget_policy_operation_id(self.scope, self.policy_fingerprint)
            if expected.kind is BudgetScopeKind.TENANT
            else "configure-" + hashlib.sha256(expected.account_id.encode("ascii")).hexdigest()
        )
        if existing is not None:
            if expected.kind is BudgetScopeKind.TENANT:
                latest = self.store.get_latest_account_configuration_id(
                    self.scope, expected.account_id,
                )
                if latest != operation:
                    raise BudgetConfigurationError(
                        "durable Agent Console tenant budget policy differs; "
                        "an authorized operator must reconfigure it"
                    )
            self._check_account(existing, expected)
            return
        try:
            self.store.create_account(self.scope, expected, operation_id=operation)
        except BudgetConflictError as error:
            existing = self.store.get_account(self.scope, expected.account_id)
            if existing is None:
                raise
            if expected.kind is BudgetScopeKind.TENANT:
                latest = self.store.get_latest_account_configuration_id(
                    self.scope, expected.account_id,
                )
                if latest != operation:
                    raise BudgetConfigurationError(
                        "durable Agent Console tenant budget policy differs"
                    ) from error
            self._check_account(existing, expected)

    @staticmethod
    def _check_account(existing: BudgetAccount, expected: BudgetAccount) -> None:
        if (
            existing.account_id != expected.account_id
            or existing.tenant_account_id != expected.tenant_account_id
            or existing.kind is not expected.kind
            or existing.subject_id != expected.subject_id
            or existing.parent_account_id != expected.parent_account_id
            or existing.limits != expected.limits
            or existing.concurrent_limit != expected.concurrent_limit
        ):
            raise BudgetConfigurationError(
                "durable Agent Console budget account differs from host configuration"
            )

    def account_for_run(self, run_id: str) -> str:
        agent = self._agent_for_run(run_id)
        tenant_account = self.scope.tenant_account_id
        user_account = _identifier("user-", self.tenant_id + "\0" + self.actor_id)
        agent_account = _identifier("agent-", self.tenant_id + "\0" + agent)
        run_account = _identifier("run-", self.tenant_id + "\0" + run_id)
        now = datetime.now(UTC).isoformat()
        accounts = (
            BudgetAccount(
                tenant_account, tenant_account, BudgetScopeKind.TENANT,
                _identifier("tenant-subject-", self.tenant_id), None,
                self.config.limits, BudgetAmounts(), BudgetAmounts(), now, now,
                concurrent_limit=self.config.concurrent_limit,
            ),
            BudgetAccount(
                user_account, tenant_account, BudgetScopeKind.USER,
                _identifier("actor-", self.actor_id), tenant_account,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
            BudgetAccount(
                agent_account, tenant_account, BudgetScopeKind.AGENT, agent, user_account,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
            BudgetAccount(
                run_account, tenant_account, BudgetScopeKind.RUN, run_id, agent_account,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
        )
        for account in accounts:
            self._ensure_account(account)
        return run_account

    def runtime(self) -> PersistentBudgetRuntime:
        return PersistentBudgetRuntime(
            store=self.store,
            scope=self.scope,
            account_for_run=self.account_for_run,
            price=self.config.price,
            input_tokens=self.config.input_token_estimate,
            output_tokens=self.config.output_token_estimate,
            scope_for_run=self.scope_for_run,
        )

    def summary(self, *, event_limit: int = 20) -> dict:
        if type(event_limit) is not int or not 1 <= event_limit <= 100:
            raise ValueError("event_limit must be between 1 and 100")
        tenant_account = self.scope.tenant_account_id
        now = datetime.now(UTC).isoformat()
        self._ensure_account(BudgetAccount(
            tenant_account, tenant_account, BudgetScopeKind.TENANT,
            _identifier("tenant-subject-", self.tenant_id), None,
            self.config.limits, BudgetAmounts(), BudgetAmounts(), now, now,
            concurrent_limit=self.config.concurrent_limit,
        ))
        account = self.store.get_snapshot(self.scope, tenant_account)
        if account is None:
            raise BudgetConfigurationError("tenant budget account is unavailable")
        limits = account.limits.to_dict()
        used = account.committed.to_dict()
        reserved = account.reserved.to_dict()
        remaining = {
            key: None if limit is None else max(0, limit - used[key] - reserved[key])
            for key, limit in limits.items()
        }
        with closing(self._connect()) as db:
            latest_sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM budget_events "
                "WHERE tenant_account_id = ?",
                (self.scope.tenant_account_id,),
            ).fetchone()[0]
        after_sequence = max(0, latest_sequence - event_limit)
        events = self.store.list_events(
            self.scope, after_sequence=after_sequence, limit=event_limit,
        )
        return {
            "enabled": True,
            "model": self.model,
            "tenant_account_id": tenant_account,
            "account_version": account.version,
            "policy": {
                "limits": limits,
                "concurrent_limit": account.concurrent_limit,
                "input_token_estimate": self.config.input_token_estimate,
                "output_token_estimate": self.config.output_token_estimate,
                "input_price_usd_per_million": str(self.config.price.input_usd),
                "output_price_usd_per_million": str(self.config.price.output_usd),
            },
            "usage": {"committed": used, "reserved": reserved, "remaining": remaining},
            "events": [event.to_dict() for event in events],
        }
