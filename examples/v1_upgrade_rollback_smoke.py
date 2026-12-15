"""Exercise package upgrade and rollback against one durable Agent Console database.

Builds baseline and candidate wheels from the first parent and current checkout,
installs them into isolated virtual environments, and verifies that both versions
can read the same persisted Agent definitions and run results.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args], text=True, timeout=30,
    ).strip()


def _api(url: str, path: str, body: dict | None = None, *, token: str = "") -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url + path, data, {
        "Content-Type": "application/json", "X-Console-Token": token,
    })
    try:
        with urlopen(request, timeout=10) as reply:
            return json.load(reply)
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(
            f"{path} returned HTTP {error.code}: {detail}"
        ) from error


def _token(url: str) -> str:
    with urlopen(url, timeout=10) as reply:
        page = reply.read().decode("utf-8")
    match = re.search(r'<script nonce="([a-f0-9]{64})">', page)
    if match is None:
        raise RuntimeError("console page did not expose its authorization token")
    return match[1]


def _await_output(url: str, endpoint: str, run_id: str, prompt: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        result = _api(url, f"{endpoint}/{run_id}")
        if (
            result.get("status") == "completed"
            and result.get("output") == f"Demo response: {prompt}"
        ):
            return result
        if result.get("status") in {"completed", "dead"}:
            raise RuntimeError(f"unexpected persisted run state: {result}")
        time.sleep(0.25)
    raise RuntimeError(f"run {run_id} did not complete before the smoke deadline")


@contextmanager
def _console(python: Path, output: Path, database_dir: Path, label: str):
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


def _build_wheel(python: Path, source: Path, destination: Path) -> Path:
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


def _venv_python(path: Path) -> Path:
    if sys.platform == "win32":
        return path / "Scripts" / "python.exe"
    return path / "bin" / "python"


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _export_for_rollback(python: Path, database_dir: Path) -> dict:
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
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-ref", default="HEAD^1")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if _git(repo, "status", "--porcelain", "--untracked-files=no"):
        parser.error("start from a clean tracked checkout")
    candidate_sha = _git(repo, "rev-parse", "HEAD")
    baseline_sha = _git(repo, "rev-parse", args.baseline_ref)
    output.mkdir(parents=True, exist_ok=False)
    baseline_source = output / "baseline-source"
    baseline_venv = output / "baseline-venv"
    candidate_venv = output / "candidate-venv"
    database_dir = output / "shared-agent-data"
    baseline_wheel_dir = output / "baseline-wheel"
    candidate_wheel_dir = output / "candidate-wheel"
    report: dict = {
        "candidate_sha": candidate_sha,
        "baseline_sha": baseline_sha,
        "checks": {},
    }
    worktree_added = False
    try:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "add", "--detach",
             str(baseline_source), baseline_sha],
            check=True, timeout=60, capture_output=True, text=True,
        )
        worktree_added = True
        baseline_wheel = _build_wheel(Path(sys.executable), baseline_source, baseline_wheel_dir)
        candidate_wheel = _build_wheel(Path(sys.executable), repo, candidate_wheel_dir)
        subprocess.run(
            [sys.executable, "-m", "venv", str(baseline_venv)],
            check=True, timeout=60, capture_output=True, text=True,
        )
        subprocess.run(
            [sys.executable, "-m", "venv", str(candidate_venv)],
            check=True, timeout=60, capture_output=True, text=True,
        )
        baseline_python = _venv_python(baseline_venv)
        candidate_python = _venv_python(candidate_venv)
        for python, wheel in (
            (baseline_python, baseline_wheel),
            (candidate_python, candidate_wheel),
        ):
            subprocess.run(
                [str(python), "-m", "pip", "install", str(wheel)],
                check=True, timeout=180, capture_output=True, text=True,
            )
        database_dir.mkdir()
        baseline_prompt = "baseline state before upgrade"
        baseline_run_id = hashlib.sha256(b"upgrade-rollback-baseline").hexdigest()[:32]
        with _console(baseline_python, output, database_dir, "baseline-before-upgrade") as url:
            token = _token(url)
            baseline_agent = _api(url, "/api/agents", {
                "name": "Baseline Agent", "instructions": "Persist baseline state.",
            }, token=token)
            endpoint = f"/api/agents/{baseline_agent['id']}/runs"
            submitted = _api(url, endpoint, {
                "prompt": baseline_prompt, "run_id": baseline_run_id,
            }, token=token)
            if submitted.get("id") != baseline_run_id:
                raise RuntimeError("baseline package did not persist the requested run ID")
            baseline_result = _await_output(url, endpoint, baseline_run_id, baseline_prompt)

        candidate_prompt = "candidate state after upgrade"
        candidate_run_id = hashlib.sha256(b"upgrade-rollback-candidate").hexdigest()[:32]
        with _console(candidate_python, output, database_dir, "candidate-upgrade") as url:
            agents_after_upgrade = _api(url, "/api/agents")
            reopened_baseline = _api(
                url, f"/api/agents/{baseline_agent['id']}/runs/{baseline_run_id}",
            )
            if agents_after_upgrade != [baseline_agent] or reopened_baseline != baseline_result:
                raise RuntimeError("candidate package could not read baseline durable state")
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
            candidate_result = _await_output(url, endpoint, candidate_run_id, candidate_prompt)

        rollback_export = _export_for_rollback(candidate_python, database_dir)
        with _console(baseline_python, output, database_dir, "baseline-after-rollback") as url:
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
                raise RuntimeError(
                    "baseline rollback package could not read candidate durable state"
                )

        report["checks"] = {
            "baseline_wheel_sha256": _sha256(baseline_wheel),
            "candidate_wheel_sha256": _sha256(candidate_wheel),
            "baseline_agent_run": baseline_run_id,
            "candidate_agent_run": candidate_run_id,
            "candidate_reads_baseline_state": True,
            "rollback_reads_candidate_state": True,
            "rollback_export_read_only": rollback_export["rollback_read_only"],
            "shared_database": str(database_dir.name),
            "rollback_export": rollback_export,
        }
        report["status"] = "passed"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        report.update(status="failed", error=str(exc))
    finally:
        if worktree_added:
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(baseline_source)],
                check=False, timeout=30, capture_output=True, text=True,
            )
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
