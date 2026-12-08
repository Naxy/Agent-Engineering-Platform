# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Canonical entry point:** this file  
**Last verified against GitHub:** 2026-12-08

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
- Jon authorized merging the open historical documentation PRs #113, #115, #118 and #121.
  The integrations preserve the current canonical handoff and the historical acceptance records.

### Current main snapshot
- Phase 11.1-C merged via [#117](https://github.com/Naxy/Agent-Engineering-Platform/pull/117) at `4e73f83597217e81282de8c857d834c4a3586685`; reported post-merge regression: 110 focused, 759 full, 3 Windows symlink permission skips, Ruff passed.
- Phase 11.1-D merged via [#119](https://github.com/Naxy/Agent-Engineering-Platform/pull/119) at `aa2b7925bf77404e742b71a7c6374ced501d6cb8`; reported post-merge regression: 115 focused, 764 full, 3 skips, Ruff passed.
- Phase 11.1-E merged via [#120](https://github.com/Naxy/Agent-Engineering-Platform/pull/120) at `1e50163c79e4130f636f9f95da6524bc5fe9cc17`; reported post-merge regression: 78 focused, 773 full, 3 skips, Ruff passed. [Post-merge acceptance PR #121](https://github.com/Naxy/Agent-Engineering-Platform/pull/121) records the evidence.
- Phase 11.2 merged via [#126](https://github.com/Naxy/Agent-Engineering-Platform/pull/126) at `6c1d28ec73ebb8d9e839c6614eaec4f840f7c62d`, the latest verified remote main. Post-merge: 103 focused, 817 full passed, 3 Windows symlink permission skips, Maven 5 passed and Ruff passed. Remote Actions did not run.
- The external-operation ledger is v2. Expired pending retries enter manual reconciliation with audit evidence. Existing JSON host routes do not expose external-operation administration.

## Immediate next actions

1. [Draft PR #127](https://github.com/Naxy/Agent-Engineering-Platform/pull/127) carries the Phase 11.3 plan. The second revision specifies immutable policy version history, transactional pointer updates and database constraints for re-granting revoked permissions. It also clarifies tenant-scoped foreign keys and authorization of requests from stale policy snapshots.
2. [Phase 11.3-A PR #128](https://github.com/Naxy/Agent-Engineering-Platform/pull/128) merged at `c8b1b96fab2eeaaaa42cff26cd303468facdfa7a`. [Phase 11.3-B PR #129](https://github.com/Naxy/Agent-Engineering-Platform/pull/129) passed independent review and merged at `0240c263b233c343b494c2af97839eab47bd32cd`.
3. Phase 11.3-C starts on `codex/phase-11-3-c-service-authorization`. The first work item is the SQLite policy history and transaction checks documented in the [C kickoff](phase-11/11.3-trusted-identity.md#c-阶段启动).
4. Track the separate Phase 11.1-F budget lifecycle audit ordering follow-up.
