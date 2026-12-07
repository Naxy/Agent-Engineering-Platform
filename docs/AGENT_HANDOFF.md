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
- Latest verified remote `main` SHA: `102b1b0576a987b8f496288d69a03d06a3b69aad`, merging Phase 11.2 design PR #124. Historical GitHub Actions runs were blocked by billing. Phase 11.2 uses local acceptance.

## Immediate next actions

1. Phase 11.1-F is merged through [PR #123](https://github.com/Naxy/Agent-Engineering-Platform/pull/123). Implementation merge base is `a5463c2aaedb1aa806b033f46884a430aadf6293`.
2. Jon approved the four Phase 11.2 design decisions on 2026-12-07: minimal trusted-host approval hook; explicit target idempotency retention; trusted-host reconciliation API only; dedicated `external_tool_operations` ledger. The approved contract is in [Phase 11.2 design](phase-11/11.2-external-tool-side-effects.md).
3. [Design PR #124](https://github.com/Naxy/Agent-Engineering-Platform/pull/124) is merged. The implementation is open as [Draft PR #126](https://github.com/Naxy/Agent-Engineering-Platform/pull/126) on `codex/phase-11-2-external-tool-implementation`. See the [operator runbook](phase-11/operations/external-tools.md) for authorization, explicit retry and migration boundaries. Jon retains merge authorization for the implementation.
4. Implementation workstreams: A) dedicated operation ledger and state machine; B) capability declarations and target adapters; C) sync/async Agent recovery integration; D) trusted-host approval/reconciliation APIs only where authenticated principal context exists; E) deterministic fault injection, migrations and full regression.
5. Preserve the no-blind-retry invariant: a negative point-in-time lookup is insufficient while the original request may still arrive. Require target deduplication or proof of absence and quiescence.
6. Track the separate 11.1-F P2 follow-up: replace implicit SQLite `rowid` lifecycle ordering with an explicit durable ordering key and VACUUM/reopen regression. This is not a Phase 11.2 release blocker.
7. Phase 11.2 review fixes in [Draft PR #126](https://github.com/Naxy/Agent-Engineering-Platform/pull/126)
   connect both no-effect reconciliation paths to explicit retry authorization and persist retention
   in schema v2. The [review acceptance](phase-11/11.2-external-tool-side-effects.md#19-independent-review-fixes)
   records exact local evidence. The implementation is awaiting independent re-review.
8. The second review identified a stranded pending retry at retention expiry. Commit
   `04f950d00d1d9c56bc15af3ab123f1567bb6f9b1` makes the expiry auditable and
   manually reconcilable. See [the second review acceptance](phase-11/11.2-external-tool-side-effects.md#20-second-review-fix) before re-reviewing #126.
