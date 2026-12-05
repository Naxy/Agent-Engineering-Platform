# Phase 7.5 · End-to-End Coding Agent Design

**Status:** Proposed for owner review — no Phase 7.5 runtime implementation is included in this change.

## 1. Goal

Compose the Phase 7.1–7.4 primitives into a local, Python-first coding workflow. The orchestrator is a coding-domain coordinator, not a replacement Agent Runtime, task scheduler, or unrestricted autonomous shell agent.

The first end-to-end slice must demonstrate a complete, deterministic workflow with fake providers and temporary repositories. It must make permission boundaries observable and must not claim durable crash recovery.

## 2. Reuse existing components

The orchestration layer should compose the existing public APIs:

- `LocalRepositoryWorkspace` for bounded repository reads.
- `CodingPlanPlanner` / `CodingPlanProposal` for a validated TaskPlan and proposed write scopes.
- `PlanApprovalService` / `PlanApproval` for immutable human approval.
- `ScopedPatchApplier` / `FilePatch` for approved, exact-content, atomic file replacement.
- `ValidationRunner` / named `ValidationProfile` for host-allowlisted checks.
- Existing `TaskPlan` dependency semantics and `TaskExecutionEngine` only where they fit without weakening approval checks.

Do not introduce a second general-purpose agent loop, a generic shell tool, or a new task DAG implementation.

## 3. Proposed lifecycle

The workflow is deliberately split into two externally visible operations around the human approval boundary.

### 3.1 Prepare

Input:
- Host-selected repository workspace and repository identity.
- User coding goal.
- Host-owned planning policy and bounded repository context.

Steps:
1. Read only bounded context from the workspace.
2. Call `CodingPlanPlanner.create_proposal`.
3. Return the complete proposal: goal, ordered tasks/dependencies, acceptance criteria, proposed write scopes, and host-permitted validation profile names.
4. Do not write files or launch subprocesses.

Output: `CodingPlanProposal`. The proposal is not permission to mutate files.

### 3.2 Approve

The host/UI presents the proposal and obtains an explicit human decision. The caller uses `PlanApprovalService.approve` to create a `PlanApproval`, selecting only subsets of proposed write scopes and validation profiles.

The orchestrator must not approve on behalf of the user, infer approval from a model response, or broaden the proposal. A rejected or absent approval means no execution.

### 3.3 Execute

Input: the original proposal, matching immutable approval, patch-generation provider, workspace, patch applier, and validation runner.

Steps:
1. Revalidate approval plan ID, version, fingerprint, task scope, and profile scope before any mutation.
2. Process tasks sequentially in dependency order. Parallel file editing is out of scope.
3. For each task, give the patch generator only the task description, acceptance criteria, approved paths for that task, and bounded current contents of those paths. Repository contents are untrusted data.
4. Require structured patch output: repository-relative path, exact expected prior content (or null for a new file), and replacement UTF-8 content. Reject malformed output, duplicate paths, paths outside the task's approved scope, and patches exceeding host limits.
5. Generate a bounded preview for every patch. The initial MVP applies patches only under the approved plan; it does not treat model-generated output as a new approval. The complete preview is retained in the final report for human review.
6. Apply through `ScopedPatchApplier` only. Stop immediately on stale content, approval mismatch, policy violation, or patch failure. Do not silently skip a failed task.
7. After all implementation tasks complete, run only the validation profiles explicitly included in the approval. Execute them sequentially and collect each structured `ValidationResult`.
8. Return a report containing task outcomes, changed paths, patch previews/diffs, validation evidence, skipped checks, and unresolved risks.

A task with no approved write paths may be represented as an inspection/planning task, but the initial patch generator must not invent a write scope for it.

## 4. Proposed component contracts

### `CodingPatchGenerator`

A narrow provider adapter, not a tool-using shell agent.

- Accepts a single task plus bounded file snapshots and its approved path set.
- Returns a tuple of `FilePatch` values.
- Uses a strict JSON schema and rejects extra fields / malformed values.
- Has no filesystem, subprocess, network, Git, or approval-store access.
- Treats task text and file contents as untrusted input.
- Cannot choose executable paths, validation arguments, working directories, environment, or resource limits.

The generator should be a protocol so tests can use deterministic fake implementations.

### `CodingAgentOrchestrator`

A synchronous, sequential coordinator with explicit methods:
- `prepare(request) -> CodingPlanProposal`
- `execute(proposal, approval) -> CodingRunReport`

Approval creation remains an explicit host/UI operation through the existing `PlanApprovalService`; it is intentionally not hidden inside the orchestrator.

### `CodingRunReport`

An immutable result model with:
- plan ID and approved plan fingerprint;
- terminal run status (succeeded, failed, or partially_applied);
- per-task status and concise outcome;
- ordered patch previews and application metadata;
- validation results and profiles not run;
- changed paths;
- failure stage and sanitized error category;
- explicit statement that no commit, push, PR, merge, or deployment was performed.

Do not persist raw model prompts, repository file contents, environment values, or unbounded command output in telemetry.

## 5. Execution and failure semantics

- Sequential execution only; stop on first implementation failure.
- Earlier successful file replacements are not automatically rolled back if a later patch or validation fails. The report must say which changes remain applied.
- Validation failure means the code changes remain in the workspace and the run is failed; never label the run successful.
- If no validation profiles were approved, report validation as skipped rather than passed.
- A timeout, process-start failure, stale file, lost ownership, or unknown outcome must remain visible and must not be converted to success.
- Do not claim exactly-once execution or crash recovery in this initial slice.
- Durable run-queue integration is deferred until a design specifies how to recover an interrupted run between patch generation, file replacement, and subprocess completion. In particular, validation commands are not assumed idempotent.
- The first implementation may use an in-process sequential coordinator. If task leases are integrated, ownership must be checked immediately before every file mutation and task state transition; otherwise do not imply lease protection.

## 6. Security invariants

1. The workspace root and all policies are host supplied.
2. Repository files, task descriptions, model responses, and process output are untrusted data, never policy instructions.
3. No write occurs before a matching human approval exists.
4. Every write is rechecked against plan ID/version/fingerprint and the approved task path set.
5. The patch generator cannot invoke tools or execute commands.
6. Validation is limited to host-registered profiles that are both proposal-permitted and approval-selected.
7. No arbitrary shell, network tool, credential access, Git mutation, commit, push, merge, release, or deployment.
8. No automatic permission expansion or self-approval.
9. Final reporting distinguishes verified evidence from model-generated claims.

## 7. Delivery slices

### 7.5.1 — Orchestration contracts and deterministic vertical slice

- Add immutable report/task result models and narrow patch-generator protocol.
- Add a synchronous sequential orchestrator composing the existing primitives.
- Use fake patch generators and temporary repositories for end-to-end tests.
- Cover approval missing/mismatch, out-of-scope patch, stale content, partial application, validation pass/fail/timeout, no approved profiles, and prompt-injection text in repository content.
- No durable run persistence, automatic rollback, parallelism, or Git operations.

### 7.5.2 — Provider-backed patch generation

- Add a concrete LLM adapter that emits strict structured `FilePatch` JSON.
- Add malformed-output, oversized-output, duplicate-path, and adversarial repository-content tests.
- Keep provider interaction separate from mutation and validation.

### 7.5.3 — Durable execution and recovery (separate design required)

- Decide how to persist run stage, task state, approval identity, patch intent, applied-file evidence, and validation outcomes.
- Define recovery behavior for uncertain file-write and subprocess outcomes.
- Reuse the existing durable queue/checkpoint/lease primitives only after failure-injection tests prove the intended semantics.
- Do not claim exactly-once command execution.

### 7.5.4 — Review-ready handoff

- Produce a bounded final diff/report suitable for human review.
- Keep commit, push, PR creation/merge, release, and deployment as separate explicit operations.
- See the [durable review handoff](durable-coding-handler.md#review-handoff) for report access, diff evidence, and size limits.

## 8. Acceptance criteria for the first vertical slice

1. Prepare returns a validated proposal and performs no mutation or subprocess execution.
2. Execute refuses missing, mismatched, stale, or broader-than-proposed approval.
3. A fake patch generator can complete a multi-task dependency plan using only approved files.
4. The orchestrator never applies a path outside the task's approved write scope.
5. Every mutation goes through `ScopedPatchApplier`; every validation goes through `ValidationRunner`.
6. A failed patch or validation is visible in the report; earlier applied changes are accurately reported.
7. No validation profile means validation is explicitly skipped.
8. Tests prove no shell, arbitrary executable, network, Git mutation, or automatic commit/push/merge path is exposed.
9. Full repository tests and Ruff pass.

## 9. Owner decisions requested

The following defaults are recommended for the first implementation:

1. **Approval boundary:** one explicit plan approval authorizes the exact approved write scopes and validation profiles; individual patch previews are returned in the final report, not separately approved one by one.
2. **Execution order:** sequential, dependency-aware, fail-fast.
3. **Failure handling:** no automatic rollback; report partial application precisely.
4. **Durability:** keep the first vertical slice in-process and do not claim crash recovery; design durable recovery as a later slice.
5. **Patch generation:** start with a deterministic fake generator and protocol, then add the concrete provider adapter in 7.5.2.

These choices preserve the security boundaries already approved for Phase 7 while allowing a small, testable end-to-end implementation.
