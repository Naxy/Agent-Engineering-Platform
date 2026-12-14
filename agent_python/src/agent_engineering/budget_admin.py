"""Explicit operator workflow for changing an existing tenant budget policy."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from agent_engineering.budget_host import (
    BudgetHostConfig,
    TenantBudgetBindings,
    budget_policy_operation_id,
    budget_scope_for_tenant,
)
from agent_engineering.budget_operations import BudgetOperations
from agent_engineering.budget_store import BudgetConflictError, BudgetSchemaError


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reconfigure an existing tenant budget with an optimistic version check."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    change = commands.add_parser("reconfigure")
    change.add_argument("--database", type=Path, required=True)
    change.add_argument("--tenant-id", required=True)
    change.add_argument("--budget-config", type=Path, required=True)
    change.add_argument("--expected-version", type=int, required=True)
    change.add_argument("--confirm", choices=("reconfigure",), required=True)
    args = parser.parse_args()

    try:
        config = BudgetHostConfig.load(args.budget_config)
        bindings = TenantBudgetBindings(args.database, config, model=config.model)
        scope = budget_scope_for_tenant(args.tenant_id)
        operation_id = budget_policy_operation_id(scope, bindings.policy_fingerprint)
        inspection = BudgetOperations(args.database, scope)
        checks = (
            inspection.verify(subject="account"),
            inspection.verify(subject="reservation"),
        )
        if any(check["status"] != "consistent" or check["findings"] for check in checks):
            raise BudgetConflictError("budget ledger verification must pass before reconfiguration")
        account = bindings.store.reconfigure_account(
            scope,
            scope.tenant_account_id,
            expected_version=args.expected_version,
            limits=config.limits,
            concurrent_limit=config.concurrent_limit,
            operation_id=operation_id,
        )
        print(json.dumps({
            "status": "reconfigured",
            "tenant_account_id": account.tenant_account_id,
            "account_id": account.account_id,
            "version": account.version,
            "limits": account.limits.to_dict(),
            "concurrent_limit": account.concurrent_limit,
        }, sort_keys=True))
        return 0
    except (BudgetConflictError, BudgetSchemaError, ValueError, OSError, sqlite3.Error):
        print(json.dumps({"error": "budget_policy_change_rejected"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
