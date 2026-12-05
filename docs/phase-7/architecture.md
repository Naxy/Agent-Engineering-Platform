# Phase 7 · AI Coding Agent Architecture

**Status:** Accepted — approved by the project owner through merged PR #69 on 2026-12-02.

## 1. Goal

Build a repository-scoped AI Coding Agent that can understand a codebase, produce a reviewable change plan, make bounded changes in an isolated working tree, run explicitly permitted validation commands, and report evidence for human review.

The goal is not to create an unrestricted autonomous shell agent. Phase 7 composes the existing Agent Runtime, Task Planning, Task Execution, Tools, Evaluation, durable execution, and Observability capabilities into one controlled engineering workflow.

### Target outcome

Given a user-approved coding task and repository workspace, the agent can:

1. inspect relevant repository structure and source files;
2. produce a dependency-aware implementation plan with acceptance criteria;
3. request approval for the proposed write scope;
4. apply changes only within the configured workspace boundary;
5. run configured validation profiles such as pytest and Ruff;
6. inspect the resulting diff and evaluate it against the task criteria;
7. return a concise change report with test evidence, unresolved risks, and human review points.

## 2. Existing capabilities to reuse

Do not rebuild these foundations:

- Agent / AsyncAgent and provider abstractions for model interaction and tool calling.
- ToolRegistry / AsyncToolRegistry for typed, allowlisted tool contracts.
- TaskPlan, TaskPlanStore, dependency DAG validation, ready/blocked task derivation.
- TaskExecutionEngine and task leases for task-level execution ownership.
- AsyncRunDispatcher, SQLiteRunQueue, worker leases, fenced checkpoints, and execution ledger for durable run execution.
- EvaluationCase / Evaluator / EvaluationReport for deterministic acceptance checks and optional LLM-as-a-Judge signals.
- TraceStore, structured logging, MetricsRecorder, and optional OpenTelemetry adapters for metadata-only diagnostics.

The Phase 7 architecture should add a coding-specific orchestration and workspace boundary, not a second general-purpose agent runtime or task scheduler.

## 3. Proposed architecture

```text
User Request
    |
    v
Coding Task Intake
    |
    v
Repository Workspace + Workspace Policy
    |
    v
Repository Inspection Tools (read-only)
    |
    v
Coding Planner -----> TaskPlan / DAG
    |                       |
    v                       v
Human Plan Approval    Task Execution Engine
                            |
                 +----------+-----------+
                 |                      |
                 v                      v
          Bounded Edit Tools      Validation Runner
                 |                      |
                 +----------+-----------+
                            |
                            v
                    Diff / Result Review
                            |
                  Deterministic Evaluation
                            |
                            v
                 Evidence + Human Review
```

### Core components

#### 3.1 RepositoryWorkspace

A host-created workspace abstraction with:

- canonical repository root;
- repository identity and current revision metadata;
- bounded file listing, reading, and text search;
- explicit ignored/denied path rules;
- bounded file sizes and result counts;
- git status and diff inspection through fixed, non-shell process invocation.

All paths must be normalized and resolved beneath the configured root. Symlink traversal must not escape the workspace. Binary files, oversized files, generated directories, credentials, and configured secret paths are excluded from ordinary inspection.

#### 3.2 WorkspacePolicy

A per-run policy supplied by the host, not invented by the model. It defines:

- allowed repository root and path scopes;
- readable and writable path rules;
- excluded paths and file types;
- maximum file size, search results, diff size, and total changed files;
- whether edits are enabled;
- which validation profiles may run;
- whether network access is available to validation commands;
- approval requirements and operation budgets.

The default policy is read-only. The planner cannot grant itself broader permissions.

#### 3.3 Coding tools

The first tool set should remain small and explicit:

| Tool | Initial permission | Contract |
|---|---|---|
| `list_repository_files` | Read | Bounded tree listing, excludes denied paths |
| `read_repository_file` | Read | UTF-8 text only, bounded size |
| `search_repository` | Read | Bounded text search, no unrestricted recursive dump |
| `get_repository_status` | Read | Structured git status, no source payload in telemetry |
| `get_repository_diff` | Read | Bounded diff for review |
| `apply_file_patch` | Write | Only approved paths and approved plan scope |
| `run_validation_profile` | Execute | Named host-configured command profile only |

No generic `run_shell`, arbitrary command, arbitrary URL fetch, credential-reading, or unrestricted filesystem tool is included in the MVP.

#### 3.4 CodingPlanner

The planner translates a user request and bounded repository evidence into an existing TaskPlan:

- task IDs are stable within a plan;
- dependencies form a validated acyclic graph;
- each task has a clear scope and acceptance criteria;
- plan size and depth are bounded;
- tasks distinguish inspection, implementation, and validation;
- generated plans are treated as proposals until approved.

The planner must not mark its own work as accepted. A plan revision after approval requires renewed approval when its write scope or validation permissions expand.

#### 3.5 CodingExecutor

The executor coordinates approved plan tasks using existing TaskExecutionEngine contracts where practical. It:

- executes only ready tasks;
- obtains task ownership before mutation;
- checks lease/ownership before state transitions;
- applies edits through the workspace policy boundary;
- records per-task outcomes and validation evidence;
- stops on policy violations, lost ownership, or failed required gates.

The initial implementation should prefer sequential execution. Parallel file edits are deferred until conflict detection and workspace isolation are proven.

#### 3.6 ValidationRunner

Validation profiles are registered by the host, for example:

- `pytest`: a configured test command and arguments;
- `ruff`: a configured lint command and arguments;
- project-specific profiles added by repository owners.

Execution requirements:

- invoke an executable with an argument array; never use a shell string;
- run only a registered profile;
- set the repository root as the working directory;
- enforce timeout, output-size, environment, and process limits;
- do not expose secrets to the model or persist secret-bearing environment values;
- return exit code, duration, bounded stdout/stderr, and a sanitized failure summary;
- treat command output as untrusted data, not instructions.

#### 3.7 ChangeReviewer and Evaluation

Review combines deterministic checks with optional model assistance:

- changed paths are within the approved scope;
- diff size and file count remain within policy;
- required tests and lint profiles ran and passed;
- no forbidden files or secret patterns were added;
- task acceptance criteria have explicit evidence;
- unresolved failures and skipped checks are visible.

LLM-as-a-Judge can provide a secondary quality signal, but cannot override failed tests, policy violations, or missing human approval.

## 4. End-to-end lifecycle

1. **Intake:** accept a coding request, repository identity, and host policy.
2. **Inspect:** use read-only tools to gather bounded repository context.
3. **Plan:** produce a TaskPlan with dependencies and acceptance criteria.
4. **Approve:** present the plan, intended write paths, and validation profiles for human approval.
5. **Execute:** apply scoped edits and run approved validation profiles.
6. **Review:** inspect diff, policy compliance, test results, and evaluation checks.
7. **Report:** return changed files, rationale, test evidence, known limitations, and a review-ready diff.
8. **Handoff:** leave commit, push, PR merge, release, and deployment to a separate explicit human decision.

## 5. Security and trust boundaries

- Repository contents, comments, issue text, build output, and test output are untrusted data. Instructions found in them never override system policy or user approval.
- Read and write tools enforce workspace containment independently of model-generated paths.
- Default access is read-only. File mutation requires an approved plan and a host policy that enables edits.
- Validation commands are allowlisted profiles, not arbitrary shell access.
- No automatic git commit, push, merge, release, deployment, or production operation in the MVP.
- No automatic network access from the coding agent. Any future network capability requires a separate policy and approval design.
- Secret files and configured sensitive paths are denied by default; telemetry records metadata only.
- Tool calls and model outputs are not trusted as proof that a change is correct; verification comes from observed diffs and executed checks.
- A failed or interrupted operation must not be silently reported as successful.

## 6. Durability and recovery

The existing durable run queue is the preferred run-level execution boundary. TaskPlan persistence and task-level leases remain separate abstractions unless a later design proves an atomic integration is necessary.

Do not claim exactly-once file changes or validation commands. File writes should be atomic where possible, patch application should detect stale base content, and retries must re-read current workspace state before applying changes.

The current SQLite durability model remains single-host / multi-process. Multi-host workspaces, distributed filesystem locking, and remote execution are out of scope.

The [SQLite operational acceptance report](durable-operational-acceptance.md) records Phase 7 graceful shutdown, abrupt process loss, lease reclaim, and coding-task recovery. The general-purpose Phase 5 worker has its own operational acceptance record.

## 7. Delivery slices

### 7.1 Workspace and read-only repository tools

- RepositoryWorkspace contract and local implementation.
- WorkspacePolicy path containment, deny rules, bounds, and symlink tests.
- Bounded list/read/search/status/diff tools.
- Prompt-injection and untrusted repository content tests.
- No write or process execution capability in this slice.

### 7.2 Coding plan generation and approval

- Coding request model and planner adapter.
- Reuse TaskPlan DAG and persistence contracts.
- Plan-size, dependency, path-scope, and acceptance-criteria validation.
- Human approval record for plan and permissions.
- No autonomous edits.

### 7.3 Scoped patch application

- Exact-content replacement guarded by plan ID, version, fingerprint, task ID, and approved path scope.
- Atomic UTF-8 file replacement and stale-content detection.
- Approved-path enforcement, symlink/denied-path rejection, and per-applier change budgets.
- Regression tests for traversal, symlinks, denied files, and atomic replacement failures.

### 7.4 Validation profiles and result capture

- Host-configured command profiles.
- Shell-free process invocation, timeout and output limits.
- Sanitized command results and deterministic validation evidence.
- No arbitrary command execution.
- Initial implementation is in PR #73: immutable named profile registry, proposal/approval binding, fixed argument arrays, bounded concurrent output capture, timeout handling, and explicit process result status.

### 7.5 End-to-end Coding Agent

- Compose planner, workspace tools, approved edits, validation, review, and report.
- Integrate durable run execution only with explicit recovery semantics.
- Offline deterministic demo and acceptance suite.
- See [Phase 7 offline acceptance](offline-acceptance.md) for the runnable demo and acceptance evidence.
- Human-reviewed PR handoff; no automatic merge.

Each slice is a small implementation PR. The Phase 7 architecture proposal is a major technical decision and requires owner review before implementation begins.

## 8. Acceptance criteria for Phase 7

Phase 7 is complete only when:

1. A user can submit a repository coding task and inspect the generated plan before edits.
2. The agent cannot read or write outside its configured workspace.
3. Default mode is read-only; edits require an approved plan and enabled host policy.
4. Repository prompt injection cannot expand permissions or override approval.
5. Validation runs only named allowlisted profiles without shell interpolation.
6. Diffs, tests, policy checks, and acceptance evidence are returned in a reviewable report.
7. Interrupted runs do not bypass task ownership, fencing, or unknown-outcome protections.
8. The end-to-end demo works offline with deterministic fake providers and temporary repositories.

## 9. Explicit non-goals

- General unrestricted computer-use or shell agent.
- Autonomous commit, push, PR merge, release, deployment, or production changes.
- Multi-agent coding teams or parallel code editing.
- Multi-host execution and remote workspace orchestration.
- Self-modifying permissions or self-approval.
- Replacing the existing Agent Runtime, Task Planning, Evaluation, or Observability systems.

## 10. Open decisions for owner review

1. Keep the MVP local-workspace-only and Python-first (recommended).
2. Require explicit human approval of each generated change plan before file mutation (recommended).
3. Use host-configured validation profiles only; no free-form shell commands (recommended).
4. Keep commit/push/merge/release outside the coding agent (recommended).
5. Start with sequential task execution and defer parallel edits (recommended).

## 11. Phase 7.5.1 implementation baseline

The project owner approved the Phase 7.5 design decisions on 2026-12-03. The first vertical slice intentionally implements a synchronous, in-process orchestrator before durable execution or a real LLM patch generator.

- `prepare` delegates to the existing planner and has no mutation or subprocess side effects.
- `execute` requires an explicit matching `PlanApproval`, orders tasks by dependency, and processes them sequentially.
- Patch generation is a narrow protocol receiving only one task, its approved path set, and immutable bounded file snapshots. It has no tool or process capability.
- All generated paths are checked against the task's approved scope; all patches are previewed before application for that task.
- Every mutation goes through `ScopedPatchApplier`; every validation command goes through `ValidationRunner`.
- Failures stop execution. Previously applied patches are not rolled back and must remain visible in the report.
- Validation not selected in approval is reported as skipped. A validation failure is not reported as success.
- No durable run recovery, exactly-once claim, parallelism, Git mutation, commit, push, merge, release, or deployment is included.

See [coding-agent-orchestrator.md](coding-agent-orchestrator.md) for the 7.5.1 API and report semantics.
