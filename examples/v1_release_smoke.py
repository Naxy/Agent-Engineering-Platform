"""Check installed V1.0 candidate journeys in disposable local state."""

from __future__ import annotations

import argparse
import json
import platform
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from urllib.request import Request, urlopen
from uuid import uuid4

import agent_engineering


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


def _agent_journey(output: Path) -> dict:
    prompt = "V1.0 release smoke"
    run_id = uuid4().hex
    with _console(output, "first") as url:
        with urlopen(url, timeout=5) as reply:
            page = reply.read().decode("utf-8")
        token = re.search(r'<script nonce="([a-f0-9]{64})">', page)
        if token is None:
            raise RuntimeError("installed console page did not contain the authorization token")
        definition = _api(url, "/api/agents", {
            "name": "Release smoke", "instructions": "Return the smoke test result.",
        }, token=token[1])
        endpoint = f"/api/agents/{definition['id']}/runs"
        data = {"prompt": prompt, "run_id": run_id}
        first = _api(url, endpoint, data, token=token[1])
        repeated = _api(url, endpoint, data, token=token[1])
        if first["id"] != run_id or repeated["id"] != run_id:
            raise RuntimeError("console did not preserve the run ID across repeated submission")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = _api(url, f"{endpoint}/{run_id}")
            if result["status"] in {"completed", "dead"}:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("console run did not finish in time")
        if result["status"] != "completed" or result["output"] != f"Demo response: {prompt}":
            raise RuntimeError(f"unexpected console result: {result}")
    with _console(output, "restarted") as url:
        registered = _api(url, "/api/agents")
        reopened = _api(url, f"{endpoint}/{run_id}")
        if registered != [definition] or reopened != result:
            raise RuntimeError("registered agent or run result changed after restart")
    return {**result, "idempotent_submission": True, "reopened_after_restart": True}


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
