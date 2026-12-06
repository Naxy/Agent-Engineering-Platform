# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Canonical entry point:** this file  
**Last verified against GitHub:** 2026-12-06

## Start here — mandatory Codex startup procedure

At every new session, resume, or context reset:

1. Read this file completely.
2. Read `docs/AI_ENGINEERING_AUTONOMY.md`.
3. Read `docs/PROJECT_STATUS.md` and `docs/phase-11/README.md`.
4. Inspect the current phase design, ADRs, acceptance report and active PR.
5. Verify live Git state; do not trust this snapshot blindly:
   ```powershell
   git status --short --branch
   git fetch origin
   git branch -vv
   git log -1 --oneline --decorate
   git stash list
   ```
6. Query the live PR state, checks, review threads, base/head SHAs and mergeability.
7. Preserve all existing local changes, stashes, branches and historical work. Never reset, clean, drop stash or delete branches as a shortcut.
8. Post one concise startup note containing verified branch/HEAD, worktree status, active PR and next authorized task. Then continue execution without asking Jon to repeat known context.

## Roles

- **Jon:** sets product goals, approves material architecture changes, production actions, destructive operations, spending and final merge when not already explicitly authorized.
- **小G:** owns architecture planning, task orchestration, independent review and quality oversight. Distinguishes reported test evidence from tests independently rerun.
- **Codex:** owns end-to-end implementation within the approved scope: inspect, plan, code, test, diagnose, repair, self-review, document, commit, push, create/update Draft PR and resolve review findings.

Jon is not the message relay between Codex and 小G.

## Autonomy rules

Codex may autonomously read the repository, create feature branches, edit code/tests/docs, run local tests and safe local integration tests, fix ordinary failures, commit/push feature branches, create/update Draft PRs and respond to review comments.

Codex must not pause for routine file-level decisions, a fixable lint failure, the first test failure, or each implementation subtask. Diagnose, repair and rerun.

Explicit Jon approval remains required before:
- Merging any PR into `main` unless Jon has authorized that specific merge.
- Production/shared-environment deployment.
- Destructive or irreversible data operations.
- Material architecture/security/tenancy/API changes outside the approved scope.
- Deleting historical branches, tags, stashes or backups.
- Material external spending, changing credentials, billing or repository security controls.
- Disabling required tests or safeguards.

小G review is not merge authorization. Never bypass this boundary.

## Current verified project state

### Completed
- Phase 11.0 merged via PR #111.
- Phase 11.1-A merged via PR #112 at `cdbbe4e67906e3fd00c95305013f168a255997f0`.
- Phase 11.1-B merged via PR #114 at `eaefa84bdbc9bfcf3e84177aac1c3b4c64e91019`.
- Jon-provided post-merge acceptance for 11.1-B: budget focused suite 96 passed; full Python suite 749 passed, 3 skipped, 0 failed; Ruff passed. Schema v3 upgrade/rollback/reopen/audit and ResourceBudget/strict-budget/Runtime compatibility passed.
- Three test skips were Windows symlink permission limitations.
- GitHub Actions did not execute test steps due to account billing restrictions. Remote CI is **not verified** and must not be described as passing.

### Documentation PRs needing reconciliation
- PR #113 and PR #115 are open drafts. Their needed content was consolidated on main at 94c7e493d854ccbfe5c8f12ac7ff0a70bee05bbc.
- Preserve the original PRs unless Jon authorizes closing them.

### Current main snapshot
Phase 11.1-C merged via [#117](https://github.com/Naxy/Agent-Engineering-Platform/pull/117) at 4e73f83597217e81282de8c857d834c4a3586685. Post-merge verification passed: 110 focused, 759 full, 3 Windows permission skips and Ruff. [Acceptance PR #118](https://github.com/Naxy/Agent-Engineering-Platform/pull/118) records the result.

## Immediate next actions

1. Phase 11.1-D merged via [#119](https://github.com/Naxy/Agent-Engineering-Platform/pull/119) at aa2b7925bf77404e742b71a7c6374ced501d6cb8. Phase 11.1-E [Runtime integration](phase-11/11.1-e-budget-runtime.md) merged via [#120](https://github.com/Naxy/Agent-Engineering-Platform/pull/120) at `1e50163c79e4130f636f9f95da6524bc5fe9cc17`. Phase 11.1-F audit and operations has not started.
2. Address independent review findings on the feature branch and rerun local verification. Jon retains final merge authorization.
3. Run post-merge regression before advancing the roadmap.

## Phase 11.1-C — scope and review checklist

**Name:** Budget Settlement, Release & Lifecycle Management.

Before coding, Codex must inspect the merged 11.1-A/11.1-B APIs and existing worker lease/fencing abstractions, then produce a short design in the phase document. Do not invent a parallel lease/fencing mechanism.

Expected scope:
- Settlement of actual provider usage against reserved request/token/cost budgets.
- Explicit release of unused reservations.
- Durable reservation lifecycle and valid state transitions.
- Idempotent settlement/release with stable operation IDs and payload fingerprints.
- Atomic updates to all applicable hierarchy accounts, reservation state and append-only audit evidence.
- Handling of partial/unknown provider outcomes without assuming zero usage or releasing capacity unsafely.
- Concurrency safety and crash recovery across each commit boundary.
- Reconciliation behavior for stale/incomplete reservations, with bounded and auditable recovery.
- Compatibility with the existing 11.1-B reservation contract and prior ResourceBudget/Runtime behavior.

Mandatory design questions:
1. Which reservation states are legal, and which transitions are terminal?
2. How are actual usage, partial usage, unknown usage, overrun and zero usage represented?
3. How does settlement adjust every ancestor projection atomically?
4. When is release safe, and how is a provider outcome marked unknown?
5. What prevents a delayed worker from settling/releasing after losing its lease or fencing token?
6. How are retries distinguished from conflicting reuse of an operation ID?
7. How are interrupted transactions and post-commit/pre-response crashes reconciled?
8. What is the migration and rollback plan, and how are older schema versions handled?

Acceptance must include model/state-machine tests, direct SQL invariant tests, multi-process races, idempotent retry/conflict tests, crash injection before/during/after commit, migration rollback, audit integrity, focused budget tests, full Python regression, Ruff, and Java/Maven/Docker checks where relevant. Explain every skip. Clearly report remote CI as blocked/not run if Actions still executes zero steps.

Non-goals unless Jon approves a scope change:
- Cross-host distributed SQLite coordination.
- Production deployment or customer-data migration.
- Replacing the existing Worker lease/fencing architecture.
- Unrelated Runtime redesign.

## Autonomous execution loop

For each milestone: inspect → plan → implement → focused tests → repair → full regression → security/concurrency review → update docs → commit/push → Draft PR → 小G independent review → autonomous fixes → consolidated report.

Stop and escalate only for security/data-integrity risks, material architecture conflicts, destructive actions, missing permissions/paid services, irreproducible critical failures, or a decision explicitly reserved for Jon.

## Required delivery report

Include exact repo, branch, base/head/implementation SHAs, PR URL/state, changed files, design summary, exact test commands and pass/skip/fail counts, environment, remote CI state, migration/rollback evidence, security and concurrency review, known limitations, unresolved findings, and the next action/approval required.

**Operating principle:** Jon sets outcomes and approvals. 小G owns engineering direction and independent oversight. Codex owns execution to verified delivery. Routine engineering must not require Jon to shuttle messages between agents.
