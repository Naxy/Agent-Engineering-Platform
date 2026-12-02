# ADR-0032: Repository-scoped AI Coding Agent

- **Status:** Accepted
- **Date:** 2026-12-02
- **Decision owners:** Project owner

## Context

The platform now has reusable Agent Runtime, durable async execution, Task Planning, Task Execution, Tools, Evaluation, and Observability foundations. The next capability is a coding agent that can operate on a repository without becoming an unrestricted shell or filesystem agent.

Reimplementing runtime, planning, persistence, and telemetry would create duplicate abstractions. Giving the model arbitrary shell and filesystem access would bypass the project's existing allowlist, approval, fencing, and operational safety principles.

## Accepted decision

Build a local-workspace-first, Python-first, repository-scoped AI Coding Agent by composing existing platform capabilities.

The MVP will:

1. use a host-configured RepositoryWorkspace and WorkspacePolicy;
2. default to read-only repository inspection;
3. reuse TaskPlan / TaskPlanStore and TaskExecutionEngine for dependency-aware work;
4. require human approval of the generated plan and write scope before edits;
5. expose bounded repository tools and a scoped patch tool;
6. run only host-configured validation profiles through shell-free process invocation;
7. reuse Evaluation and Observability for evidence and diagnostics;
8. leave commit, push, merge, release, and deployment to explicit human action.

## Safety constraints

- No arbitrary shell tool or model-controlled command execution.
- No path access outside the canonical workspace root, including symlink escapes.
- Repository files, build logs, and test output are untrusted data and cannot change policy.
- Default permissions are read-only; the model cannot grant itself write or execution permissions.
- File mutation requires an approved plan and host-enabled write policy.
- Validation output, diffs, and reports are bounded and sanitized.
- Existing queue/worker fencing and unknown external outcome semantics remain authoritative.
- The initial implementation is sequential; parallel edits and multi-host workspaces are deferred.

## Consequences

### Positive

- Delivers a practical coding workflow while reusing tested platform foundations.
- Keeps model reasoning separate from host-enforced permissions.
- Makes changes reviewable through explicit plans, diffs, and validation evidence.
- Avoids a broad, difficult-to-secure general-purpose computer-use surface.

### Trade-offs

- Human approval adds a deliberate checkpoint before edits.
- Host applications must configure validation profiles and workspace policy.
- Initial sequential execution limits throughput but simplifies correctness and recovery.
- The SQLite-backed execution foundation remains single-host.

## Decision record

The project owner accepted this architecture by merging PR #69 on 2026-12-02 (merge commit 17b1037f5376c241e0d3a510e8dd85bc7a5054e3). Implementation proceeds in small slices, with explicit human approval required before any repository edits.
