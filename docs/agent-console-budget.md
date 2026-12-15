# Agent Console shared tenant budget (V1.0)

## Scope

The standalone Agent Console uses one host-owned tenant budget shared by every Agent definition version. The same tenant root is used by direct Agent runs and Multi-Agent Workflow steps. Agent versions of the same immutable Agent ID share one Agent account; different Agents have separate child accounts beneath the shared tenant.

Demo mode remains explicitly unmetered. Real-provider mode must be started with a host-owned budget configuration and tenant ID; it fails closed if either is missing or invalid.

## Configure and start

1. Copy `examples/durable-worker-budget.example.json` to a private local file such as `budget.json`.
2. Set `model` to the exact provider model name configured in the environment file.
3. Set input/output prices to the provider's current published prices, and choose token estimates, request/token/cost limits, and the concurrent request limit. Do not use placeholder pricing in a real deployment.
4. Keep the budget file outside source control and restrict it to the local operator. The file contains policy, not API credentials.
5. Start the Console with an explicit tenant identity:

```bash
python -m agent_engineering.agent_console \
  --data ./agent-data \
  --env-file ./.env \
  --budget-config ./budget.json \
  --tenant-id your-tenant-id \
  --actor-id local-operator
```

The tenant and actor are host arguments. They are never accepted from Agent prompts, model output, or the run submission payload. The Console is a single-operator local host; do not expose its loopback HTTP server as a multi-user tenant API.

## Shared durable database

`agent-runtime.sqlite` is the common durability boundary for:

- Agent checkpoints, Worker leases, and tool execution ledger;
- Workflow task plans, task leases, and fencing counters;
- Persistent budget accounts, reservations, settlements, and append-only budget events;
- Host-owned run-to-Agent identity bindings.

Per-Agent-version run queues remain in their existing version-specific SQLite files. Workflow definitions, workflow run metadata, and workflow traces remain in `workflows.sqlite`. A host-owned run-owner registry enforces globally unique run IDs before they enter the shared checkpoint/lease namespace.

On startup, the Console performs a non-destructive, idempotent migration of known checkpoint, lease, tool-ledger, and Workflow task tables from legacy per-version databases and `workflows.sqlite` into `agent-runtime.sqlite`. Source files are retained. The migration validates table layouts, copies rows transactionally, supports composite primary keys, and aborts on incompatible schemas or conflicting rows. Back up the complete data directory before upgrading. Do not manually delete legacy files after migration until the backup and recovery procedure has been verified.

## Fencing and recovery

- Direct Agent provider calls reserve and settle against the same SQLite database that contains the active Worker lease. The budget store verifies the current lease in its write transaction.
- Workflow provider calls execute under the Multi-Agent task lease. The task lease guard and budget ledger share the same SQLite database; reservation and settlement re-check that guard.
- Provider attempt IDs are deterministic for a run/route/turn. If a provider call may have been dispatched but usage evidence is missing, the reservation remains outcome-unknown and automatic duplicate dispatch is refused. Reconciliation is required; the Console does not silently release or charge an invented amount.
- The configured estimates are admission holds. Actual provider usage is committed when valid usage metadata is returned. Unknown usage remains visible as an unresolved reservation.

## Console visibility and policy changes

The Agent Console's **Tenant budget** section and `GET /api/budget` endpoint show the configured model, policy limits, committed/reserved/remaining usage, and recent immutable budget events. The endpoint is read-only.

Policy is deliberately not editable through the browser. Change the host-owned budget policy through the existing authorized budget administration workflow with an expected account version; changing the JSON file alone after initialization causes a policy-fingerprint mismatch and dispatch fails closed. Keep the model and pricing aligned with the actual provider configuration.

## Full data backup and restore

The shared budget ledger lives in `agent-runtime.sqlite` alongside checkpoints, Worker leases, tool execution records, and Workflow task leases. Back up the complete Console data directory, not only a per-Agent queue database. Stop the Console first so the set of SQLite snapshots represents one application state. The helper uses SQLite's online backup API, runs `PRAGMA integrity_check` on each database, and writes a SHA-256 manifest:

```python
from agent_engineering.console_backup import (
    backup_agent_console_data,
    restore_agent_console_backup,
)

backup_agent_console_data("./agent-data", "./agent-data-backup")
restore_agent_console_backup("./agent-data-backup", "./agent-data-restored")
```

Restore only into a new, empty data directory. The manifest verifies each database before restore. The backup includes all `*.sqlite` files (Agent queues, registry, shared runtime/budget, Workflow metadata/traces, Memory, and Knowledge); it deliberately excludes `.env`, the host budget policy JSON, MCP credentials/configuration, and other non-SQLite secrets. Back those up separately under the host's secret-management policy. After restore, start the Console with the same tenant, actor, model, and policy, then verify the Tenant budget summary and audit events before resuming provider execution.

## Rollback to a pre-budget wheel

A pre-shared-runtime wheel cannot enforce this tenant budget. Before downgrading, stop the candidate Console and run the exporter from the candidate package:

```bash
python -c 'import json; from pathlib import Path; from agent_engineering.agent_console import export_legacy_runtime_state; print(json.dumps(export_legacy_runtime_state(Path("./agent-data")), indent=2))'
```

This copies Agent checkpoints, Worker leases, tool execution records, and Workflow task/lease state back into the legacy per-version and `workflows.sqlite` locations, validates conflicts, and writes `.agent-console-rollback-export.json`. The shared runtime database and its budget ledger are retained.

The old wheel can then be used to inspect the restored definitions and completed run results. **Do not dispatch real-provider runs while running a wheel that predates the shared-budget implementation.** Its code cannot enforce or report the V1.0 tenant budget. Treat this downgrade window as offline/read-only; resume real-provider execution only after returning to a budget-aware release. The automated rollback smoke follows this exact sequence and performs reads only after downgrade.

## V1.0 acceptance evidence

The Spring Host Quality Chromium journey runs a deterministic local provider with valid usage metadata and a local MCP stdio server. It verifies that Agent and Workflow provider calls are charged to one tenant root and that the browser can read the resulting budget summary and audit events. Separate tests cover cross-version shared limits, host-owned run identity, task-lease fencing, policy identity, restart persistence, and non-destructive migration of Agent and Workflow state.


## Budget-aware release-to-release rollback

The V1.0 rollback gate distinguishes two cases:

1. **Pre-budget downgrade** (baseline PR #172, `dbf7c05`): the old wheel cannot enforce the shared tenant budget. The exporter restores legacy Agent/Workflow state for offline, read-only inspection only. Do not dispatch real-provider work on this wheel.
2. **Budget-aware release rollback** (baseline PR #174, `7d2a548`): the previous release understands the shared tenant ledger. It must reopen the candidate's Agent versions, runs, budget account and audit events, and continue enforcing the same tenant root after rollback.

PR #176 adds a deterministic installed-wheel smoke for both paths. On main candidate `28e15596498b1abe62a4f2c8a941d348aaa01aa5`, the budget-aware path committed one request on the baseline, a second request after candidate upgrade/Agent v2 creation, and a third request after rollback to the previous budget-aware wheel. The same tenant account ID remained in use, both earlier runs and Agent v2 remained readable, all three settlement checks passed, 20 audit events were visible, and outstanding reserved model requests were zero. The provider is local/offline with explicit TokenUsage; this does not call a real model API.

## Windows local acceptance (PowerShell)

Run from a clean, full-history checkout of the candidate commit. These commands create isolated data under `%TEMP%`; they do not use production data or call an external model API. Requirements: Python 3.11+, Git with full history, Java 17+, and Maven.

```powershell
$ErrorActionPreference = "Stop"
function Invoke-Checked {
    param([string]$Label, [scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

$dirty = git status --porcelain --untracked-files=no
if ($LASTEXITCODE -ne 0) { throw "git status failed" }
if ($dirty) { throw "Start from a clean tracked checkout." }
$shallow = git rev-parse --is-shallow-repository
if ($LASTEXITCODE -ne 0) { throw "git shallow-state check failed" }
if ($shallow.Trim() -eq "true") {
    Invoke-Checked "Fetch full Git history" { git fetch --unshallow }
}
$candidate = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw "git rev-parse HEAD failed" }
Write-Host "Candidate SHA: $candidate"
$work = Join-Path $env:TEMP ("aep-v1-acceptance-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path (Join-Path $work "wheels") | Out-Null

Invoke-Checked "Python version" { python --version }
Invoke-Checked "Java version" { java -version }
Invoke-Checked "Maven version" { mvn -version }
Invoke-Checked "Build candidate wheel" { python -m pip wheel --no-deps --wheel-dir (Join-Path $work "wheels") . }
Invoke-Checked "Create isolated venv" { python -m venv (Join-Path $work "venv") }
$python = Join-Path $work "venv\Scripts\python.exe"
$wheels = @(Get-ChildItem (Join-Path $work "wheels") -Filter "*.whl")
if ($wheels.Count -ne 1) { throw "Expected exactly one candidate wheel." }
Invoke-Checked "Install candidate wheel" { & $python -m pip install $wheels[0].FullName }
Invoke-Checked "Install browser/MCP test dependencies" { & $python -m pip install "playwright>=1.50,<2" "mcp>=1.30,<2" }
Invoke-Checked "Install Chromium" { & $python -m playwright install chromium }

Invoke-Checked "Spring Maven verify" { mvn -B -f integrations/spring-host/pom.xml verify }
$java = (Get-Command java).Source
Invoke-Checked "Spring tenant budget smoke" { & $python -I examples/spring_tenant_budget_smoke.py --java $java --jar integrations/spring-host/target/spring-host-0.1.0.jar --output (Join-Path $work "spring-budget") }
Invoke-Checked "Installed package/recovery smoke" { & $python -I examples/v1_release_smoke.py --output (Join-Path $work "release") }
Invoke-Checked "Upgrade/rollback smoke" { & $python -I examples/v1_upgrade_rollback_smoke.py --output (Join-Path $work "upgrade-rollback") }
Invoke-Checked "Chromium product journey" { & $python -I examples/v1_browser_smoke.py --output (Join-Path $work "browser") }

Write-Host "Acceptance reports: $work"
```

Review the four generated `report.json` files. All must say `"status": "passed"`. Keep the Windows report with the exact `git rev-parse HEAD`, Python/SQLite/Chrome/Java/Maven versions and skip reasons. The Python Quality workflow remains the source for the full pytest/Ruff result; this local sequence checks the installed wheel, Spring HTTP budget path, package/restart/recovery, both rollback modes and real Chromium UI on Windows.
