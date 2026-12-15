"""Host-owned tenant budget configuration for the shared durable Agent worker DB."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_engineering.budget_models import (
    BudgetAccount,
    BudgetAmounts,
    BudgetReadScope,
    BudgetScopeKind,
    BudgetUsage,
    usd_to_units,
)
from agent_engineering.budget_store import BudgetConflictError, SQLiteBudgetStore
from agent_engineering.model_pricing import ModelPrice
from agent_engineering.persistent_budget import PersistentBudgetRuntime

_MAX_CONFIG_BYTES = 16 * 1024
_LOCAL_BUDGET_TENANT = "local:"


class BudgetConfigurationError(ValueError):
    """Host-owned budget configuration is invalid or conflicts with durable policy."""


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise BudgetConfigurationError("budget configuration contains duplicate fields")
    return result


def _identifier(prefix: str, value: str) -> str:
    return prefix + hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]


def budget_scope_for_tenant(tenant_id: str) -> BudgetReadScope:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise BudgetConfigurationError("a trusted tenant identity is required")
    return BudgetReadScope(_identifier("tenant-", tenant_id))


def budget_policy_operation_id(scope: BudgetReadScope, fingerprint: str) -> str:
    if not isinstance(scope, BudgetReadScope) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
        raise BudgetConfigurationError("a valid tenant scope and policy fingerprint are required")
    payload = scope.tenant_account_id + "\\0" + fingerprint
    return "policy-" + hashlib.sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class BudgetHostConfig:
    """Explicit host-owned model pricing, request estimates and tenant root limits."""

    model: str
    price: ModelPrice
    input_token_estimate: int
    output_token_estimate: int
    limits: BudgetUsage
    concurrent_limit: int | None = None

    @classmethod
    def load(cls, path: str | Path) -> BudgetHostConfig:
        source = Path(path)
        if not source.is_file() or source.stat().st_size > _MAX_CONFIG_BYTES:
            raise BudgetConfigurationError("budget config file is missing or too large")
        try:
            raw = json.loads(
                source.read_text(encoding="utf-8"),
                object_pairs_hook=_unique_fields,
                parse_constant=lambda _: (_ for _ in ()).throw(
                    BudgetConfigurationError("non-finite JSON values are not permitted")
                ),
            )
            if not isinstance(raw, dict) or raw.keys() != {
                "version", "model", "input_price_usd_per_million",
                "output_price_usd_per_million", "input_token_estimate",
                "output_token_estimate", "limits", "concurrent_limit",
            }:
                raise BudgetConfigurationError("unexpected budget configuration fields")
            if type(raw["version"]) is not int or raw["version"] != 1:
                raise BudgetConfigurationError("unsupported budget configuration version")
            model = raw["model"]
            if not isinstance(model, str) or not model.strip() or len(model.encode()) > 128:
                raise BudgetConfigurationError("a bounded provider model name is required")
            if type(raw["input_token_estimate"]) is not int or raw["input_token_estimate"] < 1:
                raise BudgetConfigurationError("input_token_estimate must be a positive integer")
            if type(raw["output_token_estimate"]) is not int or raw["output_token_estimate"] < 1:
                raise BudgetConfigurationError("output_token_estimate must be a positive integer")
            if raw["concurrent_limit"] is not None and (
                type(raw["concurrent_limit"]) is not int or raw["concurrent_limit"] < 1
            ):
                raise BudgetConfigurationError("concurrent_limit must be positive or null")
            limits = raw["limits"]
            if not isinstance(limits, dict) or limits.keys() != {
                "model_requests", "input_tokens", "output_tokens", "cost_usd",
            }:
                raise BudgetConfigurationError("budget limits must specify all four dimensions")
            for key in ("model_requests", "input_tokens", "output_tokens"):
                value = limits[key]
                if value is not None and (type(value) is not int or value < 0):
                    raise BudgetConfigurationError(
                        f"limits.{key} must be a non-negative integer or null"
                    )
            cost = limits["cost_usd"]
            if cost is not None and not isinstance(cost, str):
                raise BudgetConfigurationError("limits.cost_usd must be a decimal string or null")
            return cls(
                model=model.strip(),
                price=ModelPrice(
                    raw["input_price_usd_per_million"],
                    raw["output_price_usd_per_million"],
                ),
                input_token_estimate=raw["input_token_estimate"],
                output_token_estimate=raw["output_token_estimate"],
                limits=BudgetUsage(
                    model_requests=limits["model_requests"],
                    input_tokens=limits["input_tokens"],
                    output_tokens=limits["output_tokens"],
                    cost_units=None if cost is None else usd_to_units(cost),
                ),
                concurrent_limit=raw["concurrent_limit"],
            )
        except BudgetConfigurationError:
            raise
        except (
            OSError, UnicodeError, json.JSONDecodeError, RecursionError, TypeError, ValueError,
        ) as error:
            raise BudgetConfigurationError("invalid budget configuration") from error


class TenantBudgetBindings:
    """Resolve tenant and actor from durable queue metadata, never from model input."""

    def __init__(self, database: str | Path, config: BudgetHostConfig, *, model: str) -> None:
        if model != config.model:
            raise BudgetConfigurationError(
                "budget pricing model does not match the configured provider"
            )
        self.database = Path(database).resolve()
        self.config = config
        policy = {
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
        }
        self.policy_fingerprint = hashlib.sha256(
            json.dumps(policy, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        self.store = SQLiteBudgetStore(self.database)

    def _identity(self, run_id: str) -> tuple[str, str]:
        with closing(sqlite3.connect(self.database, timeout=2)) as db:
            row = db.execute(
                """SELECT t.tenant_id, t.submitted_by FROM agent_run_queue q
                   LEFT JOIN agent_run_queue_tenants t ON t.run_id = q.run_id
                   WHERE q.run_id = ?""",
                (run_id,),
            ).fetchone()
        if row is None:
            raise BudgetConfigurationError("budget run is missing from the durable queue")
        tenant, actor = row
        if tenant is None and actor is None:
            # Legacy local queue submissions have no tenant mapping. They share one
            # explicitly local budget root, rather than trusting request/model fields.
            return _LOCAL_BUDGET_TENANT, "local-worker"
        if not isinstance(tenant, str) or not tenant or not isinstance(actor, str) or not actor:
            raise BudgetConfigurationError("durable queue ownership metadata is invalid")
        return tenant, actor

    def scope_for_run(self, run_id: str) -> BudgetReadScope:
        tenant, _ = self._identity(run_id)
        return budget_scope_for_tenant(tenant)

    def account_for_run(self, run_id: str) -> str:
        tenant, actor = self._identity(run_id)
        tenant_id = _identifier("tenant-", tenant)
        scope = BudgetReadScope(tenant_id)
        user_id = _identifier("user-", tenant + "\\0" + actor)
        agent_id = _identifier("agent-", user_id + "\\0durable-worker")
        run_id_account = _identifier("run-", tenant + "\\0" + run_id)
        now = datetime.now(UTC).isoformat()
        self._ensure_account(
            scope,
            BudgetAccount(
                tenant_id, tenant_id, BudgetScopeKind.TENANT,
                _identifier("tenant-subject-", tenant), None,
                self.config.limits, BudgetAmounts(), BudgetAmounts(), now, now,
                concurrent_limit=self.config.concurrent_limit,
            ),
        )
        self._ensure_account(
            scope,
            BudgetAccount(
                user_id, tenant_id, BudgetScopeKind.USER, _identifier("actor-", actor), tenant_id,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
        )
        self._ensure_account(
            scope,
            BudgetAccount(
                agent_id, tenant_id, BudgetScopeKind.AGENT, "durable-worker", user_id,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
        )
        self._ensure_account(
            scope,
            BudgetAccount(
                run_id_account, tenant_id, BudgetScopeKind.RUN, run_id, agent_id,
                BudgetUsage(), BudgetAmounts(), BudgetAmounts(), now, now,
            ),
        )
        return run_id_account

    def _ensure_account(self, scope: BudgetReadScope, expected: BudgetAccount) -> None:
        policy_operation = budget_policy_operation_id(scope, self.policy_fingerprint)
        existing = self.store.get_account(scope, expected.account_id)
        if existing is not None:
            self._check_policy_event(scope, expected, policy_operation)
            self._check_account(existing, expected)
            return
        operation_id = (
            policy_operation if expected.kind is BudgetScopeKind.TENANT
            else "configure-" + hashlib.sha256(
                expected.account_id.encode("ascii")
            ).hexdigest()
        )
        try:
            self.store.create_account(scope, expected, operation_id=operation_id)
        except BudgetConflictError:
            # Another worker may have created the same deterministic account concurrently.
            existing = self.store.get_account(scope, expected.account_id)
            if existing is None:
                raise
            self._check_policy_event(scope, expected, policy_operation)
            self._check_account(existing, expected)

    def _check_policy_event(
        self, scope: BudgetReadScope, expected: BudgetAccount, policy_operation: str,
    ) -> None:
        if expected.kind is BudgetScopeKind.TENANT:
            current = self.store.get_latest_account_configuration_id(
                scope, expected.account_id,
            )
            if current != policy_operation:
                raise BudgetConfigurationError(
                    "durable tenant budget policy differs; an authorized operator must "
                    "reconfigure it with an expected account version"
                )

    @staticmethod
    def _check_account(existing: BudgetAccount, expected: BudgetAccount) -> None:
        if (
            existing.account_id != expected.account_id
            or existing.tenant_account_id != expected.tenant_account_id
            or existing.kind is not expected.kind
            or (
                expected.kind is not BudgetScopeKind.TENANT
                and existing.subject_id != expected.subject_id
            )
            or existing.parent_account_id != expected.parent_account_id
            or existing.limits != expected.limits
            or existing.concurrent_limit != expected.concurrent_limit
        ):
            raise BudgetConfigurationError(
                "durable budget account policy differs from host configuration; refusing dispatch"
            )

    def runtime(self) -> PersistentBudgetRuntime:
        return PersistentBudgetRuntime(
            store=self.store,
            scope=BudgetReadScope("budget-default"),
            account_for_run=self.account_for_run,
            price=self.config.price,
            input_tokens=self.config.input_token_estimate,
            output_tokens=self.config.output_token_estimate,
            scope_for_run=self.scope_for_run,
        )
