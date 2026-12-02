# Phase 7.2 · Coding Plan Generation and Approval

**Status:** Implementation slice in progress

## Scope

This slice turns a coding request plus bounded repository context into a reviewable proposal. It reuses the existing TaskPlan dependency DAG rather than introducing a second task model.

- CodingTaskRequest: user goal, host-supplied repository identity, and bounded context.
- CodingPlanPolicy: host-owned write-path roots, validation-profile allowlist, and plan/context limits.
- CodingPlanPlanner: provider-backed structured planning with no tools enabled.
- CodingPlanProposal: validated TaskPlan, proposed per-task write scopes, host-permitted validation profiles, and stable content fingerprint.
- PlanApprovalService: creates an immutable approval record tied to the exact plan fingerprint.
- InMemoryPlanApprovalStore: thread-safe local approval store for this slice.

## Permission rules

- Empty allowed_write_paths means no file writes may be proposed.
- Proposed paths must be normalized repository-relative POSIX paths, remain beneath host-configured roots, and avoid denied secret/VCS/generated paths.
- The planner cannot choose or expand validation profiles; these come only from host policy.
- The planner has no tools and cannot execute tasks or modify files.
- Approval must be created by a host-supplied human actor.
- An approval can only narrow per-task proposed paths and host-permitted validation profiles; it cannot add paths, tasks, or permissions.
- Approval records bind to plan_id, plan_version, and a SHA-256 fingerprint of the plan and permission proposal.
- Duplicate approval for the same plan is rejected.

## Deliberate deferrals

- No file patching, subprocess execution, Git mutation, or validation execution.
- Approval persistence beyond the in-memory store is deferred to the host integration / a later slice.
- Git status/diff remain deferred to a fixed-argument, non-shell adapter.
- Approval identity authentication and UI are responsibilities of the host application; the core library accepts an explicit actor string and does not pretend to authenticate it.

## Verification

Focused tests cover TaskPlan reuse, dependency validation, path traversal and scope enforcement, secret-path denial, plan depth/count/context limits, strict provider output, permission narrowing, fingerprint binding, and duplicate approval rejection.

Full repository pytest and Ruff checks are required before merge.
