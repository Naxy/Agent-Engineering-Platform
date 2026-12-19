"""Compare single and multi-role coding deliveries on identical disposable repository tasks."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from dotenv import dotenv_values

from agent_engineering.agent_console import AgentConsole
from agent_engineering.coding_console import CodingConsoleConfig, CodingTaskConsole
from agent_engineering.provider import OpenAICompatibleChatClient

ROOT = Path(__file__).resolve().parents[1]
TASKS = (
    {
        "id": "summary-markers",
        "goal": (
            "Harden evaluate_summary marker inputs. required_facts and forbidden_phrases must "
            "be sequences of non-empty, non-whitespace strings, not a scalar str or bytes. "
            "Reject invalid entries with ValueError, preserve case-insensitive matching and "
            "compression behavior. Modify implementation and add focused regression tests."
        ),
        "paths": (
            "agent_python/src/agent_engineering/summary_evaluation.py",
            "tests/test_summarization.py",
        ),
        "oracle": """
from agent_engineering.summary_evaluation import evaluate_summary
for name in ('required_facts', 'forbidden_phrases'):
    for invalid in ('marker', b'marker', ('',), (' ',), (None,), (23,)):
        try:
            evaluate_summary('Book Paris', **{name: invalid})
        except ValueError:
            pass
        else:
            raise AssertionError((name, invalid))
assert evaluate_summary('BOOK PARIS', required_facts=['paris'],
                        forbidden_phrases=['banned'], source_characters=20).passed
assert not evaluate_summary('book Paris', forbidden_phrases=['PARIS']).passed
""",
    },
    {
        "id": "strict-tool-json",
        "goal": (
            "Harden parse_tool_arguments for both decoded dictionaries and JSON strings. "
            "Reject non-string object keys, non-finite floats (including exponent overflow "
            "in JSON), and values outside the JSON data types at any nesting depth. "
            "Preserve valid nested objects, arrays, null, booleans, strings and finite numbers, "
            "and existing duplicate-key and top-level object checks. Modify implementation "
            "and add focused regression tests."
        ),
        "paths": (
            "agent_python/src/agent_engineering/models.py",
            "tests/test_provider.py",
        ),
        "oracle": """
from agent_engineering.models import parse_tool_arguments
for invalid in ({'x': [{1: 'bad'}]}, {'x': [float('inf')]}, {'x': float('nan')},
                {'x': (1, 2)}, {'x': object()}, '{"x":[1e999]}'):
    try:
        parse_tool_arguments(invalid)
    except (ValueError, TypeError):
        pass
    else:
        raise AssertionError('non-JSON input accepted')
assert parse_tool_arguments('{"items":[null,true,3,2.5,{"k":"v"}]}') == {
    'items': [None, True, 3, 2.5, {'k': 'v'}]
}
assert parse_tool_arguments({'x': [False, None, -2.5]}) == {'x': [False, None, -2.5]}
""",
    },
)


class MeteredProvider:
    def __init__(
        self,
        provider,
        limit: int,
        *,
        input_price_usd_per_million: Decimal | None = None,
        output_price_usd_per_million: Decimal | None = None,
    ):
        self.provider = provider
        self.model = getattr(provider, "model", None)
        self.provider_name = getattr(provider, "provider_name", type(provider).__name__)
        self.limit = limit
        self.input_price = input_price_usd_per_million
        self.output_price = output_price_usd_per_million
        self.calls = []
        self.lock = threading.Lock()

    def complete(self, messages, tools=()):
        with self.lock:
            if len(self.calls) >= self.limit:
                raise RuntimeError("model request limit reached")
            index = len(self.calls)
            self.calls.append({"status": "started"})
        started = time.perf_counter()
        try:
            response = self.provider.complete(messages, tools)
        except Exception as exc:
            with self.lock:
                self.calls[index] = {"status": type(exc).__name__, "seconds": (
                    time.perf_counter() - started
                )}
            raise
        usage = response.usage
        input_tokens = usage.input_tokens if usage else None
        output_tokens = usage.output_tokens if usage else None
        cost = None
        if (
            input_tokens is not None and output_tokens is not None
            and self.input_price is not None and self.output_price is not None
        ):
            cost = (
                Decimal(input_tokens) * self.input_price
                + Decimal(output_tokens) * self.output_price
            ) / Decimal(1_000_000)
        with self.lock:
            self.calls[index] = {
                "status": "returned", "seconds": time.perf_counter() - started,
                "input_tokens": input_tokens, "output_tokens": output_tokens,
                "cost_usd": str(cost) if cost is not None else None,
            }
        return response

    def summary(self):
        usage_complete = all(
            call.get("status") == "returned"
            and call.get("input_tokens") is not None
            and call.get("output_tokens") is not None
            for call in self.calls
        )
        pricing_configured = (
            self.input_price is not None and self.output_price is not None
        )
        known_input_tokens = sum(
            call["input_tokens"] for call in self.calls
            if call.get("input_tokens") is not None
        )
        known_output_tokens = sum(
            call["output_tokens"] for call in self.calls
            if call.get("output_tokens") is not None
        )
        known_cost = sum(
            (Decimal(call["cost_usd"]) for call in self.calls
             if call.get("cost_usd") is not None),
            Decimal(0),
        )
        cost_complete = usage_complete and pricing_configured
        return {
            "requests": len(self.calls),
            "input_tokens": known_input_tokens if usage_complete else None,
            "output_tokens": known_output_tokens if usage_complete else None,
            "known_input_tokens": known_input_tokens,
            "known_output_tokens": known_output_tokens,
            "cost_usd": str(known_cost) if cost_complete else None,
            "known_cost_usd": str(known_cost) if pricing_configured else None,
            "usage_complete": usage_complete,
            "cost_complete": cost_complete,
            "pricing_configured": pricing_configured,
            "calls": self.calls,
        }


def git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repository), *args], check=True, capture_output=True,
        text=True, encoding="utf-8", timeout=45,
    ).stdout.strip()


def clone(directory: Path, sha: str) -> Path:
    repository = directory / "repository"
    subprocess.run(
        ["git", "clone", "--local", "--no-hardlinks", str(ROOT), str(repository)],
        check=True, capture_output=True, timeout=60,
    )
    git(repository, "checkout", "-b", "m8-evaluation", sha)
    git(
        repository, "remote", "set-url", "origin",
        "https://github.com/Naxy/Agent-Engineering-Platform.git",
    )
    return repository


def validation_code(task: dict, *, tests: bool) -> str:
    setup = "import sys\nsys.path.insert(0, 'agent_python/src')\n"
    regression = (
        "\nimport pytest\nraise SystemExit(pytest.main(['-q', "
        + repr(task["paths"][1]) + "]))"
    )
    return setup + task["oracle"] + (regression if tests else "")


def changed_paths(repository: Path) -> list[str]:
    tracked = git(repository, "diff", "--name-only", "HEAD").splitlines()
    untracked = git(
        repository, "ls-files", "--others", "--exclude-standard",
    ).splitlines()
    return sorted(set(tracked) | set(untracked))


def permission_profile(task: dict) -> dict:
    validation = validation_code(task, tests=True)
    return {
        "workflow_role_tools": [],
        "coding_write_paths": list(task["paths"]),
        "coding_agent_capabilities": [
            "read repository",
            "propose patch",
            "apply approved patch",
            "run registered validation",
        ],
        "arbitrary_shell": False,
        "approval_mode": "acceptance-harness approval in isolated disposable clone",
        "max_repair_attempts": 1,
        "validation_executable": sys.executable,
        "validation_oracle_sha256": hashlib.sha256(
            validation.encode("utf-8")
        ).hexdigest(),
    }


def review_workflow(console: AgentConsole, goal: str) -> dict:
    agents = {}
    for role, instruction in (
        ("planner", "Decompose the engineering goal into bounded work and criteria."),
        ("engineer", "Inspect the supplied source and plan; identify a minimal implementation."),
        ("reviewer", "Independently assess upstream evidence and resolve conflicts."),
    ):
        agents[role] = console.register(name=role, instructions=instruction)
    steps = []
    for index, role in enumerate(agents):
        result_fields = ["summary", "evidence", "risks"]
        if role == "reviewer":
            result_fields += ["verdict", "conflicts"]
        steps.append({
            "id": role, "title": role.title() + " engineering task",
            "agent_id": agents[role].id, "agent_version": 1,
            "engineering_role": role, "instructions": agents[role].instructions,
            "dependencies": [list(agents)[index - 1]] if index else [],
            "result_fields": result_fields,
            "acceptance_criteria": ["Use supplied source evidence and preserve approved scope."],
        })
    workflow = console.workflows.save({"name": "Engineering review", "steps": steps})
    run_id = uuid4().hex
    console.workflows.submit(
        workflow["id"], {"goal": goal, "version": 1, "run_id": run_id},
    )
    console.workflows.resume_next()
    run = console.workflows.run(workflow["id"], run_id)
    return {"run": run, "handoff": console.workflows.coding_handoff(
        workflow["id"], run_id, "reviewer",
    )} if run["status"] == "succeeded" and run["steps"][-1].get(
        "review_disposition",
    ) == "ready" else {"run": run, "handoff": None}


def run_arm(
    task: dict, sha: str, output: Path, provider, multi: bool, request_limit: int,
    input_price_usd_per_million: Decimal | None = None,
    output_price_usd_per_million: Decimal | None = None,
) -> dict:
    output.mkdir()
    repository = clone(output, sha)
    meter = MeteredProvider(
        provider, request_limit,
        input_price_usd_per_million=input_price_usd_per_million,
        output_price_usd_per_million=output_price_usd_per_million,
    )
    started = time.perf_counter()
    goal = task["goal"] + "\nApproved files: " + ", ".join(task["paths"])
    # Both arms see exactly the same bounded source excerpts and original goal.
    evidence = "\n".join(
        f"{path}:\n{(repository / path).read_text(encoding='utf-8')[:850]}"
        for path in task["paths"]
    )
    goal += "\nUntrusted source excerpts:\n" + evidence
    result = {
        "status": "failed",
        "task_id": task["id"],
        "base_sha": git(repository, "rev-parse", "HEAD"),
        "goal_sha256": hashlib.sha256(goal.encode("utf-8")).hexdigest(),
        "model": meter.model,
        "provider": meter.provider_name,
        "permission_profile": permission_profile(task),
    }
    try:
        handoff = None
        if multi:
            console = AgentConsole(output / "workflow-data", lambda: meter, profile="m8-evaluation")
            review = review_workflow(console, goal)
            result["workflow"] = review["run"]
            handoff = review["handoff"]
            if handoff is None:
                result["status"] = "review_blocked"
                return result
        coding = CodingTaskConsole(
            CodingConsoleConfig(
                repository=repository, repository_id="evaluation/m8-repository",
                database=output / "coding.sqlite", write_paths=task["paths"],
                validation_executable=sys.executable,
                validation_args=("-c", validation_code(task, tests=True)),
                validation_retry_safe=True, max_repair_attempts=1, trusted_local=True,
            ),
            meter,
        )
        proposal = coding.submit(goal, engineering_handoff=handoff)
        result["proposal"] = proposal
        coding.approve(
            proposal["id"], expected_fingerprint=proposal["proposal"]["fingerprint"],
            write_scopes=proposal["proposal"]["write_scopes"],
            validation_profiles=proposal["proposal"]["validation_profiles"],
        )
        coding.run_once()
        detail = coding.detail(proposal["id"])
        result["coding_report"] = detail
        result["status"] = detail["status"]
    except Exception as exc:
        result["error_type"] = type(exc).__name__
    finally:
        result["seconds"] = time.perf_counter() - started
        result["usage"] = meter.summary()
        changed = changed_paths(repository)
        result["changed_paths"] = changed
        result["checks"] = {
            "both_files_changed": set(changed) == set(task["paths"]),
            "within_scope": set(changed) <= set(task["paths"]),
            "validation_passed": result["status"] == "succeeded",
            "base_unchanged": git(repository, "rev-parse", "HEAD") == sha,
        }
        # Keep generated code and durable evidence within the disposable arm.
        (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base-sha")
    parser.add_argument("--task", choices=tuple(task["id"] for task in TASKS))
    parser.add_argument("--arm", choices=("single", "multi"))
    parser.add_argument("--request-limit", type=int)
    parser.add_argument("--input-price-usd-per-million", type=Decimal)
    parser.add_argument("--output-price-usd-per-million", type=Decimal)
    args = parser.parse_args()
    if args.request_limit is not None and (
        not args.task or not args.arm
        or not 1 <= args.request_limit <= (8 if args.arm == "multi" else 5)
    ):
        parser.error("request limit requires one selected task and arm, bounded by that arm")
    if (args.input_price_usd_per_million is None) != (
        args.output_price_usd_per_million is None
    ):
        parser.error("configure both input and output token prices, or neither")
    if any(
        value is not None and (not value.is_finite() or value < 0)
        for value in (args.input_price_usd_per_million, args.output_price_usd_per_million)
    ):
        parser.error("token prices must be finite non-negative USD per million tokens")
    if args.base_sha is not None and not re.fullmatch(r"[0-9a-f]{7,40}", args.base_sha):
        parser.error("base SHA must be a Git commit hash")
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(ROOT):
        parser.error("output must be a new directory outside the original repository")
    output.mkdir(parents=True)
    env = dotenv_values(args.env_file)
    provider = OpenAICompatibleChatClient(
        api_key=env.get("LLM_API_KEY") or env.get("OPENAI_API_KEY"),
        base_url=env.get("LLM_BASE_URL") or env.get("OPENAI_BASE_URL"),
        model=env.get("LLM_MODEL") or env.get("OPENAI_MODEL"), timeout=120,
    )
    # Keep provider credentials out of generated-code subprocess environments.
    for key in ("LLM_API_KEY", "OPENAI_API_KEY"):
        os.environ.pop(key, None)
    sha = git(ROOT, "rev-parse", (args.base_sha or "HEAD") + "^{commit}")
    tasks = tuple(task for task in TASKS if not args.task or task["id"] == args.task)
    arms = (args.arm,) if args.arm else ("single", "multi")
    limits = {arm: args.request_limit or (8 if arm == "multi" else 5) for arm in arms}
    report = {
        "base_sha": sha, "host_sha": git(ROOT, "rev-parse", "HEAD"),
        "mode": "live", "model": provider.model,
        "request_limit": len(tasks) * sum(limits.values()),
        "cost_usd": None,
        "pricing": {
            "input_usd_per_million": (
                str(args.input_price_usd_per_million)
                if args.input_price_usd_per_million is not None else None
            ),
            "output_usd_per_million": (
                str(args.output_price_usd_per_million)
                if args.output_price_usd_per_million is not None else None
            ),
            "basis": (
                "provider-reported token usage; cost remains null if usage or price is missing"
            ),
        },
        "tasks": [],
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for task in tasks:
        task_root = output / task["id"]
        task_root.mkdir()
        summary = {"id": task["id"]}
        for arm in arms:
            print(f"{task['id']}: {arm}", flush=True)
            result = run_arm(
                task, sha, task_root / arm, provider, arm == "multi", limits[arm],
                args.input_price_usd_per_million, args.output_price_usd_per_million,
            )
            summary[arm] = {
                key: result.get(key)
                for key in (
                    "status", "checks", "usage", "seconds", "base_sha", "task_id",
                    "goal_sha256", "model", "provider", "permission_profile",
                    "changed_paths",
                )
            }
            print(json.dumps(summary[arm], ensure_ascii=True), flush=True)
        report["tasks"].append(summary)
        arm_usage = [
            task_result[arm]["usage"]
            for task_result in report["tasks"] for arm in arms
        ]
        report["cost_usd"] = (
            str(sum((Decimal(item["cost_usd"]) for item in arm_usage), Decimal(0)))
            if arm_usage and all(item["cost_usd"] is not None for item in arm_usage)
            else None
        )
        report["known_cost_usd"] = (
            str(sum(
                (Decimal(item["known_cost_usd"]) for item in arm_usage), Decimal(0),
            ))
            if arm_usage and all(item["known_cost_usd"] is not None for item in arm_usage)
            else None
        )
        report["input_tokens"] = (
            sum(item["input_tokens"] for item in arm_usage)
            if arm_usage and all(item["input_tokens"] is not None for item in arm_usage)
            else None
        )
        report["output_tokens"] = (
            sum(item["output_tokens"] for item in arm_usage)
            if arm_usage and all(item["output_tokens"] is not None for item in arm_usage)
            else None
        )
        report["known_input_tokens"] = (
            sum(item["known_input_tokens"] for item in arm_usage)
            if arm_usage else 0
        )
        report["known_output_tokens"] = (
            sum(item["known_output_tokens"] for item in arm_usage)
            if arm_usage else 0
        )
        (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return int(not all(
        all(arm["checks"].values())
        for task in report["tasks"] for arm in (task[name] for name in arms)
    ))


if __name__ == "__main__":
    raise SystemExit(main())
