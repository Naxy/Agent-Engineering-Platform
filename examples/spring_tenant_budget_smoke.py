"""Verify a Spring-authenticated tenant run is budgeted and auditable end to end.

Run from a clean checkout after building the Spring JAR and installing the wheel
in the active Python environment. The smoke uses an offline provider; it never
calls an external model API.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import agent_engineering as ae
from agent_engineering.authorization import SQLiteAuthorizationStore
from agent_engineering.budget_host import BudgetHostConfig, TenantBudgetBindings
from agent_engineering.models import Message
from agent_engineering.token_usage import TokenUsage


class OfflineProvider:
    model = "offline-release-smoke"

    async def complete(self, messages, tools=()) -> Message:
        prompt = messages[-1].content or ""
        return Message(
            role="assistant",
            content=f"offline budget smoke result: {prompt}",
            usage=TokenUsage(input_tokens=8, output_tokens=5, total_tokens=13),
        )


def _request(
    url: str,
    path: str,
    expected: int | tuple[int, ...],
    *,
    auth: str = "",
    method: str = "GET",
    body: dict | None = None,
) -> dict:
    headers = {"Content-Type": "application/json"}
    if auth:
        headers["Authorization"] = auth
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url + path, data=data, method=method, headers=headers)
    try:
        reply = urlopen(request, timeout=20)
    except HTTPError as error:
        reply = error
    with reply:
        allowed = (expected,) if isinstance(expected, int) else expected
        if reply.status not in allowed:
            raise RuntimeError(f"{method} {path}: expected {expected}, got {reply.status}")
        return json.load(reply)


def _provision(database: Path, tenant_file: Path) -> None:
    ae.SQLiteRunQueue(database)
    store = SQLiteAuthorizationStore(database)
    store.add_tenant("release-tenant")
    store.set_principal("release-smoke", "human")
    store.set_membership("release-tenant", "release-smoke")
    tenant_file.write_text(
        json.dumps({
            "members": {"release-smoke": "release-tenant"},
            "quotas": {"release-tenant": 8},
        }),
        encoding="utf-8",
    )


@contextmanager
def _host(java: Path, jar: Path, output: Path, database: Path, tenant_file: Path):
    password = "release-smoke-" + os.urandom(16).hex()
    user = "release-smoke"
    env = {
        **os.environ,
        "SPRING_SECURITY_USER_NAME": user,
        "SPRING_SECURITY_USER_PASSWORD": password,
        "SPRING_SECURITY_USER_ROLES": "RUN_READ,RUN_SUBMIT,RUN_CANCEL,BUDGET_READ",
    }
    log = output / "spring-tenant-budget.log"
    command = [
        str(java), "-jar", str(jar), "--server.address=127.0.0.1", "--server.port=0",
        f"--aep.host.python={sys.executable}", f"--aep.host.database={database}",
        f"--aep.host.tenancy-file={tenant_file}", "--aep.host.timeout=15s",
    ]
    with log.open("wb") as stream:
        child = subprocess.Popen(
            command, cwd=output, env=env, stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and child.poll() is None:
                match = re.search(rb"Tomcat started on port (\d+)", log.read_bytes())
                if match:
                    token = base64.b64encode(f"{user}:{password}".encode()).decode()
                    yield f"http://127.0.0.1:{match[1].decode()}", f"Basic {token}"
                    return
                time.sleep(0.2)
            raise RuntimeError("Spring tenant host did not start; inspect its smoke log")
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


async def _run_journey(url: str, auth: str, database: Path, config_path: Path) -> dict:
    config = BudgetHostConfig.load(config_path)
    provider = OfflineProvider()
    bindings = TenantBudgetBindings(database, config, model=provider.model)
    agent = ae.AsyncAgent(
        provider=provider,
        tools=ae.AsyncToolRegistry(),
        checkpoint_store=ae.SQLiteFencedCheckpointStore(database),
        execution_ledger=ae.SQLiteExecutionLedger(database),
        persistent_budget=bindings.runtime(),
    )
    worker = ae.AsyncAgentWorker(
        agent, ae.SQLiteWorkerLeaseStore(database), owner_id="m6-e-budget-smoke-worker",
    )
    dispatcher = ae.AsyncRunDispatcher(
        queue=ae.SQLiteRunQueue(database),
        agent=agent,
        worker=worker,
        owner_id="m6-e-budget-smoke-dispatcher",
    )

    run_id = "m6-e-tenant-budget-run"
    prompt = "Prove tenant budget admission, settlement, and audit."
    submitted = await asyncio.to_thread(
        _request, url, "/v1/runs", 202, auth=auth, method="POST",
        body={"run_id": run_id, "input": prompt},
    )
    if submitted.get("result", {}).get("run_id") != run_id:
        raise RuntimeError("Spring did not submit the tenant-owned run")
    await dispatcher.run_once()

    status = await asyncio.to_thread(_request, url, f"/v1/runs/{run_id}", 200, auth=auth)
    if status.get("result", {}).get("status") != "completed":
        raise RuntimeError("tenant-owned run did not complete")
    result = await asyncio.to_thread(
        _request, url, f"/v1/runs/{run_id}/result", 200, auth=auth,
    )
    expected_output = f"offline budget smoke result: {prompt}"
    if result.get("result", {}).get("output") != expected_output:
        raise RuntimeError("Spring result did not match the offline provider output")

    summary = await asyncio.to_thread(_request, url, "/v1/budgets?limit=50", 200, auth=auth)
    budget = summary.get("result", {})
    if budget.get("configured") is not True:
        raise RuntimeError("Spring budget audit did not find the configured tenant ledger")
    accounts = budget.get("accounts", [])
    if not accounts or accounts[0].get("kind") != "tenant":
        raise RuntimeError("tenant root account is missing from the audit")
    committed = accounts[0].get("committed", {})
    if committed.get("model_requests") != 1:
        raise RuntimeError("tenant root did not record exactly one committed model request")
    if committed.get("input_tokens") != 8 or committed.get("output_tokens") != 5:
        raise RuntimeError("tenant root committed token usage does not match provider evidence")
    for verification in ("account_verification", "reservation_verification"):
        if budget.get(verification, {}).get("findings"):
            raise RuntimeError(f"budget ledger verification reported findings: {verification}")

    reservation_ids = {
        event["reservation_id"]
        for event in budget.get("events", [])
        if isinstance(event.get("reservation_id"), str)
    }
    if len(reservation_ids) != 1:
        raise RuntimeError(
            "audit did not expose exactly one reservation across the tenant lifecycle events"
        )
    reservation_id = next(iter(reservation_ids))
    detail = await asyncio.to_thread(
        _request, url, f"/v1/budgets/reservations/{reservation_id}?limit=50", 200, auth=auth,
    )
    reservation = detail.get("result", {}).get("reservation", {})
    settlements = detail.get("result", {}).get("settlements", [])
    if reservation.get("state") != "settled" or len(settlements) != 1:
        raise RuntimeError("reservation detail did not show one settled provider attempt")
    if "fingerprint" in reservation or "provider_attempt_id" in reservation:
        raise RuntimeError("budget audit leaked internal reservation identifiers")

    return {
        "tenant_run_id": run_id,
        "spring_submit": 202,
        "spring_status": status["result"]["status"],
        "spring_result": result["result"]["output"],
        "budget_root_version": accounts[0].get("version"),
        "committed_usage": committed,
        "settled_reservations": len(settlements),
        "account_verification_findings": 0,
        "reservation_verification_findings": 0,
        "budget_audit_role": "BUDGET_READ",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", required=True, type=Path)
    parser.add_argument("--jar", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if Path(ae.__file__).resolve().is_relative_to(repo):
        parser.error("run with the candidate wheel installed outside the checkout")
    java = args.java.resolve(strict=True)
    jar = args.jar.resolve(strict=True)
    with jar.open("rb") as artifact:
        jar_sha256 = hashlib.file_digest(artifact, "sha256").hexdigest()
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=20,
    ).strip()
    output.mkdir(parents=True, exist_ok=False)
    database = output / "tenant-budget.sqlite"
    tenant_file = output / "tenants.json"
    config_path = output / "budget.json"
    _provision(database, tenant_file)
    config_path.write_text(json.dumps({
        "version": 1,
        "model": OfflineProvider.model,
        "input_price_usd_per_million": "1.00",
        "output_price_usd_per_million": "1.00",
        "input_token_estimate": 10,
        "output_token_estimate": 10,
        "limits": {
            "model_requests": 10,
            "input_tokens": 1000,
            "output_tokens": 1000,
            "cost_usd": "1.00",
        },
        "concurrent_limit": 2,
    }), encoding="utf-8")
    report = {
        "commit": commit,
        "jar_sha256": jar_sha256,
        "python_package_version": ae.__version__ if hasattr(ae, "__version__") else "installed",
    }
    try:
        with _host(java, jar, output, database, tenant_file) as (url, auth):
            report.update(asyncio.run(_run_journey(url, auth, database, config_path)))
        report["status"] = "passed"
    except (OSError, ValueError, RuntimeError, LookupError, subprocess.SubprocessError) as exc:
        report.update(status="failed", error=str(exc))
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
