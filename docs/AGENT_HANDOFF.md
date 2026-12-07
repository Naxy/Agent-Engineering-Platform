# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Canonical entry point:** this file  
**Last verified against GitHub:** 2026-12-07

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
- Phase 11.1-C merged via [#117](https://github.com/Naxy/Agent-Engineering-Platform/pull/117) at `4e73f83597217e81282de8c857d834c4a3586685`; reported post-merge regression: 110 focused, 759 full, 3 Windows symlink permission skips, Ruff passed.
- Phase 11.1-D merged via [#119](https://github.com/Naxy/Agent-Engineering-Platform/pull/119) at `aa2b7925bf77404e742b71a7c6374ced501d6cb8`; reported post-merge regression: 115 focused, 764 full, 3 skips, Ruff passed.
- Phase 11.1-E merged via [#120](https://github.com/Naxy/Agent-Engineering-Platform/pull/120) at `1e50163c79e4130f636f9f95da6524bc5fe9cc17`; reported post-merge regression: 78 focused, 773 full, 3 skips, Ruff passed. [Post-merge acceptance PR #121](https://github.com/Naxy/Agent-Engineering-Platform/pull/121) records the evidence and is still Draft.
- Latest verified remote `main` SHA: `1e50163c79e4130f636f9f95da6524bc5fe9cc17`. GitHub Actions has not executed test steps due to billing restrictions; remote CI remains unverified.

## Immediate next actions

1. Phase 11.1-F is merged through [PR #123](https://github.com/Naxy/Agent-Engineering-Platform/pull/123).
   The kickoff specification [PR #122](https://github.com/Naxy/Agent-Engineering-Platform/pull/122)
   merged first at `5ed8d5ebb3cb2878d34a51a293647b47dac015d6`; implementation merge is
   `a5463c2aaedb1aa806b033f46884a430aadf6293`.
2. Phase 11.2 design and acceptance draft is under independent review in
   [Draft PR #124](https://github.com/Naxy/Agent-Engineering-Platform/pull/124).
   Read [the external tool side-effect protocol](phase-11/11.2-external-tool-side-effects.md)
   before implementation. No runtime changes are authorized by this design-only PR.
3. The design review must resolve target idempotency retention, negative-lookup/quiescence
   guarantees, trusted-host approval, manual reconciliation and dedicated operation-ledger
   storage. Only after the design contract is accepted should Codex begin implementation.
4. Track the Phase 11.1-F P2 audit-hardening follow-up: `budget_operations.py` currently
   orders lifecycle operations by implicit SQLite `rowid`; evaluate an explicit durable
   ordering key and VACUUM/reopen regression in a separate scoped change. This is not a
   Phase 11.2 release blocker.

## Phase 11.1-F — scope and review checklist

**Name:** Budget audit and operator workflows.

See the full design and acceptance contract in [11.1-F kickoff specification](phase-11/11.1-f-budget-audit-operations.md). Implementation must reuse SQLiteBudgetStore v4, existing lifecycle/recovery semantics and current Worker lease/fencing. Read-only audit and consistency diagnostics come first; no automatic release, retry, settlement or cleanup. Production mutation, cross-host coordination and unrelated host redesign are out of scope.

## Autonomous execution loop

For each milestone: inspect → plan → implement → focused tests → repair → full regression → security/concurrency review → update docs → commit/push → Draft PR → 小G independent review → autonomous fixes → consolidated report.

Stop and escalate only for security/data-integrity risks, material architecture conflicts, destructive actions, missing permissions/paid services, irreproducible critical failures, or a decision explicitly reserved for Jon.

## Required delivery report

Include exact repo, branch, base/head/implementation SHAs, PR URL/state, changed files, design summary, exact test commands and pass/skip/fail counts, environment, remote CI state, migration/rollback evidence, security and concurrency review, known limitations, unresolved findings, and the next action/approval required.

**Operating principle:** Jon sets outcomes and approvals. 小G owns engineering direction and independent oversight. Codex owns execution to verified delivery. Routine engineering must not require Jon to shuttle messages between agents.
