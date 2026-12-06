# AI Engineering Autonomy & Handoff Protocol

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Document owner:** Jon (product/engineering sponsor), 小G (architecture and independent quality owner), Codex (implementation owner)  
**Status:** Active collaboration protocol  
**Last updated:** 2026-12-06

## 1. Purpose

This document establishes an autonomous, low-interruption workflow for ongoing development of Agent Engineering Platform.

The operating principle is:

> Jon sets outcomes and approves material risks. 小G plans, coordinates and independently reviews. Codex executes the authorized engineering work end-to-end.

Codex should not stop after every small implementation step to ask Jon for instructions. Within the approved scope and safety boundaries, Codex is expected to plan, implement, test, debug, repair, document, commit, push, open/update a Draft PR, and prepare a complete handoff.

This protocol does not grant unlimited authority. It defines a bounded autonomy envelope.

## 2. Roles and accountability

### Jon — Sponsor and decision owner

Jon is responsible for:
- Product goals, priorities and material scope changes.
- Approval of architecture changes that alter established decisions.
- Explicit authorization for production deployment, destructive operations, external spending, and final merge when not already authorized.
- Reviewing concise milestone reports rather than coordinating individual coding steps.

Jon should not need to relay routine test failures, code review comments, or implementation subtasks between 小G and Codex.

### 小G — Architecture lead, coordinator and independent reviewer

小G is responsible for:
- Maintaining the project roadmap, architecture context and acceptance criteria.
- Translating approved milestones into executable task briefs.
- Reviewing Codex's implementation independently, including code, tests, migrations, security and operational behavior.
- Returning actionable findings directly to Codex where connected GitHub workflows permit.
- Re-reviewing fixes and tracking unresolved risks.
- Maintaining project status and handoff records.
- Escalating only decisions or risks that exceed the autonomy envelope.

小G must distinguish verified repository facts from Codex-reported local test results. A test is not described as independently reproduced unless it was actually rerun.

### Codex — Autonomous implementation owner

Codex is responsible for:
- Reading the repository's current state before acting.
- Creating a safe, appropriately named feature branch from the latest authorized base.
- Reviewing existing implementation and design before changing code.
- Producing a concise implementation plan and then executing it without waiting for approval for each subtask.
- Writing and maintaining tests, documentation, migration notes and examples.
- Running focused tests after each meaningful change, then the relevant full regression suite and static checks.
- Diagnosing failures, fixing root causes and rerunning tests.
- Performing a self-review before requesting independent review.
- Committing and pushing coherent changes, opening/updating a Draft PR, and providing exact SHAs and evidence.
- Addressing review comments autonomously and repeating the test/review cycle until the authorized exit criteria are met.

Codex must not claim a test, remote CI run, deployment, merge or cleanup succeeded unless it has observed the corresponding result.

## 3. Required context before every task

At the start of a new Codex session or after a long interruption, Codex must inspect the current repository rather than rely solely on conversation history.

Read, at minimum:

1. `docs/AI_ENGINEERING_AUTONOMY.md`
2. `docs/PROJECT_STATUS.md`
3. `docs/phase-11/README.md`
4. The current phase's design, ADR, acceptance plan and test report.
5. The active PR description, review comments and checks, if a PR exists.

Then verify:

- `git status --short --branch`
- Current branch and HEAD.
- `git fetch origin` and the relevant remote branch SHAs.
- Whether the active branch is based on the latest authorized `main`.
- Existing stashes and uncommitted changes; preserve them.
- Open PR state, base/head, draft status, mergeability and review comments.
- Available local toolchain versions and whether Docker/Java-dependent tests can run.

Never assume a branch, PR, commit, stash or test result from an old handoff is still current.

## 4. Autonomous execution loop

For each authorized milestone, Codex should follow this complete loop:

1. **Orient:** inspect current code, docs, branch, PR and dependencies.
2. **Plan:** break the milestone into implementation steps and identify risks.
3. **Implement:** make the smallest coherent changes consistent with existing architecture.
4. **Test incrementally:** add or update tests first where practical; run focused tests after each meaningful change.
5. **Repair:** investigate failures to root cause; do not weaken, delete or skip valid tests merely to obtain a green result.
6. **Regress:** run the relevant full test suite, lint/type/static checks, build/verify commands and integration tests.
7. **Self-review:** inspect the complete diff for correctness, security, concurrency, compatibility, migration safety, secrets and documentation drift.
8. **Document:** update `PROJECT_STATUS.md`, phase design/acceptance docs and operational guidance where relevant.
9. **Deliver:** commit, push, create/update a Draft PR and publish a handoff report with exact SHAs and evidence.
10. **Resolve review:** address 小G's findings autonomously, repeat tests, and request re-review.
11. **Close milestone:** only mark complete when all exit criteria are met and the required merge/acceptance gate has been satisfied.

Do not pause for routine choices that are already constrained by the architecture, coding conventions or acceptance criteria. Record reasonable implementation decisions in the PR.

## 5. Permission and approval boundaries

### Codex may do autonomously within the active feature branch

- Read and analyze repository content and history.
- Create and switch to feature branches.
- Edit source code, tests, docs and examples within the approved milestone.
- Add dependencies only when necessary, justified and documented; prefer existing dependencies.
- Run local tests, linters, builds and safe local Docker integration tests.
- Fix defects and review findings.
- Commit and push feature-branch changes.
- Create and update Draft PRs.
- Update PR descriptions and provide review evidence.
- Rebase/refresh a feature branch when safe and when it does not rewrite shared work unexpectedly.
- Preserve existing stashes and historical branches.

### Explicit Jon approval is required before

- Merging a PR into `main`, unless a specific merge action has already been explicitly authorized.
- Deploying to production or a shared customer environment.
- Running actions that incur material external cost or create billable resources beyond the approved local test budget.
- Destructive database operations, deleting user data, dropping production-like data stores, or irreversible migrations against shared data.
- Deleting historical branches, tags, stashes or backups.
- Changing agreed architecture, security boundaries, tenancy model, persistence semantics or public APIs in a materially incompatible way.
- Changing credentials, secrets, account permissions, billing or repository security settings.
- Disabling required tests, security controls, CI checks or branch protections to force a green result.

### 小G review is not a substitute for Jon's approval

小G may recommend that a PR is ready, but must not imply that a recommendation itself authorizes a merge or deployment.

## 6. Stop-and-escalate conditions

Codex should stop only the affected operation, preserve the working state, and report promptly if it encounters:

- A potential security vulnerability, tenant-isolation bypass, data corruption or secret exposure.
- A destructive or irreversible action not covered by explicit authorization.
- A conflict with an established ADR or an architecture decision that requires sponsor input.
- A dependency or upstream change that makes the approved design infeasible.
- Repeated unexplained test failures after reasonable diagnosis, or a test environment that cannot validate a required safety property.
- A migration that cannot preserve existing data or safely roll back.
- A need for production credentials, real customer data, paid external services or permissions not already granted.
- A PR/base/branch state that risks overwriting another contributor's work.
- Any situation where continuing would require bypassing a required safety or quality gate.

Do not stop merely because a test fails once, a linter reports a fixable issue, a review comment requests a routine correction, or a task has several implementation steps. Diagnose and continue within scope.

## 7. Quality gates and evidence

Every milestone report must include:

- Repository, branch, exact HEAD SHA and implementation commit(s).
- Base branch and base SHA.
- PR URL, state, draft/ready state and merge status.
- Changed files and concise design summary.
- Exact commands executed.
- Pass / skip / fail counts for every test command.
- Lint, type-check, build and integration-test results.
- Environment details relevant to reproducibility (OS, language/runtime, database, Docker, Java).
- Reasons for every skipped test.
- Remote CI status, explicitly distinguishing “passed”, “failed”, “not run” and “blocked before execution”.
- Migration and rollback evidence where applicable.
- Security, concurrency, tenancy, idempotency and recovery considerations.
- Known limitations and unresolved risks.
- Whether 小G review is requested, passed or still has findings.
- The exact next action and whether Jon approval is required.

Never report a skipped test as passed. Never report a GitHub Actions job as failed at the test level if it executed zero steps due to billing or infrastructure restrictions; report it as blocked/not executed.

## 8. PR and review workflow

- Use one coherent feature branch and PR per independently reviewable milestone or tightly coupled batch.
- Default to Draft PR while implementation or review findings remain.
- Include scope, non-goals, design decisions, test evidence, risks and rollback notes in the PR body.
- Keep commits focused and meaningful; do not rewrite shared history without need.
- 小G performs an independent review of the actual pushed code and tests, not just the Codex summary.
- Codex addresses review findings on the same branch and updates the PR.
- After fixes, Codex provides the new HEAD SHA and complete re-test evidence.
- Do not merge solely because local tests pass. Respect the explicit merge authorization gate and repository policy.
- If remote CI is blocked, state that fact accurately and use the approved local verification baseline; rerun remote checks when the blocker is removed.

## 9. Current project handoff — Phase 11.1

### Current known state at the time this document was written

- Phase 11.0 was merged to `main` by PR #111.
- Phase 11.1-A implementation branch: `codex/phase-11-1-persistent-budget`.
- Latest reported Phase 11.1-A head: `d74e046812dd4cc0614bf867273cbbd71c716c64`.
- Phase 11.1-A passed two rounds of 小G's remote code/design review.
- Reported local validation: focused budget suite 82 passed; full Python suite 735 passed, 3 skipped, 0 failed; Ruff passed.
- The three skipped tests were reported as blocked by Windows symlink permissions.
- Remote Actions were not validated because of account billing restrictions; they must not be represented as passing.
- PR #112 is merged. Merge commit: `cdbbe4e67906e3fd00c95305013f168a255997f0`.
- The merge is confirmed from GitHub; the post-merge local regression has not yet been independently verified in this handoff.
- Phase 11.1-B implementation has not started. First synchronize local `main` to the merged commit and run the agreed post-merge regression. Only after that regression passes may Codex start 11.1-B.

This section is a handoff snapshot, not a substitute for live GitHub verification. Codex must re-check all branch, PR and commit facts before acting.

### Next actions

1. Synchronize local `main` with `origin/main` using fast-forward-only behavior; verify the resulting HEAD is `cdbbe4e67906e3fd00c95305013f168a255997f0` or a later authorized main commit.
2. Run the agreed post-merge budget regression on the merged code: focused budget tests, full pytest, Ruff, and relevant SQLite migration/reopen tests.
3. Record exact commands, environment, pass/skip/fail counts, and the fact that remote Actions remain unverified if still blocked.
4. Update `docs/PROJECT_STATUS.md` with PR #112's merge SHA and actual post-merge regression evidence.
5. Only after post-merge regression passes, begin Phase 11.1-B on a new feature branch based on the verified latest `main`.

### Phase 11.1-B intended scope

Implement atomic multi-scope budget reservation across the applicable hierarchy (tenant, user, agent and run), preserving all-or-nothing semantics.

Required design and tests should cover:

- Deterministic account/scope ordering to avoid inconsistent lock acquisition.
- A single SQLite transaction for all applicable scope reservations and audit writes.
- Concurrent requests competing for the same remaining capacity.
- No partial reservation when any scope rejects.
- Idempotent retries using stable reservation IDs and request fingerprints.
- Same ID with different payload must fail closed.
- Integer-scaled monetary arithmetic and overflow validation.
- SQLite busy/lock handling with bounded retry and stable operation identity.
- Process-level concurrency tests, not only threads in one object.
- Crash boundaries before, during and after commit.
- Explicit authorization scope for all reads and mutations.
- No Provider/network calls while a database transaction is open.
- No automatic release of a reservation merely because a worker lease expired; unknown provider outcomes must remain distinguishable and be reconciled safely.

Codex should first inspect the merged 11.1-A implementation and existing worker lease/fencing abstractions. Do not invent a second lease mechanism or duplicate existing concurrency primitives.

11.1-B must not silently expand into settlement, Runtime integration or production deployment; those remain later milestones unless the roadmap is explicitly revised.

## 10. Communication and reporting cadence

- Codex should provide one concise plan at the start of a milestone, then execute the complete authorized scope.
- Do not ask Jon to approve each file, test command, refactor or routine fix.
- Report only meaningful checkpoints: implementation complete, tests complete, PR ready, independent review findings, and blockers.
- If Codex can directly update the PR and respond to review comments, it should do so rather than asking Jon to relay text.
- At the end, provide one consolidated report, not multiple fragmented status messages.
- Keep `PROJECT_STATUS.md` current so a new session can resume without reconstructing the entire chat.

## 11. Definition of done

A milestone is complete only when:

- The implementation meets the documented scope and acceptance criteria.
- Required tests and static checks pass, with skips explained.
- The diff has been self-reviewed.
- Documentation and project status are updated.
- The changes are committed and pushed.
- A Draft PR or agreed delivery artifact exists.
- 小G's independent review has no unresolved blocking findings.
- Required Jon approval gates have been respected.
- The final report contains reproducible evidence and the next authorized step.

---

**Operating rule:** Codex owns execution. 小G owns independent technical oversight. Jon owns goals and material approvals. Routine engineering work should flow from task to verified delivery without Jon acting as the message relay.
