"""Check installed V1.0 candidate journeys in disposable local state."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import agent_engineering
from agent_engineering.coding_backup import backup_coding_database
from agent_engineering.coding_operations import inspect_coding_run


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, timeout=20)


def _verify_install(repo: Path) -> int:
    installed = Path(agent_engineering.__file__).resolve().parent
    if installed.is_relative_to(repo):
        raise ValueError("install the wheel outside the checkout before running the smoke")
    source = repo / "agent_python" / "src" / "agent_engineering"
    expected = {path.relative_to(source) for path in source.rglob("*")
                if path.suffix in {".py", ".html"}}
    if not expected:
        raise ValueError("Agent package source files were not found")
    actual = {path.relative_to(installed) for path in installed.rglob("*")
              if path.suffix in {".py", ".html"}}
    if expected != actual:
        raise ValueError("installed package file inventory differs from the checkout")
    for relative in sorted(expected):
        if (source / relative).read_text("utf-8") != (installed / relative).read_text("utf-8"):
            raise ValueError(f"installed package differs from the checkout: {relative}")
    return len(expected)


@contextmanager
def _console(output: Path, label: str):
    log = output / f"console-{label}.log"
    with log.open("wb") as stream:
        child = subprocess.Popen(
            [sys.executable, "-I", "-m", "agent_engineering.agent_console",
             "--data", str(output / "console"), "--port", "0", "--demo"],
            stdout=stream, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and child.poll() is None:
                match = re.search(rb"Open (http://127\.0\.0\.1:\d+)\r?\n", log.read_bytes())
                if match:
                    yield match[1].decode("ascii")
                    return
                time.sleep(0.1)
            raise RuntimeError(f"console did not start, see {log.name}")
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


def _api(url: str, path: str, body: dict | None = None, *, token: str = ""):
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url + path, data, {
        "Content-Type": "application/json", "X-Console-Token": token,
    })
    with urlopen(request, timeout=5) as reply:
        return json.load(reply)


def _token(url: str) -> str:
    with urlopen(url, timeout=5) as reply:
        page = reply.read().decode("utf-8")
    match = re.search(r'<script nonce="([a-f0-9]{64})">', page)
    if match is None:
        raise RuntimeError("installed console page did not contain the authorization token")
    return match[1]


def _await_output(url: str, endpoint: str, run_id: str, prompt: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = _api(url, f"{endpoint}/{run_id}")
        if result["status"] == "completed" and result["output"] == f"Demo response: {prompt}":
            return result
        if result["status"] in {"completed", "dead"}:
            raise RuntimeError(f"unexpected console result: {result}")
        time.sleep(0.25)
    raise RuntimeError(f"console run {run_id} did not finish in time")


def _console_burst(url: str, endpoint: str) -> dict:
    token = _token(url)
    requests = [{"run_id": uuid4().hex, "prompt": f"Release smoke task {i}"} for i in range(8)]

    def submit_and_check(data: dict) -> dict:
        submitted = _api(url, endpoint, data, token=token)
        if submitted["id"] != data["run_id"]:
            raise RuntimeError("concurrent console submission returned the wrong run ID")
        return _await_output(url, endpoint, submitted["id"], data["prompt"])

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        completed = list(pool.map(submit_and_check, requests))
    return {
        "clients": 4, "submitted": len(requests), "completed": len(completed),
        "run_ids": [item["id"] for item in completed],
        "seconds": round(time.perf_counter() - started, 3),
    }


def _agent_journey(output: Path) -> dict:
    prompt = "V1.0 release smoke"
    run_id = uuid4().hex
    with _console(output, "first") as url:
        token = _token(url)
        definition = _api(url, "/api/agents", {
            "name": "Release smoke", "instructions": "Return the smoke test result.",
        }, token=token)
        endpoint = f"/api/agents/{definition['id']}/runs"
        data = {"prompt": prompt, "run_id": run_id}
        first = _api(url, endpoint, data, token=token)
        repeated = _api(url, endpoint, data, token=token)
        if first["id"] != run_id or repeated["id"] != run_id:
            raise RuntimeError("console did not preserve the run ID across repeated submission")
        result = _await_output(url, endpoint, run_id, prompt)
    with _console(output, "restarted") as url:
        registered = _api(url, "/api/agents")
        reopened = _api(url, f"{endpoint}/{run_id}")
        if registered != [definition] or reopened != result:
            raise RuntimeError("registered agent or run result changed after restart")
        burst = _console_burst(url, endpoint)
    return {
        **result, "idempotent_submission": True, "reopened_after_restart": True,
        "concurrent_smoke": burst,
    }


def _coding_journey(repo: Path, output: Path) -> dict:
    with (output / "coding.jsonl").open("w", encoding="utf-8") as log, (
        output / "coding.stderr.log"
    ).open("w", encoding="utf-8") as errors:
        subprocess.run(
            [sys.executable, "-I", str(repo / "examples" / "m3_metrics_workflow.py"),
             str(output / "coding")],
            input="approve\napprove\naccept\n", text=True, stdout=log, stderr=errors,
            check=True, timeout=120,
        )
    rows = [json.loads(line) for line in (output / "coding.jsonl").read_text("utf-8").splitlines()]
    reviewed = [row for row in rows if row["event"] == "review"]
    exits = [row["validation"][-1]["exit_code"] for row in reviewed]
    delivery = rows[-1]
    if exits != [1, 0] or delivery.get("status") != "accepted":
        raise RuntimeError("coding workflow did not deliver the expected failed-to-passed repair")
    return {
        "validation_exit_codes": exits,
        "base_commit": delivery["base_commit"],
        "run_ids": [row["run_id"] for row in reviewed],
        "status": delivery["status"],
    }


def _review_coding_journey(output: Path, coding: dict) -> dict:
    goal = "Review the accepted Coding Agent run evidence:\n" + json.dumps(coding)
    roles = ("implementation", "validation", "review")
    with _console(output, "coding-review") as url:
        token = _token(url)
        steps = []
        for role in roles:
            agent = _api(url, "/api/agents", {
                "name": f"Coding {role}", "instructions": f"Review coding {role} evidence.",
            }, token=token)
            steps.append({
                "id": role, "title": role.capitalize(), "agent_id": agent["id"],
                "agent_version": agent["version"],
                "dependencies": list(roles[:2]) if role == "review" else [],
            })
        workflow = _api(url, "/api/workflows", {
            "name": "Review Coding Agent delivery", "steps": steps,
        }, token=token)
        run_id = uuid4().hex
        endpoint = f"/api/workflows/{workflow['id']}/runs"
        _api(url, endpoint, {
            "goal": goal, "run_id": run_id, "version": workflow["version"],
        }, token=token)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = _api(url, f"{endpoint}/{run_id}")
            if result["status"] not in {"pending", "in_progress"}:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("coding review workflow did not finish in time")
        if result["status"] != "succeeded":
            raise RuntimeError("coding review workflow did not succeed")
        if any(run not in result["results"]["review"] for run in coding["run_ids"]):
            raise RuntimeError("coding review lost its originating run IDs")
        if sorted((span["step_id"], span["status"]) for span in result["trace"]) != [
            (role, "ok") for role in sorted(roles)
        ]:
            raise RuntimeError("coding review did not retain a successful trace for each step")
    with _console(output, "coding-review-restarted") as url:
        if _api(url, f"{endpoint}/{run_id}") != result:
            raise RuntimeError("coding review results or trace changed after restart")
    return {
        "workflow_id": workflow["id"], "run_id": run_id, "status": result["status"],
        "coding_run_ids": coding["run_ids"], "trace": result["trace"],
        "reopened_after_restart": True,
    }


def _recovery_journey(repo: Path, output: Path) -> dict:
    source = output / "recovery-source"
    target = output / "recovery-target"
    script = repo / "examples" / "durable_coding_end_to_end.py"

    def invoke(mode: str, destination: Path, user_input: str) -> list[dict]:
        command = [sys.executable, "-I", str(script), mode, str(destination)]
        result = subprocess.run(
            command, input=user_input, text=True, capture_output=True, timeout=45,
        )
        (output / f"{destination.name}.jsonl").write_text(result.stdout, encoding="utf-8")
        (output / f"{destination.name}.stderr.log").write_text(result.stderr, encoding="utf-8")
        result.check_returncode()
        return [json.loads(line) for line in result.stdout.splitlines()]

    prepared = invoke("--prepare-recovery", source, "approve\n")[-1]
    if prepared.get("event") != "submitted" or prepared.get("queue_status") != "pending":
        raise RuntimeError("backup fixture did not leave an approved pending run")
    run_id = prepared["run_id"]
    source_db = source / "coding.sqlite"
    source_digest = hashlib.sha256(source_db.read_bytes()).hexdigest()
    archive = backup_coding_database(source_db, output / "coding-snapshot.sqlite")
    archive_digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    target.mkdir()
    shutil.copytree(source / "workspace", target / "workspace")
    restored = backup_coding_database(archive, target / "coding.sqlite")
    before = inspect_coding_run(restored, run_id)
    resumed = invoke("--resume-recovery", target, "")[-1]
    after = inspect_coding_run(restored, run_id)
    original = inspect_coding_run(source_db, run_id)
    if (
        before is None or before.final_report_committed or before.queue_status != "pending"
        or resumed.get("event") != "report" or resumed.get("run_id") != run_id
        or resumed["report"]["status"] != "succeeded"
        or after is None or not after.final_report_committed or after.queue_status != "completed"
        or after.attempts != 1 or after.unresolved_operations != 0
        or original != before or hashlib.sha256(source_db.read_bytes()).hexdigest() != source_digest
        or hashlib.sha256(archive.read_bytes()).hexdigest() != archive_digest
    ):
        raise RuntimeError("backup recovery did not preserve and complete the approved run")
    return {
        "run_id": run_id, "snapshot_sha256": archive_digest,
        "queue_before": before.queue_status, "queue_after": after.queue_status,
        "attempts": after.attempts, "unresolved_operations": after.unresolved_operations,
        "validation_status": resumed["report"]["validation_results"][0]["status"],
        "final_report_committed": after.final_report_committed, "source_unchanged": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New directory outside checkout")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        parser.error("start from a clean tracked checkout")
    commit = _git(repo, "rev-parse", "HEAD").strip()
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "commit": commit, "os": platform.platform(), "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version, "package_version": version("agent-engineering-platform"),
        "checks": {},
    }
    stage = "installed_package"
    try:
        report["checks"][stage] = {"matching_files": _verify_install(repo)}
        stage = "agent_console"
        report["checks"][stage] = _agent_journey(output)
        stage = "coding_workflow"
        report["checks"][stage] = _coding_journey(repo, output)
        stage = "coding_review_workflow"
        report["checks"][stage] = _review_coding_journey(
            output, report["checks"]["coding_workflow"],
        )
        stage = "backup_recovery"
        report["checks"][stage] = _recovery_journey(repo, output)
        stage = "checkout"
        if commit != _git(repo, "rev-parse", "HEAD").strip() or _git(
            repo, "status", "--porcelain", "--untracked-files=no",
        ):
            raise RuntimeError("checkout changed during the smoke")
        report["status"] = "passed"
    except (OSError, ValueError, RuntimeError, LookupError, subprocess.SubprocessError) as exc:
        report.update(status="failed", failed_stage=stage, error=str(exc))
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
