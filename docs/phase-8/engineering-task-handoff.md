# M8.2 — Engineering Task Decomposition & Handoff

## Product slice

Connect the M7 repository-scoped Coding Agent to the M8 durable Multi-Agent DAG without creating a second code-writing path. M7 remains the authority for repository identity, proposal generation, approved write scopes, validation profiles, patch application and human disposition.

## Current orchestration contract

`EngineeringHandoffCoordinator` persists a host-owned three-stage DAG:

1. **Planner / plan_handoff** — emits the exact M7 `CodingPlanProposal` as bounded structured evidence: proposal fingerprint, task IDs/titles/descriptions/dependencies/acceptance criteria, proposed write scopes and permitted validation profiles.
2. **Engineer / engineering_execution** — runs only after `resume(execution_id, proposal, approval)` validates the immutable `PlanApproval` against the exact proposal. The role delegates to `CodingAgentOrchestrator.execute`; it does not receive filesystem, shell, patch application or validation capabilities itself.
3. **Reviewer / engineering_review** — consumes the structured Planner and Engineer handoffs and emits a bounded review recommendation, findings and residual risks. It cannot create approval or write files; final disposition remains the separate M7 human-review operation.

The existing M7 coding proposal already contains a dependency-aware multi-task plan. This first M8.2 integration carries that complete task DAG and per-task write scopes through the Planner handoff; M7's approved executor remains responsible for applying the plan in its established dependency order. M8.2 does not yet parallelize individual coding tasks across Engineer agents.

## Identity, persistence and recovery

- Multi-Agent registration persists the plan, task dependencies, host role assignments and M8.1 result contracts in SQLite.
- The M7 proposal fingerprint is embedded in the handoff plan. A different proposal produces a different execution identity.
- A stable host handoff policy version is embedded in the plan identity; increment it when role orchestration semantics change.
- The host must rehydrate the same proposal, role registry/contracts and the persisted M7 approval after restart. A missing or mismatched approval must fail before the Engineer role is invoked.
- `submit` only registers the DAG. It must not execute roles or mutate the repository.
- `load_status` and `load_report` are inspection-only.

## Security invariants

- Role agents are host-registered; caller data cannot provide role instructions, contracts, providers or capabilities.
- No Engineer execution, patch application or validation before explicit approval of the exact proposal fingerprint and approved scopes.
- All writes and validation continue through M7 `CodingAgentOrchestrator`, `ScopedPatchApplier` and `ValidationRunner`.
- Reviewer output is advisory. It cannot approve, accept, merge, deploy or overwrite committed results.
- Structured output is validated by M8.1 before downstream tasks become ready.

## Acceptance

- Submit persists a three-stage DAG and leaves the Coding Agent untouched.
- Missing/mismatched approval fails before any Engineer invocation or repository write.
- Exact approval executes the M7 coding workflow once and exposes structured results to Reviewer.
- Invalid Planner/Engineer/Reviewer output blocks downstream roles.
- Restart with identical proposal, host policy, contracts and approval resumes the same execution identity; changed proposal/policy cannot silently take over.
- Status/report expose role/dependency state without provider prompts or secret payloads.
- Full Python, Spring Host and Windows Coding Agent Acceptance pass on the exact final PR head.

## Non-goals

Parallel execution of individual coding subtasks, conflict resolution, retry/takeover policy, comparative multi-vs-single experiments, arbitrary shell, automatic approval/merge/deploy and M9 general platform features.
