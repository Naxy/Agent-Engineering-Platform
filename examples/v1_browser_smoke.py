"""Run a real Chromium journey across Agent, MCP, Memory, Knowledge, Workflow, and Runs UI."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import Page, sync_playwright

from agent_engineering.agent_console import AgentConsole, ConsoleServer
from agent_engineering.coding_console import CodingConsoleConfig, CodingTaskConsole
from agent_engineering.console_backup import (
    backup_agent_console_data,
    restore_agent_console_backup,
)
from agent_engineering.models import Message, ToolCall
from agent_engineering.token_usage import TokenUsage


class BrowserSmokeProvider:
    """Deterministic provider that exercises the host-bound tools through the real UI."""

    def complete(self, messages, tools=()) -> Message:
        tool_names = {
            item["function"]["name"] for item in tools
            if item.get("type") == "function" and isinstance(item.get("function"), dict)
        }
        tool_results = [item.content for item in messages if item.role == "tool"]
        if tool_results:
            prompt_context = next(
                (item.content or "" for item in reversed(messages) if item.role == "user"),
                "",
            )
            content = "Browser smoke verified tool result: " + tool_results[-1]
            if "Required handoff:" in prompt_context:
                content = (
                    "Malformed handoff" if "Exercise malformed handoff" in prompt_context
                    else json.dumps({
                        "summary": content + " Context: " + prompt_context,
                        "evidence": tool_results[-1],
                        **({"risks": "No additional evidence supplied."}
                           if "risks" in prompt_context else {}),
                        **((
                            {"verdict": "needs_rework",
                             "conflicts": "Inventory and policy evidence disagree."}
                            if "Exercise conflicting engineering evidence" in prompt_context
                            else {"verdict": "ready", "conflicts": "none"}
                        ) if "Reviewer verdict must" in prompt_context else {}),
                    })
                )
            else:
                content += " Context: " + prompt_context
            return Message(
                role="assistant", content=content,
                usage=TokenUsage(input_tokens=12, output_tokens=8),
            )
        if not tools:
            prompt_context = next(
                (item.content or "" for item in reversed(messages) if item.role == "user"),
                "",
            )
            try:
                payload = json.loads(prompt_context)
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict) and "engineering_goal_untrusted_data" in payload:
                roles = ("planner", "engineer", "reviewer")
                tasks = [
                    {
                        "id": role, "title": role.title() + " release evidence",
                        "description": "Inspect the assigned evidence for the release.",
                        "role": role, "dependencies": [roles[index-1]] if index else [],
                        "acceptance_criteria": ["Return a bounded evidence handoff."],
                    }
                    for index, role in enumerate(roles)
                ]
                return Message(
                    role="assistant", content=json.dumps({"tasks": tasks}),
                    usage=TokenUsage(input_tokens=12, output_tokens=8),
                )
            if isinstance(payload, dict) and "goal_untrusted_data" in payload:
                paths = payload["allowed_write_path_roots"]
                if "delivery note" in payload["goal_untrusted_data"].lower():
                    tasks = [{
                        "id": "add_delivery_note",
                        "title": "Add a delivery note",
                        "description": "Record the M7.4 delivery acceptance in the fixture README.",
                        "dependencies": [],
                        "acceptance_criteria": [
                            "The README records that the M7.4 delivery report was verified."
                        ],
                        "write_paths": [paths[2]],
                    }]
                else:
                    app, settings = paths[:2]
                    tasks = [{
                        "id": "update_app",
                        "title": "Update application value",
                        "description": "Set the application value to 3.",
                        "dependencies": [],
                        "acceptance_criteria": ["The application value equals 3."],
                        "write_paths": [app],
                    }, {
                        "id": "update_settings",
                        "title": "Align settings value",
                        "description": "Set the settings value to 3.",
                        "dependencies": ["update_app"],
                        "acceptance_criteria": ["The settings value equals 3."],
                        "write_paths": [settings],
                    }]
                return Message(
                    role="assistant", content=json.dumps({"tasks": tasks}),
                    usage=TokenUsage(input_tokens=12, output_tokens=8),
                )
            if isinstance(payload, dict) and "task_untrusted_data" in payload:
                path = payload["approved_paths"][0]
                if "delivery note" in prompt_context.lower():
                    replacement = "M7.4 delivery report verified.\n"
                else:
                    replacement = (
                        "value = 3\n" if "Structured failure evidence" in prompt_context
                        else "value = 2\n"
                    )
                return Message(
                    role="assistant",
                    content=json.dumps({"patches": [{
                        "path": path, "replacement_content": replacement,
                    }]}),
                    usage=TokenUsage(input_tokens=12, output_tokens=8),
                )
        if "mcp_inventory" in tool_names:
            return Message(
                role="assistant",
                tool_calls=(ToolCall(
                    "browser-mcp-" + uuid4().hex,
                    "mcp_inventory",
                    {"sku": "SKU-42"},
                ),),
                usage=TokenUsage(input_tokens=12, output_tokens=8),
            )
        if "knowledge_search" in tool_names:
            return Message(
                role="assistant",
                tool_calls=(ToolCall(
                    "browser-knowledge-" + uuid4().hex,
                    "knowledge_search",
                    {"query": "release policy"},
                ),),
                usage=TokenUsage(input_tokens=12, output_tokens=8),
            )
        if "memory_search" in tool_names:
            return Message(
                role="assistant",
                tool_calls=(ToolCall(
                    "browser-memory-" + uuid4().hex,
                    "memory_search",
                    {"query": "release memory marker"},
                ),),
                usage=TokenUsage(input_tokens=12, output_tokens=8),
            )
        prompt = next(
            (item.content or "" for item in reversed(messages) if item.role == "user"), "",
        )
        return Message(
            role="assistant", content="Browser smoke completed: " + prompt,
            usage=TokenUsage(input_tokens=12, output_tokens=8),
        )


def _write_mcp_server(output: Path) -> tuple[Path, Path, Path]:
    server = output / "mcp_server.py"
    marker = output / "mcp_calls.txt"
    config = output / "mcp.json"
    server.write_text(
        "\n".join([
            "from pathlib import Path",
            "from mcp.server.fastmcp import FastMCP",
            "",
            "app = FastMCP('M6-E Browser Smoke')",
            "",
            "@app.tool()",
            "def inventory(sku: str) -> dict:",
            f"    Path({str(marker)!r}).write_text(sku, encoding='utf-8')",
            "    return {'sku': sku, 'available': 7}",
            "",
            "app.run()",
            "",
        ]),
        encoding="utf-8",
    )
    config.write_text(json.dumps({
        "command": sys.executable,
        "args": [str(server)],
        "timeout": 10,
        "tools": {
            "mcp_inventory": {
                "name": "inventory",
                "description": "Look up inventory availability for a SKU.",
                "schema": {
                    "type": "object",
                    "properties": {"sku": {"type": "string", "maxLength": 24}},
                    "required": ["sku"],
                    "additionalProperties": False,
                },
            },
        },
    }), encoding="utf-8")
    return server, marker, config

def _write_budget_config(output: Path) -> Path:
    config = output / "budget.json"
    config.write_text(json.dumps({
        "version": 1,
        "model": "offline",
        "input_price_usd_per_million": "1.00",
        "output_price_usd_per_million": "2.00",
        "input_token_estimate": 100,
        "output_token_estimate": 50,
        "limits": {
            "model_requests": 100,
            "input_tokens": 100000,
            "output_tokens": 50000,
            "cost_usd": "10.00",
        },
        "concurrent_limit": 4,
    }), encoding="utf-8")
    return config


def _create_coding_repository(output: Path) -> Path:
    """Clone the actual project checkout, then add disposable tracked test fixtures."""
    source = Path(__file__).resolve().parents[1]
    source_sha = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    repository = output / "coding-repository"
    subprocess.run([
        "git", "clone", "--local", "--no-hardlinks", str(source), str(repository),
    ], check=True, capture_output=True, text=True)
    subprocess.run([
        "git", "-C", str(repository), "checkout", "-B", "m7-browser-acceptance", source_sha,
    ], check=True, capture_output=True, text=True)
    subprocess.run([
        "git", "-C", str(repository), "config", "user.name", "Browser Smoke",
    ], check=True)
    subprocess.run([
        "git", "-C", str(repository), "config", "user.email", "browser@example.invalid",
    ], check=True)
    fixture = repository / "tests" / "fixtures" / "coding-agent-browser"
    fixture.mkdir(parents=True)
    (fixture / "app.py").write_text("value = 1\n", encoding="utf-8")
    (fixture / "settings.py").write_text("value = 1\n", encoding="utf-8")
    (fixture / "README.md").write_text(
        "Coding Agent browser acceptance fixture.\n", encoding="utf-8",
    )
    subprocess.run([
        "git", "-C", str(repository), "remote", "set-url", "origin",
        "https://github.com/Naxy/Agent-Engineering-Platform.git",
    ], check=True)
    subprocess.run([
        "git", "-C", str(repository), "add", "tests/fixtures/coding-agent-browser",
    ], check=True)
    subprocess.run([
        "git", "-C", str(repository), "commit", "-qm", "test: add isolated Coding Agent fixtures",
    ], check=True)
    return repository


def _create_agent(page: Page, base_url: str, name: str, instructions: str, tool: str) -> str:
    page.goto(base_url + "/")
    page.get_by_label("Agent name").fill(name)
    page.get_by_label("Instructions").fill(instructions)
    page.locator(f'input[name="tools"][value="{tool}"]').check()
    page.get_by_role("button", name="Register agent").click()
    page.locator("#agents option").filter(has_text=name).wait_for(state="attached", timeout=10_000)
    agent_id = page.locator("#agents").input_value()
    if len(agent_id) != 32:
        raise RuntimeError(f"Agent Console did not select the newly created Agent: {name}")
    return agent_id


def _create_agent_version(page: Page, base_url: str, agent_id: str) -> None:
    page.goto(base_url + "/")
    page.locator("#agents").select_option(agent_id)
    page.get_by_role("button", name="Edit current version").click()
    page.get_by_label("Instructions").fill(
        "Use the registered MCP inventory tool and include the requested SKU in the answer."
    )
    page.get_by_role("button", name="Save new version").click()
    page.locator('#version option[value="2"]').wait_for(state="attached", timeout=10_000)
    page.locator("#version").select_option("2")
    if page.locator("#version").input_value() != "2":
        raise RuntimeError("Agent version 2 was not selected after creation")

def _run_agent(
    page: Page, base_url: str, agent_id: str, prompt: str, marker: str, *, version: str = "1",
) -> str:
    page.goto(base_url + "/")
    page.locator("#agents").select_option(agent_id)
    page.locator(f'#version option[value="{version}"]').wait_for(
        state="attached", timeout=10_000,
    )
    page.locator("#version").select_option(version)
    page.locator("#prompt").fill(prompt)
    page.locator("#run-button").click()
    page.wait_for_function(
        "() => document.querySelector('#progress').textContent.includes('completed')",
        timeout=30_000,
    )
    result = page.locator("#result").inner_text()
    if marker not in result:
        raise RuntimeError(f"Agent UI result did not contain expected evidence: {marker}")
    return result


def _knowledge_journey(page: Page, base_url: str) -> None:
    page.goto(base_url + "/knowledge")
    page.locator("#title").fill("M6-E Release Policy")
    page.locator("#content").fill(
        "The M6-E release policy requires a verified inventory record and an auditable approval."
    )
    page.get_by_role("button", name="Save document").click()
    page.locator("#count").filter(has_text="1 / 200 documents").wait_for(timeout=10_000)
    page.locator("#query").fill("release policy")
    page.locator("#search").click()
    page.locator("#results").get_by_text("M6-E Release Policy").wait_for(timeout=10_000)


def _memory_journey(page: Page, base_url: str, agent_id: str) -> None:
    page.goto(base_url + "/")
    page.locator("#agents").select_option(agent_id)
    page.locator("#memory-content").fill(
        "M6-E release memory marker: the browser journey is using the candidate Agent."
    )
    page.locator("#memory-source").fill("M6-E browser smoke")
    page.locator("#memory-save").click()
    page.get_by_text("Memory saved.").wait_for(timeout=10_000)
    page.locator("#memory-query").fill("release memory marker")
    page.locator("#memory-search-form button").click()
    page.locator("#memory-list").get_by_text("M6-E release memory marker").wait_for(
        timeout=10_000,
    )


def _workflow_journey(
    page: Page, base_url: str, inventory_agent: str, knowledge_agent: str,
) -> str:
    page.goto(base_url + "/workflows")
    page.locator(f'.agent option[value="{inventory_agent}:2"]').wait_for(
        state="attached", timeout=10_000,
    )
    page.locator("#name").fill("M6-E Cross-Agent Release Workflow")
    page.locator(".agent").nth(0).select_option(f"{inventory_agent}:2")
    page.locator(".title").nth(0).fill("Inspect inventory")
    page.locator(".dependencies").nth(0).fill("")
    page.locator(".result-fields").nth(0).fill("summary, evidence")
    page.locator(".engineering-role").nth(0).select_option("engineer")
    page.locator(".instructions").nth(0).fill("Check inventory for the release evidence.")
    page.locator(".criteria").nth(0).fill("Record SKU availability.")
    page.locator("#add-step").click()
    page.locator(".agent").nth(1).select_option(f"{knowledge_agent}:1")
    page.locator(".title").nth(1).fill("Verify release policy")
    page.locator(".dependencies").nth(1).fill("step1")
    page.locator(".engineering-role").nth(1).select_option("reviewer")
    page.locator(".instructions").nth(1).fill("Review inventory and release policy evidence.")
    page.locator(".criteria").nth(1).fill("Include the release policy and upstream availability.")
    page.locator(".result-fields").nth(1).fill("summary, evidence, verdict, conflicts")
    page.locator("#save").click()
    page.locator("#saved option").filter(
        has_text="M6-E Cross-Agent Release Workflow",
    ).wait_for(state="attached", timeout=10_000)
    page.locator("#goal").fill("Verify the release candidate using the two specialist Agents.")
    page.locator("#start").click()
    page.wait_for_function(
        "() => document.querySelector('#run-status').textContent.includes('succeeded')",
        timeout=45_000,
    )
    final = page.locator("#final-result").inner_text()
    if "available" not in final.lower() or "release" not in final.lower():
        raise RuntimeError("Cross-Agent Workflow did not combine inventory and policy results")
    page.locator("#trace-spans section").first.wait_for(timeout=10_000)
    trace = page.locator("#trace-spans").inner_text()
    if not trace.strip() or "No trace spans" in trace:
        raise RuntimeError("Workflow trace was not rendered in the browser")
    page.locator("#outcomes").get_by_text("Required handoff: summary, evidence").first.wait_for()
    success_history = page.locator("#history button").filter(has_text="succeeded")
    success_history.wait_for()
    success_label = success_history.inner_text()
    page.locator("#outcomes").get_by_text("Engineering review: ready").wait_for()

    page.locator("#goal").fill("Exercise malformed handoff")
    page.locator("#start").click()
    page.wait_for_function(
        "() => document.querySelector('#run-status').textContent.includes('failed')",
        timeout=45_000,
    )
    page.locator("#outcomes").get_by_text("role result must be valid JSON").wait_for()
    page.locator("#outcomes").get_by_text("Verify release policy").filter(
        has_text="blocked",
    ).wait_for()
    page.locator("#history button").filter(has_text="failed").wait_for()
    page.locator("#goal").fill("Exercise conflicting engineering evidence")
    page.locator("#start").click()
    page.locator("#outcomes").get_by_text("Engineering review: needs_rework").wait_for(
        timeout=45_000,
    )
    if page.get_by_role("button", name="Create Coding Agent plan from review").count():
        raise RuntimeError("Unresolved reviewer conflicts exposed a Coding Agent intake button")
    page.get_by_role("button", name=success_label, exact=True).click()
    page.locator("#run-status").filter(has_text="succeeded").wait_for()
    page.locator("#outcomes").get_by_text("Required handoff: summary, evidence").first.wait_for()
    page.get_by_label("Coding Agent goal").fill(
        "Update the application and settings based on the reviewed engineering evidence."
    )
    page.get_by_role("button", name="Create Coding Agent plan from review").click()
    page.get_by_text("Plan created:").wait_for(timeout=15_000)
    page.get_by_role("link", name="Open Runs").click()
    page.locator("#runs tr[data-run]").filter(has_text="awaiting_approval").first.wait_for()
    page.locator("#runs tr[data-run]").filter(has_text="awaiting_approval").first.click()
    page.locator("#coding-approval").get_by_text("Engineering handoff:").wait_for()
    handoff_detail = json.loads(page.locator("#detail").inner_text())
    source = handoff_detail.get("engineering_handoff", {})
    if (
        handoff_detail["status"] != "awaiting_approval"
        or source.get("step_id") != "step2"
        or source.get("workflow_version") != 1
        or not source.get("output_sha256")
    ):
        raise RuntimeError("Coding plan did not retain the explicit Reviewer handoff")
    page.get_by_role("button", name="Reject plan").click()
    page.locator("#detail-status").filter(has_text="rejected").wait_for()
    return final


def _engineering_plan_journey(
    page: Page, base_url: str, planner: str, engineer: str, reviewer: str,
) -> None:
    page.goto(base_url + "/workflows")
    page.get_by_text("Generate engineering plan", exact=True).click()
    page.locator(f'#plan-planner option[value="{planner}:1"]').wait_for(state="attached")
    page.locator("#engineering-goal").fill("Decompose a release evidence inspection.")
    page.locator("#plan-planner").select_option(f"{planner}:1")
    page.locator("#plan-engineer").select_option(f"{engineer}:2")
    page.locator("#plan-reviewer").select_option(f"{reviewer}:1")
    page.get_by_role("button", name="Generate editable plan").click()
    page.get_by_text("Review the generated steps, then save the workflow.").wait_for()
    roles = [page.locator(".engineering-role").nth(index).input_value() for index in range(3)]
    if roles != ["planner", "engineer", "reviewer"] or page.locator("#start").is_enabled():
        raise RuntimeError("Engineering planner did not return an unexecuted role-bound draft")
    if page.locator("#saved option").filter(has_text="Engineering collaboration").count():
        raise RuntimeError("Engineering draft was persisted before user review")
    page.locator("#save").click()
    page.locator("#saved option").filter(has_text="Engineering collaboration").wait_for(
        state="attached",
    )
    page.locator("#goal").fill("Decompose a release evidence inspection.")
    page.locator("#start").click()
    page.locator("#run-status").filter(has_text="succeeded").wait_for(timeout=45_000)
    page.locator("#outcomes").get_by_text(
        "Required handoff: summary, evidence, risks",
    ).first.wait_for()
    page.locator("#outcomes").get_by_text("Reviewer release evidence").filter(
        has_text="completed",
    ).wait_for()
    page.locator("#outcomes").get_by_text("Engineering review: ready").wait_for()


def _coding_cancellation_journey(page: Page, base_url: str) -> None:
    page.goto(base_url + "/runs")
    page.locator("#coding-form").wait_for(state="visible", timeout=10_000)
    page.locator("#coding-goal").fill("Queue an application update for cancellation.")
    page.get_by_role("button", name="Create task and generate plan").click()
    page.get_by_role("button", name="Approve scope and start execution").click()
    page.get_by_role("button", name="Cancel Coding Agent run").click()
    page.locator("#coding-approval").get_by_text("Task state: cancelled · cancelled").wait_for()
    cancelled = json.loads(page.locator("#detail").inner_text())
    if cancelled["status"] != "cancelled" or cancelled["can_cancel"]:
        raise RuntimeError("Coding Agent did not persist the cancellation")
    page.locator("#trace").get_by_text("coding_agent.run").wait_for()


def _coding_journey(page: Page, base_url: str, repository: Path) -> dict:
    page.goto(base_url + "/runs")
    page.locator("#coding-form").wait_for(state="visible", timeout=10_000)
    page.locator("#coding-goal").fill(
        "Update src/app.py and src/settings.py so both values are 3."
    )
    page.get_by_role("button", name="Create task and generate plan").click()
    page.get_by_role("button", name="Approve scope and start execution").wait_for(
        state="visible", timeout=15_000,
    )
    proposal = json.loads(page.locator("#detail").inner_text())
    if proposal["status"] != "awaiting_approval" or not proposal["base_sha"]:
        raise RuntimeError("Coding Agent task did not persist its immutable proposal")
    scopes = {item["task_id"]: item["paths"] for item in proposal["proposal"]["write_scopes"]}
    expected_scopes = {
        "update_app": ["tests/fixtures/coding-agent-browser/app.py"],
        "update_settings": ["tests/fixtures/coding-agent-browser/settings.py"],
    }
    if scopes != expected_scopes:
        raise RuntimeError("Coding Agent proposal did not retain the host write allowlist")
    page.locator("#coding-approval").get_by_text("Depends on update_app").wait_for()
    run_id = proposal["id"]
    page.get_by_role("button", name="Approve scope and start execution").click()
    deadline = time.monotonic() + 45
    run_detail = None
    while time.monotonic() < deadline:
        run_detail = page.evaluate(
            """async (runId) => {
                const response = await fetch('/api/coding-runs/' + runId);
                return await response.json();
            }""",
            run_id,
        )
        if run_detail.get("status") in {"succeeded", "failed", "rejected", "interrupted"}:
            break
        page.wait_for_timeout(250)
    if run_detail is None or run_detail.get("status") != "succeeded":
        raise RuntimeError(
            f"Coding Agent did not complete successfully: "
            f"status={(run_detail or {}).get('status')!r}; "
            f"phase={(run_detail or {}).get('phase')!r}; "
            f"report={(run_detail or {}).get('report')!r}"
        )
    fixture = repository / "tests" / "fixtures" / "coding-agent-browser"
    changed = (fixture / "app.py").read_text(encoding="utf-8")
    settings = (fixture / "settings.py").read_text(encoding="utf-8")
    if changed.strip() != "value = 3" or settings.strip() != "value = 3":
        raise RuntimeError(
            f"Coding Agent patch mismatch: status={run_detail.get('status')!r}; "
            f"phase={run_detail.get('phase')!r}; file={changed!r}; "
            f"tasks={(run_detail.get('proposal') or {}).get('plan', {}).get('tasks')!r}; "
            f"scopes={(run_detail.get('proposal') or {}).get('write_scopes')!r}; "
            f"report={run_detail.get('report')!r}"
        )
    page.get_by_role("button", name="Refresh history").click()
    row = page.locator("#runs tr[data-run]").filter(has_text="Coding Agent").first
    row.wait_for(timeout=10_000)
    row.click()
    page.locator("#detail-status").filter(has_text="Coding Agent").wait_for(timeout=10_000)
    detail = json.loads(page.locator("#detail").inner_text())
    if detail["status"] != "succeeded" or not detail.get("report"):
        raise RuntimeError("Coding Agent terminal report was not available in Unified Runs")
    page.locator("#trace").get_by_text("coding_agent.run").wait_for(timeout=10_000)
    expected_paths = [
        "tests/fixtures/coding-agent-browser/app.py",
        "tests/fixtures/coding-agent-browser/settings.py",
    ]
    if detail["report"]["changed_paths"] != expected_paths:
        raise RuntimeError(
            "Coding Agent did not record both real-repository fixture edits in dependency order"
        )
    repairs = detail["report"].get("repair_attempts", [])
    if len(repairs) != 1 or repairs[0].get("status") != "passed":
        raise RuntimeError(f"Coding Agent bounded repair was not evidenced: {repairs!r}")
    if detail["report"].get("review", {}).get("verdict") != "ready_for_human_acceptance":
        raise RuntimeError("Coding Agent evidence review did not authorize human review")
    budget = detail.get("budget")
    if not budget or "committed" not in budget or "reserved" not in budget:
        raise RuntimeError("Coding Agent run budget usage was not included in delivery detail")
    page.get_by_role("button", name="Accept delivery").click()
    page.locator("#detail-status").filter(has_text="accepted").wait_for(timeout=10_000)
    accepted = json.loads(page.locator("#detail").inner_text())
    if accepted["status"] != "accepted" or (
        accepted.get("report") or {}
    ).get("human_review", {}).get("decision") != "accepted":
        raise RuntimeError("Coding Agent human acceptance was not persisted")
    for label in (
        "Delivery report", "Changed files", "Validation evidence", "Bounded repair",
        "Reviewed patch evidence", "Run budget usage",
    ):
        page.locator("#coding-approval").get_by_text(label, exact=True).wait_for(timeout=10_000)
    page.locator("#coding-approval").get_by_text("Decision: accepted").wait_for(timeout=10_000)

    page.locator("#coding-approval").get_by_text(
        "Tasks: 2 · Changed files: 2",
    ).wait_for(timeout=10_000)

    # Checkpoint the accepted first delivery inside the disposable clone so the
    # second task starts from a new clean base revision, as a real user would.
    subprocess.run([
        "git", "-C", str(repository), "add", *expected_paths,
    ], check=True)
    subprocess.run([
        "git", "-C", str(repository), "commit", "-qm",
        "test: checkpoint accepted multi-file delivery",
    ], check=True)

    page.goto(base_url + "/runs")
    page.locator("#coding-form").wait_for(state="visible", timeout=10_000)
    page.locator("#coding-goal").fill(
        "Add a delivery note documenting that the M7.4 delivery report was verified."
    )
    page.get_by_role("button", name="Create task and generate plan").click()
    page.get_by_role("button", name="Approve scope and start execution").wait_for(
        state="visible", timeout=15_000,
    )
    second_proposal = json.loads(page.locator("#detail").inner_text())
    second_id = second_proposal["id"]
    second_path = "tests/fixtures/coding-agent-browser/README.md"
    second_scopes = second_proposal["proposal"]["write_scopes"]
    if (
        second_proposal["status"] != "awaiting_approval"
        or second_proposal["base_sha"] == proposal["base_sha"]
        or second_scopes != [{"task_id": "add_delivery_note", "paths": [second_path]}]
    ):
        raise RuntimeError(
            "Second real-repository task did not capture a new clean base and narrow scope"
        )
    page.get_by_role("button", name="Approve scope and start execution").click()
    deadline = time.monotonic() + 45
    second_detail = None
    while time.monotonic() < deadline:
        second_detail = page.evaluate(
            """async (runId) => {
                const response = await fetch('/api/coding-runs/' + runId);
                return await response.json();
            }""",
            second_id,
        )
        if second_detail.get("status") in {"succeeded", "failed", "rejected", "interrupted"}:
            break
        page.wait_for_timeout(250)
    if second_detail is None or second_detail.get("status") != "succeeded":
        raise RuntimeError(f"Second Coding Agent task failed: {second_detail!r}")
    note = (repository / second_path).read_text(encoding="utf-8")
    if note.strip() != "M7.4 delivery report verified.":
        raise RuntimeError(f"Second Coding Agent task did not create the delivery note: {note!r}")
    if second_detail["report"]["changed_paths"] != [second_path]:
        raise RuntimeError("Second Coding Agent task did not record its isolated file change")
    if second_detail["report"].get("repair_attempts"):
        raise RuntimeError("Second Coding Agent task unexpectedly required automatic repair")
    page.get_by_role("button", name="Refresh history").click()
    latest = page.locator("#runs tr[data-run]").filter(has_text="Coding Agent").first
    latest.wait_for(timeout=10_000)
    latest.click()
    page.locator("#detail-status").filter(has_text="Coding Agent").wait_for(timeout=10_000)
    second_history = json.loads(page.locator("#detail").inner_text())
    if second_history["id"] != second_id or not second_history.get("report"):
        raise RuntimeError("Second Coding Agent task was not reopenable from Unified Runs history")
    page.get_by_role("button", name="Accept delivery").click()
    page.locator("#detail-status").filter(has_text="accepted").wait_for(timeout=10_000)
    second_accepted = json.loads(page.locator("#detail").inner_text())
    if (second_accepted.get("report") or {}).get("human_review", {}).get("decision") != "accepted":
        raise RuntimeError("Second Coding Agent delivery was not accepted")
    page.locator("#coding-approval").get_by_text("Decision: accepted").wait_for(timeout=10_000)
    page.locator("#coding-approval").get_by_text(
        "Tasks: 1 · Changed files: 1",
    ).wait_for(timeout=10_000)
    return {
        "runs": [
            {"run_id": run_id, "base_sha": proposal["base_sha"], "report": accepted["report"],
             "budget": accepted["budget"]},
            {"run_id": second_id, "base_sha": second_proposal["base_sha"],
             "report": second_accepted["report"], "budget": second_accepted["budget"]},
        ],
    }


def _runs_journey(page: Page, base_url: str) -> str:
    page.goto(base_url + "/runs")
    page.locator("#runs tr[data-run]").first.wait_for(timeout=15_000)
    table = page.locator("#runs").inner_text()
    if any(name not in table for name in ("Agent", "Workflow", "Coding Agent")):
        raise RuntimeError("Unified Runs page did not show Agent, Workflow and Coding Agent runs")
    page.locator("#runs tr[data-run]").filter(has_text="Coding Agent").first.click()
    page.locator("#detail-status").filter(has_text="Coding Agent").wait_for(timeout=10_000)
    return table


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--browser-channel", choices=("chrome", "msedge"))
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    output = args.output.resolve()
    if output.is_relative_to(repo) or output.exists():
        parser.error("output must be a new directory outside the checkout")
    if Path(sys.prefix).resolve() == Path(sys.base_prefix).resolve():
        parser.error("run from an isolated virtual environment with Playwright and MCP installed")
    output.mkdir(parents=True, exist_ok=False)
    data = output / "agent-data"
    _, marker, mcp_config = _write_mcp_server(output)
    budget_config = _write_budget_config(output)
    coding_repository = _create_coding_repository(output)
    console = AgentConsole(
        data, BrowserSmokeProvider, profile="m7-coding-browser-smoke", model="offline",
        mcp_config=mcp_config, budget_config=budget_config,
        tenant_id="m6-e-browser-smoke-tenant",
    )
    coding_config = CodingConsoleConfig(
        repository=coding_repository,
        repository_id="browser-smoke/coding-repository",
        database=data / "coding-runs.sqlite",
        write_paths=(
            "tests/fixtures/coding-agent-browser/app.py",
            "tests/fixtures/coding-agent-browser/settings.py",
            "tests/fixtures/coding-agent-browser/README.md",
        ),
        validation_executable=sys.executable,
        validation_args=(
            "-c",
            (
                "from pathlib import Path; "
                "assert all(Path(path).read_text().strip() == 'value = 3' "
                "for path in ('tests/fixtures/coding-agent-browser/app.py', "
                "'tests/fixtures/coding-agent-browser/settings.py'))"
            ),
        ),
        validation_retry_safe=True,
        trusted_local=True,
    )
    console.coding_tasks = CodingTaskConsole(
        coding_config, BrowserSmokeProvider(), budget_runtime=console.persistent_budget,
        budget_bindings=console.budget_bindings, trace_store=console.workflows.trace_store,
    )
    stop = threading.Event()
    report: dict = {
        "checks": {},
        "environment": {"os": platform.platform(), "python": platform.python_version()},
    }
    with ConsoleServer(0, console) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        agent_worker = threading.Thread(target=console.run_worker, args=(stop,), daemon=True)
        workflow_worker = threading.Thread(
            target=console.run_workflows, args=(stop,), daemon=True,
        )
        coding_worker = threading.Thread(
            target=console.run_coding, args=(stop,), daemon=True,
        )
        server_thread.start()
        agent_worker.start()
        workflow_worker.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, channel=args.browser_channel)
                report["environment"]["browser_version"] = browser.version
                report["environment"]["browser_channel"] = args.browser_channel or "chromium"
                page = browser.new_page()
                page.set_default_timeout(10_000)
                page.goto(base_url + "/")
                page.get_by_role("heading", name="Agent Console").wait_for()
                report["checks"]["agent_console_loaded"] = True

                inventory_agent = _create_agent(
                    page, base_url, "Inventory Agent",
                    "Use the registered MCP inventory tool for stock questions.",
                    "mcp_inventory",
                )
                knowledge_agent = _create_agent(
                    page, base_url, "Policy Agent",
                    "Use the shared Knowledge Base to answer policy questions.",
                    "knowledge_search",
                )
                memory_agent = _create_agent(
                    page, base_url, "Memory Agent",
                    "Use private Agent memory when asked about saved project facts.",
                    "memory_search",
                )
                report["checks"]["three_agents_registered"] = True
                _create_agent_version(page, base_url, inventory_agent)
                report["checks"]["agent_version_created"] = True

                _knowledge_journey(page, base_url)
                report["checks"]["knowledge_document_saved_and_searchable"] = True
                _memory_journey(page, base_url, memory_agent)
                report["checks"]["agent_memory_saved_and_searchable"] = True

                mcp_result = _run_agent(
                    page, base_url, inventory_agent, "MCP: inspect SKU-42", "SKU-42",
                    version="2",
                )
                if not marker.exists() or marker.read_text("utf-8") != "SKU-42":
                    raise RuntimeError(
                        "MCP stdio server did not receive the browser-triggered call"
                    )
                report["checks"]["mcp_stdio_tool_executed"] = True
                report["mcp_agent_result"] = mcp_result

                knowledge_result = _run_agent(
                    page, base_url, knowledge_agent,
                    "Knowledge: verify the release policy", "M6-E Release Policy",
                )
                report["checks"]["knowledge_bound_agent_retrieved_source"] = True
                report["knowledge_agent_result"] = knowledge_result

                memory_result = _run_agent(
                    page, base_url, memory_agent,
                    "Memory: retrieve the saved release marker", "M6-E release memory marker",
                )
                report["checks"]["memory_bound_agent_retrieved_private_memory"] = True
                report["memory_agent_result"] = memory_result

                workflow_result = _workflow_journey(
                    page, base_url, inventory_agent, knowledge_agent,
                )
                report["checks"]["multi_agent_workflow_and_trace"] = True
                report["checks"]["structured_handoff_and_dependency_blocking"] = True
                report["checks"]["reviewer_to_coding_approval"] = True
                report["checks"]["reviewer_conflicts_block_coding"] = True
                report["workflow_result"] = workflow_result
                _engineering_plan_journey(
                    page, base_url, memory_agent, inventory_agent, knowledge_agent,
                )
                report["checks"]["engineering_plan_role_bindings_and_approval"] = True

                _coding_cancellation_journey(page, base_url)
                report["checks"]["coding_agent_queued_cancellation"] = True
                coding_worker.start()
                coding_result = _coding_journey(page, base_url, coding_repository)
                report["checks"]["coding_agent_plan_approval_patch_validation"] = True
                report["coding_agent_result"] = coding_result

                runs_table = _runs_journey(page, base_url)
                report["checks"]["unified_runs_shows_agent_workflow_and_coding_agent"] = True
                report["runs_table"] = runs_table
                page.goto(base_url + "/")
                page.locator("#budget-status").filter(
                    has_text="Persistent tenant budget enabled",
                ).wait_for(timeout=10_000)
                budget = page.evaluate(
                    "async () => await (await fetch('/api/budget')).json()"
                )
                if budget["usage"]["committed"]["model_requests"] < 7:
                    raise RuntimeError(
                        "Agent, Workflow and Coding Agent provider calls were not budgeted"
                    )
                if budget["usage"]["reserved"]["model_requests"] != 0:
                    raise RuntimeError("budget reservations remain unresolved after the journey")
                if not budget["events"]:
                    raise RuntimeError("Budget audit events were not exposed")
                report["checks"]["shared_tenant_budget_and_audit"] = True
                report["budget"] = budget
                report["chromium_version"] = browser.version
                browser.close()
            report["status"] = "passed"
        except Exception as exc:
            report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            stop.set()
            server.shutdown()
            server_thread.join(timeout=5)
            agent_worker.join(timeout=10)
            workflow_worker.join(timeout=10)
            if coding_worker.ident is not None:
                coding_worker.join(timeout=10)
    if report.get("status") == "passed":
        try:
            backup = output / "agent-console-backup"
            restored_data = output / "agent-console-restored"
            backup_result = backup_agent_console_data(data, backup)
            restore_result = restore_agent_console_backup(backup, restored_data)
            restored_console = AgentConsole(
                restored_data, BrowserSmokeProvider, profile="m7-coding-browser-smoke",
                model="offline", mcp_config=mcp_config, budget_config=budget_config,
                tenant_id="m6-e-browser-smoke-tenant",
            )
            restored_budget = restored_console.budget_bindings.summary()
            expected_requests = report["budget"]["usage"]["committed"]["model_requests"]
            actual_requests = restored_budget["usage"]["committed"]["model_requests"]
            if actual_requests != expected_requests:
                raise RuntimeError("restored tenant budget usage differs from the backup")
            if len(restored_budget["events"]) != len(report["budget"]["events"]):
                raise RuntimeError("restored budget audit event count differs from the backup")
            report["checks"]["shared_budget_backup_restore"] = True
            report["backup_recovery"] = {
                "backup": backup_result,
                "restore": restore_result,
                "committed_model_requests": actual_requests,
                "audit_events": len(restored_budget["events"]),
            }
        except Exception as exc:
            report.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    payload = json.dumps(report, indent=2, ensure_ascii=True)
    (output / "report.json").write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
