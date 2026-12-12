# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Canonical entry point:** this file  
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## Mandatory startup

1. Read this file, `docs/PROJECT_CHARTER.md`, `docs/ROADMAP_V2.md`, `docs/PROJECT_GOVERNANCE.md`, `docs/AI_ENGINEERING_AUTONOMY.md` and `docs/PROJECT_STATUS.md`.
2. Read the active phase design, ADR, acceptance report and PR.
3. Verify live Git state and do not trust snapshots blindly:
   ```powershell
   git status --short --branch
   git fetch origin
   git branch -vv
   git log -1 --oneline --decorate
   git stash list
   ```
4. Verify active PR state, base/head SHAs, review threads, checks and mergeability.
5. Preserve local changes, stashes, historical branches and tags. Never reset/clean/delete as a shortcut.
6. Confirm the task traces to V1.0 and is within the approved roadmap scope before implementation.
7. Post one concise verified startup note, then execute authorized work without asking Jon to relay routine details.

## Governance source of truth

- [Project Charter](PROJECT_CHARTER.md): North Star, V1.0 scope and architectural boundaries.
- [Roadmap V2.0](ROADMAP_V2.md): M1–M6 mapping, Phase 11 closeout, productization and exit criteria.
- [Project Governance](PROJECT_GOVERNANCE.md): task gates, P0/P1/P2, dual acceptance and anti-drift controls.
- [AI Engineering Autonomy](AI_ENGINEERING_AUTONOMY.md): roles, execution loop and approval boundaries.
- [Project Status](PROJECT_STATUS.md): sole dynamic status snapshot.
- [Project History](PROJECT_HISTORY.md): historical status snapshot before governance V2.0.

## Roles and authority

- **Jon:** owns outcomes and priorities; approves material scope/architecture/security changes, main merges, production deployment, destructive operations and material spending.
- **小G:** owns roadmap alignment, architecture planning, task briefs, independent review, engineering/product acceptance, phase exit and anti-drift checks.
- **Codex:** owns implementation within approved scope: inspect, plan, code, test, repair, document, commit, push, Draft PR and review fixes.

小G review is not merge authorization. Codex must not merge main or deploy production without explicit Jon approval.

## Current verified project state

- For the verified main baseline and active PR state, see [Project Status](PROJECT_STATUS.md).
- Phase 11.0, 11.1, 11.2, 11.3-A (#128) and 11.3-B (#129) are merged.
- GitHub Actions is not available due to account billing limits. Use local verification and state remote CI as not run.
- Current SQLite/Worker architecture is single-host oriented; do not describe it as multi-host distributed scheduling.
- Track TD-11.1-F ordering verification, Coding Agent E2E, Multi-Agent E2E, Platform Registry/UI and Memory/RAG gaps in `PROJECT_STATUS.md`.

## Next authorized engineering action

Follow the next action in [Project Status](PROJECT_STATUS.md) and the approved scope in [the Phase 11.3 task brief](phase-11/11.3-trusted-identity.md). Verify the active Draft's base and reviewed prerequisite HEAD before editing a stacked branch.

For C2, the implementation at tested SHA `06c30cf483e50d180bb4d46a8b5a0c747eea7bda` passed 小G's source-level independent review on 2026-12-12. Codex reported Python focused/full tests, Docker validation, Maven and Ruff passing; 小G did not independently rerun them. PR #132 remains Draft and now targets main after C1 was merged; C1 PR #130 was merged to main on 2026-12-12 as merge commit `29d09e982e7e736648c25b8fad174c5d8e764298`. Do not merge PR #132 or start C3 until Jon authorizes the next step. The initial duplicate-submit finding was withdrawn after confirming that the queue checks tenant and submitter before comparing payloads.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.
