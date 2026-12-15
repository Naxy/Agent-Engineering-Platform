"""Exercise pre-budget downgrade and budget-aware release rollback on durable state."""

# isort: skip_file

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request


PRE_BUDGET_REF = "dbf7c05eea8b8d8790adff61fdbf0f1532ca9598"
BUDGET_BASELINE_REF = "7d2a548060f661b66301425ec58f4a1e504d512b"
BUDGET_TENANT = "m6-e-budget-rollback-tenant"
BUDGET_ACTOR = "m6-e-rollback-operator"
BUDGET_MODEL = "qwen-plus"


def _git(repo: pathlib.Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, timeout=30,
    ).strip()


def _api(url: str, path: str, body: dict | None = None, *, token: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url + path, data, {
        "Content-Type": "application/json", "X-Console-Token": token,
    })
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(
            f"{path} returned HTTP {error.code}: {detail}"
        ) from error


def _token(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as reply:
        page = reply.read().decode("utf-8")
    match = re.search(r'<script nonce="([a-f0-9]{64})">', page)
    if match is None:
        raise RuntimeError("console page did not expose its authorization token")
    return match[1]


def _await_output(
    url: str, endpoint: str, run_id: str, expected: str, *, timeout: int = 30,
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = _api(url, f"{endpoint}/{run_id}")
        if result.get("status") == "completed" and result.get("output") == expected:
            return result
        if result.get("status") in {"completed", "dead"}:
            raise RuntimeError(f"unexpected persisted run state: {result}")
        time.sleep(0.25)
    raise RuntimeError(f"run {run_id} did not complete before the smoke deadline")


def _write_budget_config(path: pathlib.Path) -> None:
    path.write_text(json.dumps({
        "version": 1,
        "model": BUDGET_MODEL,
        "input_price_usd_per_million": "1.00",
        "output_price_usd_per_million": "2.00",
        "input_token_estimate": 100,
        "output_token_estimate": 50,
        "limits": {
            "model_requests": 20,
            "input_tokens": 10000,
            "output_tokens": 5000,
            "cost_usd": "1.00",
        },
        "concurrent_limit": 2,
    }), encoding="utf-8")


def _write_budget_server(path: pathlib.Path) -> None:
    path.write_text(
        StringRawBudgetServer.replace("__BUDGET_MODEL__", BUDGET_MODEL)
        .replace("__BUDGET_TENANT__", BUDGET_TENANT)
        .replace("__BUDGET_ACTOR__", BUDGET_ACTOR),
        encoding="utf-8",
    )


StringRawBudgetServer = r'''from __future__ import annotations

import argparse
import signal
import threading
from pathlib import Path

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.models import Message
from agent_engineering.token_usage import TokenUsage


class OfflineBudgetProvider:
    def complete(self, messages, tools=()):
        prompt = next(
            (item.content or "" for item in reversed(messages) if item.role == "user"),
            "",
        )
        return Message(
            role="assistant",
            content="Budget response: " + prompt,
            usage=TokenUsage(input_tokens=12, output_tokens=8),
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--budget-config", required=True, type=Path)
    args = parser.parse_args()
    console = AgentConsole(
        args.data, OfflineBudgetProvider, profile="m6-budget-rollback",
        model="__BUDGET_MODEL__", budget_config=args.budget_config,
        tenant_id="__BUDGET_TENANT__",
        actor_id="__BUDGET_ACTOR__",
    )
    stop = threading.Event()
    with ConsoleServer(0, console) as server:
        worker = threading.Thread(target=console.run_worker, args=(stop,), daemon=True)
        worker.start()

        def terminate(_signum, _frame):
            stop.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, terminate)
        print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        finally:
            stop.set()
            worker.join(timeout=10)


if __name__ == "__main__":
    main()
'''


@contextlib.contextmanager
def _console(
    python: pathlib.Path, output: pathlib.Path, database_dir: pathlib.Path, label: str,
):
    log = output / f"console-{label}.log"
    with log.open("wb") as stream:
        child = subprocess.Popen(
            [str(python), "-I", "-m", "agent_engineering.agent_console",
             "--data", str(database_dir), "--port", "0", "--demo"],
            cwd=output, stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and child.poll() is None:
                match = re.search(rb"Open (http://127\.0\.0\.1:\d+)\r?\n", log.read_bytes())
                if match:
                    yield match[1].decode("ascii")
                    return
                time.sleep(0.1)
            raise RuntimeError(f"{label} console did not start; inspect {log.name}")
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


@contextlib.contextmanager
def _budget_console(
    python: pathlib.Path, helper: pathlib.Path, output: pathlib.Path, database_dir: pathlib.Path,
    budget_config: pathlib.Path, label: str,
):
    log = output / f"budget-console-{label}.log"
    with log.open("wb") as stream:
        child = subprocess.Popen(
            [str(python), "-I", str(helper), "--data", str(database_dir),
             "--budget-config", str(budget_config)],
            cwd=output, stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline and child.poll() is None:
                match = re.search(rb"Open (http://127\.0\.0\.1:\d+)\r?\n", log.read_bytes())
                if match:
                    yield match[1].decode("ascii")
                    return
                time.sleep(0.1)
            detail = log.read_text(encoding="utf-8", errors="replace")[-4000:]
            raise RuntimeError(
                f"{label} budget console did not start; {log.name} tail: {detail}"
            )
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


def _build_wheel(
    python: pathlib.Path, source: pathlib.Path, destination: pathlib.Path,
) -> pathlib.Path:
    destination.mkdir(parents=True, exist_ok=False)
    subprocess.run(
        [str(python), "-m", "pip", "wheel", "--no-deps", "--wheel-dir",
         str(destination), str(source)],
        check=True, timeout=180, capture_output=True, text=True,
    )
    wheels = list(destination.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"expected one wheel in {destination.name}, found {len(wheels)}")
    return wheels[0]


def _venv_python(path: pathlib.Path) -> pathlib.Path:
    if sys.platform == "win32":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


def _sha256(path: pathlib.Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _export_for_rollback(python: pathlib.Path, database_dir: pathlib.Path) -> dict:
    code = (
        "import json, sys; from pathlib import Path; "
        "from agent_engineering.agent_console import export_legacy_runtime_state; "
        "print(json.dumps(export_legacy_runtime_state(Path(sys.argv[1]))))"
    )
    result = subprocess.run(
        [str(python), "-I", "-c", code, str(database_dir)],
        check=True, timeout=60, capture_output=True, text=True,
    )
    report = json.loads(result.stdout)
    if report.get("rollback_read_only") is not True:
        raise RuntimeError("rollback export did not declare its read-only boundary")
    if len(report.get("agent_queues", [])) < 2:
        raise RuntimeError("rollback export did not restore both Agent queues")
    return report


def _run_demo_rollback(
    baseline_python: pathlib.Path, candidate_python: pathlib.Path, output: pathlib.Path,
) -> dict:
    database_dir = output / "pre-budget-shared-agent-data"
    database_dir.mkdir()
    baseline_prompt = "baseline state before upgrade"
    baseline_run_id = hashlib.sha256(b"upgrade-rollback-baseline").hexdigest()[:32]
    with _console(
        baseline_python, output, database_dir, "pre-budget-before-upgrade",
    ) as url:
        token = _token(url)
        baseline_agent = _api(url, "/api/agents", {
            "name": "Baseline Agent", "instructions": "Persist baseline state.",
        }, token=token)
        endpoint = f"/api/agents/{baseline_agent['id']}/runs"
        submitted = _api(url, endpoint, {
            "prompt": baseline_prompt, "run_id": baseline_run_id,
        }, token=token)
        if submitted.get("id") != baseline_run_id:
            raise RuntimeError("pre-budget package did not persist the requested run ID")
        baseline_result = _await_output(
            url, endpoint, baseline_run_id, f"Demo response: {baseline_prompt}",
        )

    candidate_prompt = "candidate state after upgrade"
    candidate_run_id = hashlib.sha256(b"upgrade-rollback-candidate").hexdigest()[:32]
    with _console(candidate_python, output, database_dir, "pre-budget-candidate") as url:
        agents_after_upgrade = _api(url, "/api/agents")
        reopened_baseline = _api(
            url, f"/api/agents/{baseline_agent['id']}/runs/{baseline_run_id}",
        )
        if agents_after_upgrade != [baseline_agent] or reopened_baseline != baseline_result:
            raise RuntimeError("candidate package could not read pre-budget baseline state")
        token = _token(url)
        candidate_agent = _api(url, "/api/agents", {
            "name": "Candidate Agent", "instructions": "Persist candidate state.",
        }, token=token)
        endpoint = f"/api/agents/{candidate_agent['id']}/runs"
        submitted = _api(url, endpoint, {
            "prompt": candidate_prompt, "run_id": candidate_run_id,
        }, token=token)
        if submitted.get("id") != candidate_run_id:
            raise RuntimeError("candidate package did not persist the requested run ID")
        candidate_result = _await_output(
            url, endpoint, candidate_run_id, f"Demo response: {candidate_prompt}",
        )

    rollback_export = _export_for_rollback(candidate_python, database_dir)
    with _console(baseline_python, output, database_dir, "pre-budget-after-rollback") as url:
        agents_after_rollback = _api(url, "/api/agents")
        agents_by_id = {item.get("id"): item for item in agents_after_rollback}
        restored_baseline = _api(
            url, f"/api/agents/{baseline_agent['id']}/runs/{baseline_run_id}",
        )
        restored_candidate = _api(
            url, f"/api/agents/{candidate_agent['id']}/runs/{candidate_run_id}",
        )
        if (
            len(agents_by_id) != 2
            or agents_by_id.get(baseline_agent["id"]) != baseline_agent
            or agents_by_id.get(candidate_agent["id"]) != candidate_agent
            or restored_baseline != baseline_result
            or restored_candidate != candidate_result
        ):
            raise RuntimeError("pre-budget package could not read candidate durable state")
    return {
        "baseline_run": baseline_run_id,
        "candidate_run": candidate_run_id,
        "candidate_reads_baseline_state": True,
        "rollback_reads_candidate_state": True,
        "rollback_export_read_only": rollback_export["rollback_read_only"],
        "budget_ledger_retained_in_shared_runtime": (
            rollback_export["budget_ledger_retained_in_shared_runtime"]
        ),
    }


def _budget_summary(url: str) -> dict:
    summary = _api(url, "/api/budget")
    if summary.get("enabled") is not True:
        raise RuntimeError("budget-aware Console did not enable the shared tenant budget")
    usage = summary["usage"]
    if usage["reserved"]["model_requests"] != 0:
        raise RuntimeError("budget-aware run left an outstanding model request reservation")
    if not any(event["event_type"] == "settle" for event in summary["events"]):
        raise RuntimeError("budget audit summary did not expose a settlement event")
    return summary


def _run_budget_aware_rollback(
    baseline_python: pathlib.Path, candidate_python: pathlib.Path, output: pathlib.Path,
    helper: pathlib.Path, budget_config: pathlib.Path,
) -> dict:
    database_dir = output / "budget-aware-shared-agent-data"
    database_dir.mkdir()
    first_prompt = "budget baseline request"
    first_run_id = hashlib.sha256(b"budget-aware-baseline").hexdigest()[:32]
    with _budget_console(
        baseline_python, helper, output, database_dir, budget_config,
        "before-upgrade",
    ) as url:
        token = _token(url)
        baseline_agent = _api(url, "/api/agents", {
            "name": "Budget Agent v1", "instructions": "Return a budgeted response.",
        }, token=token)
        endpoint = f"/api/agents/{baseline_agent['id']}/runs"
        submitted = _api(url, endpoint, {
            "prompt": first_prompt, "run_id": first_run_id,
        }, token=token)
        if submitted.get("id") != first_run_id:
            raise RuntimeError("budget baseline did not persist the requested run ID")
        first_result = _await_output(
            url, endpoint, first_run_id, f"Budget response: {first_prompt}",
        )
        first_budget = _budget_summary(url)
        if first_budget["usage"]["committed"]["model_requests"] != 1:
            raise RuntimeError("baseline request was not committed to the tenant budget")

    second_prompt = "budget candidate version two request"
    second_run_id = hashlib.sha256(b"budget-aware-candidate").hexdigest()[:32]
    with _budget_console(
        candidate_python, helper, output, database_dir, budget_config,
        "after-upgrade",
    ) as url:
        if _api(url, "/api/agents") != [baseline_agent]:
            raise RuntimeError("candidate could not read the baseline Agent definition")
        reopened = _api(url, f"{endpoint}/{first_run_id}")
        if reopened != first_result:
            raise RuntimeError("candidate could not read the baseline Agent run")
        token = _token(url)
        revised = _api(url, f"/api/agents/{baseline_agent['id']}/versions", {
            "base_version": "1",
            "name": "Budget Agent v2",
            "instructions": "Return a budgeted response for version two.",
        }, token=token)
        if revised.get("version") != 2 or revised.get("id") != baseline_agent["id"]:
            raise RuntimeError("candidate did not create Agent version two")
        submitted = _api(url, endpoint, {
            "prompt": second_prompt, "run_id": second_run_id, "version": "2",
        }, token=token)
        if submitted.get("id") != second_run_id:
            raise RuntimeError("candidate v2 did not persist the requested run ID")
        second_result = _await_output(
            url, endpoint, second_run_id, f"Budget response: {second_prompt}",
        )
        second_budget = _budget_summary(url)
        if second_budget["usage"]["committed"]["model_requests"] != 2:
            raise RuntimeError("candidate v2 did not share the existing tenant budget root")
        if second_budget["tenant_account_id"] != first_budget["tenant_account_id"]:
            raise RuntimeError("tenant budget root changed during candidate upgrade")

    third_prompt = "budget rollback request"
    third_run_id = hashlib.sha256(b"budget-aware-rollback").hexdigest()[:32]
    with _budget_console(
        baseline_python, helper, output, database_dir, budget_config,
        "after-rollback",
    ) as url:
        definitions = _api(url, f"/api/agents/{baseline_agent['id']}/versions")
        if len(definitions) != 2 or definitions[0]["version"] != 2:
            raise RuntimeError("budget-aware rollback could not read candidate Agent v2")
        reopened_first = _api(url, f"{endpoint}/{first_run_id}")
        reopened_second = _api(url, f"{endpoint}/{second_run_id}")
        if reopened_first != first_result or reopened_second != second_result:
            raise RuntimeError("budget-aware rollback could not read both release runs")
        rollback_budget = _budget_summary(url)
        if (
            rollback_budget["tenant_account_id"] != first_budget["tenant_account_id"]
            or rollback_budget["usage"]["committed"]["model_requests"] != 2
        ):
            raise RuntimeError("budget-aware rollback did not preserve candidate budget usage")
        token = _token(url)
        submitted = _api(url, endpoint, {
            "prompt": third_prompt, "run_id": third_run_id, "version": "2",
        }, token=token)
        if submitted.get("id") != third_run_id:
            raise RuntimeError("rollback package did not persist the new budgeted run")
        third_result = _await_output(
            url, endpoint, third_run_id, f"Budget response: {third_prompt}",
        )
        final_budget = _budget_summary(url)
        if final_budget["usage"]["committed"]["model_requests"] != 3:
            raise RuntimeError("rollback package did not continue enforcing shared budget")
        if final_budget["usage"]["reserved"]["model_requests"] != 0:
            raise RuntimeError("rollback package left an outstanding reservation")
        if final_budget["tenant_account_id"] != first_budget["tenant_account_id"]:
            raise RuntimeError("rollback package changed the tenant budget root")

    return {
        "baseline_budget_requests": 1,
        "candidate_budget_requests": 2,
        "rollback_budget_requests": 3,
        "baseline_reads_candidate_agent_v2": True,
        "baseline_reads_candidate_runs": True,
        "candidate_reads_baseline_budget": True,
        "rollback_reads_candidate_budget": True,
        "rollback_continues_enforcing_budget": True,
        "tenant_account_id": first_budget["tenant_account_id"],
        "reserved_model_requests": final_budget["usage"]["reserved"]["model_requests"],
        "audit_events": len(final_budget["events"]),
        "baseline_run": first_run_id,
        "candidate_run": second_run_id,
        "rollback_run": third_run_id,
        "final_run_status": third_result["status"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    parser.add_argument("--baseline-ref", default=PRE_BUDGET_REF)
    parser.add_argument("--budget-baseline-ref", default=BUDGET_BASELINE_REF)
    args = parser.parse_args()
    repo = pathlib.Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        parser.error("start from a clean tracked checkout")
    candidate_sha = _git(repo, "rev-parse", "HEAD")
    baseline_sha = _git(repo, "rev-parse", args.baseline_ref)
    budget_baseline_sha = _git(repo, "rev-parse", args.budget_baseline_ref)
    output.mkdir(parents=True, exist_ok=False)

    baseline_source = output / "pre-budget-source"
    budget_baseline_source = output / "budget-baseline-source"
    baseline_venv = output / "pre-budget-venv"
    budget_baseline_venv = output / "budget-baseline-venv"
    candidate_venv = output / "candidate-venv"
    baseline_wheel_dir = output / "pre-budget-wheel"
    budget_baseline_wheel_dir = output / "budget-baseline-wheel"
    candidate_wheel_dir = output / "candidate-wheel"
    budget_config = output / "budget.json"
    budget_helper = output / "budget_console_server.py"
    report: dict = {
        "candidate_sha": candidate_sha,
        "pre_budget_baseline_sha": baseline_sha,
        "budget_aware_baseline_sha": budget_baseline_sha,
        "checks": {},
    }
    worktrees: list[pathlib.Path] = []
    try:
        for source, sha in (
            (baseline_source, baseline_sha),
            (budget_baseline_source, budget_baseline_sha),
        ):
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "add", "--detach", str(source), sha],
                check=True, timeout=60, capture_output=True, text=True,
            )
            worktrees.append(source)

        baseline_wheel = _build_wheel(
            pathlib.Path(sys.executable), baseline_source, baseline_wheel_dir,
        )
        budget_baseline_wheel = _build_wheel(
            pathlib.Path(sys.executable), budget_baseline_source, budget_baseline_wheel_dir,
        )
        candidate_wheel = _build_wheel(
            pathlib.Path(sys.executable), repo, candidate_wheel_dir,
        )

        for venv in (baseline_venv, budget_baseline_venv, candidate_venv):
            subprocess.run(
                [sys.executable, "-m", "venv", str(venv)],
                check=True, timeout=60, capture_output=True, text=True,
            )
        baseline_python = _venv_python(baseline_venv)
        budget_baseline_python = _venv_python(budget_baseline_venv)
        candidate_python = _venv_python(candidate_venv)
        for python, wheel in (
            (baseline_python, baseline_wheel),
            (budget_baseline_python, budget_baseline_wheel),
            (candidate_python, candidate_wheel),
        ):
            subprocess.run(
                [str(python), "-m", "pip", "install", str(wheel)],
                check=True, timeout=180, capture_output=True, text=True,
            )

        _write_budget_config(budget_config)
        _write_budget_server(budget_helper)
        pre_budget_rollback = _run_demo_rollback(
            baseline_python, candidate_python, output,
        )
        budget_aware_rollback = _run_budget_aware_rollback(
            budget_baseline_python, candidate_python, output,
            budget_helper, budget_config,
        )
        report["checks"] = {
            "pre_budget_baseline_wheel_sha256": _sha256(baseline_wheel),
            "budget_aware_baseline_wheel_sha256": _sha256(budget_baseline_wheel),
            "candidate_wheel_sha256": _sha256(candidate_wheel),
            "pre_budget_rollback": pre_budget_rollback,
            "budget_aware_rollback": budget_aware_rollback,
        }
        report["status"] = "passed"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        for source in reversed(worktrees):
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(source)],
                check=False, timeout=30, capture_output=True, text=True,
            )
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
