# Phase 7.5.1 · Coding Agent Orchestrator

**Status:** Initial in-process vertical slice.

## Public API

The orchestration API is exported from `agent_engineering`:

- `CodingAgentOrchestrator`
- `CodingPatchGenerator`
- `CodingRunReport`
- `CodingTaskOutcome`
- `CodingAgentError`

Construct the orchestrator with one host-selected workspace, an existing `CodingPlanPlanner`, a patch generator, a `ScopedPatchApplier`, and a `ValidationRunner`. The patch applier and validation runner must refer to the same canonical workspace root.

## Lifecycle

### Prepare

`prepare(CodingTaskRequest) -> CodingPlanProposal`

Delegates to the existing planner. It does not modify files, create approval, or execute validation commands. The request's repository context must already be bounded by the host.

### Human approval

The host/UI must present the proposal and obtain explicit approval. Use the existing `PlanApprovalService` to create an immutable `PlanApproval`. The orchestrator does not approve plans or infer approval from model output.

### Execute

`execute(proposal, approval) -> CodingRunReport`

- Revalidates plan ID, version, fingerprint, write scopes, and validation profile scope.
- Orders tasks by dependency, then processes them sequentially.
- Reads only approved task paths and passes snapshots to the patch generator as an immutable mapping.
- Requires the patch generator to return a tuple of `FilePatch` objects. Each path must be unique and within that task's approved path set.
- Previews every patch for a task before applying any patch in that task.
- Applies each patch only through `ScopedPatchApplier`.
- Runs only approval-selected profiles through `ValidationRunner`.
- Stops on the first implementation or validation failure and returns structured evidence.

The patch generator protocol has no tools, filesystem handle, process runner, approval service, or validation runner. The first slice uses deterministic test fakes; a concrete LLM-backed adapter is planned for Phase 7.5.2.

## Report semantics

| Status | Meaning |
|---|---|
| `succeeded` | All tasks completed and every approved validation profile passed; if none were approved, skipped profiles are explicitly listed |
| `failed` | Execution failed before any patch was applied, or validation failed after implementation |
| `partially_applied` | A later implementation step failed after one or more earlier patches were applied |

The report includes task outcomes, patch previews, application metadata, validation results, skipped profiles, changed paths, and failure stage/category. Validation failure does not roll back changes. Previously applied patches remain in the workspace and are reported.

## Explicit non-goals

This slice does not provide:

- durable run persistence, crash recovery, leases, or exactly-once semantics;
- automatic rollback or parallel task execution;
- a real LLM patch generator;
- generic shell/tool access, network access, or arbitrary commands;
- Git status/diff integration, commit, push, PR creation/merge, release, or deployment;
- automatic acceptance-criteria evaluation.

These are separate design/implementation steps. Do not describe this in-process coordinator as crash recoverable or exactly-once.

## Security notes

Repository text and generated patch content are untrusted. Approval is bound to the exact plan fingerprint; the orchestrator rejects scopes or profiles outside the proposal. The patch applier independently checks path safety, stale content, size budgets, and approval. The validation runner independently checks the host profile registry and approval. No model-generated command or executable is accepted.
