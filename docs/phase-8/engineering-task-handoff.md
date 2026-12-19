# M8.2 — Engineering Task Decomposition & Handoff

## Product slice

Connect the M7 repository-scoped Coding Agent to the M8 durable Multi-Agent DAG without creating a second code-writing path. M7 remains the authority for repository identity, proposal generation, approved write scopes, validation profiles, patch application and human disposition.

## Role DAG

`EngineeringHandoffCoordinator` persists a host-owned DAG:

1. **Planner / plan_handoff** — emits the exact M7 `CodingPlanProposal` as bounded structured evidence: proposal fingerprint, task IDs/titles/descriptions/dependencies/acceptance criteria, proposed write scopes and permitted validation profiles.
2. **Engineer / one node per coding task** — every original M7 task is assigned a distinct `engineer__<task_id>` DAG node. The original dependency graph is preserved, and each task also depends on the Planner handoff. Each node derives a one-task subproposal and a narrower approval from the exact M7 human approval, then delegates to `CodingAgentOrchestrator.execute`. This preserves M7 patch generation, path checks, previews, patch application and partial-failure reporting without giving role agents direct filesystem or shell access.
3. **Engineer / validation_handoff** — runs only after all engineering task nodes complete. It invokes the existing M7 `ValidationRunner` for explicitly approved profiles and emits per-profile status. Validation failure remains visible to Reviewer and cannot be mistaken for success.
4. **Reviewer / engineering_review** — consumes Planner, every Engineer task result and validation evidence. It emits a recommendation, findings and residual risks only. It cannot create approval or disposition the run; final disposition remains the separate M7 human-review operation.

The Multi-Agent scheduler uses a single worker for this shared-workspace integration. M8.2 establishes explicit per-task role assignment and dependency-aware handoffs; parallel workspace mutation is not enabled.

## Identity, persistence and recovery

- Multi-Agent registration persists the plan, task dependencies, host role assignments and M8.1 result contracts in SQLite.
- The proposal fingerprint and a stable host handoff policy version participate in the provisional execution identity.
- After human approval, the exact approval payload (proposal fingerprint, approver, timestamp, approved write scopes and approved validation profiles) is hashed and bound into a distinct approved execution identity.
- Resume accepts only the matching provisional or approved identity and then executes the approved identity. A changed approval creates a different execution ID and cannot take over an in-flight run.
- A host restart must rehydrate the same proposal, role registry/contracts, policy version and exact M7 approval.
- `submit` only registers the pre-approval DAG. It must not execute roles or mutate the repository.
- `load_status` and `load_report` are inspection-only; approved runs are inspected using the approved execution ID and matching approval.

## Security invariants

- Role agents are host-registered; caller data cannot provide role instructions, contracts, providers or capabilities.
- No Engineer execution, patch application or validation before explicit approval of the exact proposal fingerprint and approved scopes.
- Per-task derived approvals can only narrow the original human-approved write scope and validation profiles.
- All writes and validation continue through M7 `CodingAgentOrchestrator`, `ScopedPatchApplier` and `ValidationRunner`.
- Reviewer output is advisory. It cannot approve, accept, merge, deploy or overwrite committed results.
- Structured output is validated by M8.1 before downstream tasks become ready.

## Acceptance

- Submit persists a DAG with one Engineer node per coding subtask and leaves the Coding Agent untouched.
- Original coding dependencies and per-task write scopes are preserved in Planner handoff and role assignments.
- Missing/mismatched approval fails before any Engineer invocation or repository write.
- Exact approval executes each M7 task once, in dependency order, using only its narrowed approved scope.
- Approved validation profiles run only after all Engineer tasks complete.
- Invalid upstream contract blocks dependent roles; Reviewer sees validation failure as failed evidence.
- Restart with identical proposal, policy, contracts and exact approval resumes the same execution without repeating completed work.
- Changed host policy, approved scopes or validation profiles cannot silently take over an existing execution identity.
- Status/report expose role/dependency state without provider prompts or secret payloads.
- Python Quality, Spring Host Quality (when affected), and Windows Coding Agent Acceptance pass on the exact final PR head.

## Non-goals

Parallel workspace mutation, conflict resolution, retry/takeover policy, comparative multi-vs-single experiments, arbitrary shell, automatic approval/merge/deploy and M9 general platform features.
