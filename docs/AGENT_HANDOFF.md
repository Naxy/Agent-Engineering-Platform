# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `C:\Users\wangx\Projects\Agent-Engineering-Platform`  
**Canonical entry point:** this file  
**Last verified against GitHub:** 2026-12-09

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

- Current main baseline: `0240c263b233c343b494c2af97839eab47bd32cd`.
- Phase 11.0, 11.1, 11.2, 11.3-A (#128) and 11.3-B (#129) are merged.
- Phase 11.3-C PR #130 is Draft and currently contains plan/handoff documentation only; runtime implementation is not yet delivered.
- GitHub Actions is not available due to account billing limits. Use local verification and state remote CI as not run.
- Current SQLite/Worker architecture is single-host oriented; do not describe it as multi-host distributed scheduling.
- Track TD-11.1-F ordering verification, Coding Agent E2E, Multi-Agent E2E, Platform Registry/UI and Memory/RAG gaps in `PROJECT_STATUS.md`.

## Next authorized engineering action

After this governance PR is merged, review PR #130 against `ROADMAP_V2.md` and `PROJECT_GOVERNANCE.md`. Keep the C scope bounded. Start with C1 persistent authorization core only after its task brief contains V1.0 traceability, non-goals, schema/transaction acceptance, tests and exit criteria. Do not count plan-only commits as implementation.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.