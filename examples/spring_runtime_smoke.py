"""Exercise the built Spring host and installed Python runtime on loopback."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import agent_engineering as ae


@contextmanager
def _host(java: Path, jar: Path, output: Path, database: Path):
    password = secrets.token_hex(24)
    user = "release-smoke"
    env = {
        **os.environ,
        "SPRING_SECURITY_USER_NAME": user,
        "SPRING_SECURITY_USER_PASSWORD": password,
        "SPRING_SECURITY_USER_ROLES": "RUN_READ,RUN_SUBMIT,RUN_CANCEL",
    }
    log = output / "spring.log"
    command = [
        str(java), "-jar", str(jar), "--server.address=127.0.0.1", "--server.port=0",
        f"--aep.host.python={sys.executable}", f"--aep.host.database={database}",
        "--aep.host.tenancy-file=", "--aep.host.timeout=12s",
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
                    auth = base64.b64encode(f"{user}:{password}".encode()).decode()
                    yield f"http://127.0.0.1:{match[1].decode()}", f"Basic {auth}"
                    return
                time.sleep(0.2)
            raise RuntimeError("Spring host did not start. See spring.log.")
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)


def _request(
    url: str, path: str, expected: int | tuple[int, ...], *, auth: str = "", method: str = "GET",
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


def _status(reply: dict, expected: str) -> None:
    if reply["result"]["status"] != expected:
        raise RuntimeError(f"expected run status {expected}")


class _Provider:
    def __init__(self) -> None:
        self.prompts: list[str | None] = []
        self.in_flight = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(self, messages, tools=()) -> ae.Message:
        prompt = messages[-1].content
        self.prompts.append(prompt)
        if prompt == "Wait at the cancellation boundary":
            self.in_flight.set()
            await self.release.wait()
        return ae.Message(role="assistant", content=f"offline release smoke result: {prompt}")


def _latencies(samples: list[float]) -> dict:
    ordered = sorted(samples)
    return {
        f"p{percent}": round(1000 * ordered[math.ceil(len(ordered) * percent / 100) - 1], 2)
        for percent in (50, 95)
    }


async def _load(
    url: str, auth: str, dispatcher: ae.AsyncRunDispatcher, provider: _Provider,
    runs: int, clients: int,
) -> dict:
    prompts = [f"Load smoke task {index}" for index in range(runs)]
    capacity = asyncio.Semaphore(clients)
    previous_calls = len(provider.prompts)

    async def journey(index: int, prompt: str) -> tuple[float, float]:
        run_id = f"load-{index}"
        async with capacity:
            start = time.perf_counter()
            submitted = await asyncio.to_thread(
                _request, url, "/v1/runs", 202, auth=auth, method="POST",
                body={"run_id": run_id, "input": prompt},
            )
            if submitted["result"]["run_id"] != run_id:
                raise RuntimeError(f"submit returned the wrong ID for {run_id}")
            acknowledged = time.perf_counter()
            async with asyncio.timeout(45):
                while True:
                    reply = await asyncio.to_thread(
                        _request, url, f"/v1/runs/{run_id}/result", (200, 202), auth=auth,
                    )
                    result = reply["result"]
                    if result is not None:
                        if (
                            result["run_id"] != run_id
                            or result["output"] != f"offline release smoke result: {prompt}"
                        ):
                            raise RuntimeError(f"result did not match {run_id}")
                        return acknowledged - start, time.perf_counter() - start
                    await asyncio.sleep(0.25)

    worker = asyncio.create_task(dispatcher.run_forever(poll_interval=0.05))
    start = time.perf_counter()
    try:
        results = await asyncio.gather(
            *(journey(index, prompt) for index, prompt in enumerate(prompts)),
            return_exceptions=True,
        )
        seconds = time.perf_counter() - start
    finally:
        await dispatcher.shutdown()
        await worker
    for result in results:
        if isinstance(result, BaseException):
            raise result
    calls = provider.prompts[previous_calls:]
    if Counter(calls) != Counter(prompts):
        raise RuntimeError("provider calls did not match the submitted prompts exactly once")
    timings = [result for result in results if isinstance(result, tuple)]
    return {
        "clients": clients, "submitted": runs, "completed": len(timings),
        "provider_calls": len(calls), "wall_seconds": round(seconds, 3),
        "runs_per_second": round(runs / seconds, 3),
        "submit_ms": _latencies([sample[0] for sample in timings]),
        "visible_result_ms": _latencies([sample[1] for sample in timings]),
    }


async def _exercise(url: str, auth: str, database: Path, load_runs: int, clients: int) -> dict:
    provider = _Provider()
    worker_agent = ae.AsyncAgent(
        provider=provider, tools=ae.AsyncToolRegistry(),
        checkpoint_store=ae.SQLiteFencedCheckpointStore(database),
        execution_ledger=ae.SQLiteExecutionLedger(database),
    )
    worker = ae.AsyncAgentWorker(
        worker_agent, ae.SQLiteWorkerLeaseStore(database), owner_id="spring-smoke-worker",
    )
    dispatcher = ae.AsyncRunDispatcher(
        queue=ae.SQLiteRunQueue(database), agent=worker_agent, worker=worker,
        owner_id="spring-smoke-dispatcher", enable_interventions=True,
    )

    async def http(path: str, expected: int, **kwargs) -> dict:
        return await asyncio.to_thread(_request, url, "/v1/runs" + path, expected, **kwargs)

    async def submit(run_id: str, prompt: str) -> None:
        _status(await http("", 202, method="POST", auth=auth, body={
            "run_id": run_id, "input": prompt,
        }), "pending")

    await http("", 401, method="POST", body={"run_id": "anonymous", "input": "Test"})
    await submit("completed", "Return the smoke result")
    if (await http("/completed/result", 202, auth=auth))["result"] is not None:
        raise RuntimeError("pending run already exposed a result")
    await dispatcher.run_once()
    _status(await http("/completed", 200, auth=auth), "completed")
    result = await http("/completed/result", 200, auth=auth)
    if result["result"]["output"] != "offline release smoke result: Return the smoke result":
        raise RuntimeError("unexpected completed run output")

    await submit("queued-cancel", "This must not reach the provider")
    _status(await http("/queued-cancel", 200, auth=auth, method="DELETE"), "cancelled")
    if await dispatcher.run_once() is not None or len(provider.prompts) != 1:
        raise RuntimeError("cancelled queued run was dispatched")

    await submit("active-cancel", "Wait at the cancellation boundary")
    active = asyncio.create_task(dispatcher.run_once())
    try:
        await asyncio.wait_for(provider.in_flight.wait(), timeout=10)
        _status(await http("/active-cancel", 202, auth=auth, method="DELETE"), "cancelling")
    finally:
        provider.release.set()
        await asyncio.wait_for(active, timeout=15)
    _status(await http("/active-cancel", 200, auth=auth), "cancelled")
    no_result = await http("/active-cancel/result", 409, auth=auth)
    if (
        "result" in no_result or len(provider.prompts) != 2
        or await dispatcher.run_once() is not None
    ):
        raise RuntimeError("cancelled active run exposed a result or was dispatched again")
    report = {
        "anonymous_submit": 401, "completed": {"submit": 202, "result": 200},
        "queued_cancel": {"delete": 200, "provider_calls": 0},
        "active_cancel": {"delete": 202, "status": "cancelled", "result": 409, "provider_calls": 1},
    }
    if load_runs:
        report["local_load"] = await _load(url, auth, dispatcher, provider, load_runs, clients)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--java", required=True, type=Path)
    parser.add_argument("--jar", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--load-runs", type=int, default=0)
    parser.add_argument("--load-clients", type=int, default=4)
    args = parser.parse_args()
    if not 0 <= args.load_runs <= 64 or not 1 <= args.load_clients <= 8:
        parser.error("load runs must be 0–64, and concurrent clients must be 1–8")
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if Path(ae.__file__).resolve().is_relative_to(repo):
        parser.error("run from a Python environment with the installed candidate wheel")
    java = args.java.resolve(strict=True)
    jar = args.jar.resolve(strict=True)
    with jar.open("rb") as artifact:
        jar_sha256 = hashlib.file_digest(artifact, "sha256").hexdigest()
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, timeout=20,
    ).strip()
    output.mkdir(parents=True, exist_ok=False)
    database = output / "runtime.sqlite"
    report = {
        "commit": commit, "jar_sha256": jar_sha256,
        "python_package_version": version("agent-engineering-platform"),
    }
    try:
        with _host(java, jar, output, database) as (url, auth):
            report.update(asyncio.run(
                _exercise(url, auth, database, args.load_runs, args.load_clients)
            ), status="passed")
    except (OSError, ValueError, RuntimeError, LookupError, subprocess.SubprocessError) as exc:
        report.update(status="failed", error=str(exc))
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
