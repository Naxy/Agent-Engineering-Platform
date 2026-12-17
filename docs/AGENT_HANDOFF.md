# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `<local-workspace>`  
**Canonical entry point:** this file  
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## 当前交付

V1.0 / M6 已由 Jon 确认目标环境验收完成。原始 2026-11-23 的 180 天 M1–M6 路线永久保留。
当前长期北极星和路线见 [项目章程 V3.0](PROJECT_CHARTER.md) 与 [总体路线图 V3.0](ROADMAP_V2.md)；当前执行计划见 [V1.1_ROADMAP.md](V1.1_ROADMAP.md)。
当前唯一开发主线为 V1.1 / M7 Autonomous Coding Agent；M7 总任务 #177，M7.1 任务 #179。M8–M11 是顺序长期路线，不并行启动。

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
6. Confirm the task traces to the North Star V3.0 and current V1.1/M7 scope before implementation.
7. Post one concise verified startup note, then execute authorized work without asking Jon to relay routine details.

## Governance source of truth

- [Project Charter V3.0](PROJECT_CHARTER.md): North Star, original 180-day M1–M6 strategy, long-term platform boundary and approval constraints.
- [Overall Roadmap V3.0](ROADMAP_V2.md): original M1–M6 history and sequential V1.1–V1.5 evolution.
- [V1.1 Execution Roadmap](V1.1_ROADMAP.md): current M7 scope, execution sequence and exit criteria.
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
- GitHub Actions is enabled for this public repository. Verify checks on the exact PR head SHA and report each workflow result; never infer CI success from local tests.
- Current SQLite/Worker architecture is single-host oriented; do not describe it as multi-host distributed scheduling.
- Track TD-11.1-F ordering verification, Coding Agent E2E, Multi-Agent E2E, Platform Registry/UI and Memory/RAG gaps in `PROJECT_STATUS.md`.

## Next authorized engineering action

Continue M7.3 in [Draft PR #184](https://github.com/Naxy/Agent-Engineering-Platform/pull/184). Latest tested code head `04e9c4b` passed Python Quality (978 passed / 15 skipped; Ruff passed), Spring Host Quality (8 tests passed; build successful), and Windows Coding Agent Acceptance. The Windows browser journey ran in an isolated clone of the actual Agent Engineering Platform repository, proved an initial validation failure, one bounded two-file repair, a passing second validation, and persisted human acceptance in Unified Runs. Host configuration now exposes the retry-safe validation flag and bounded repair-attempt count (0–2, default 1). Next, Jon's target-environment/target-repository acceptance remains required; inspect the final diff and evidence, and resolve any findings. Keep work within M7; do not start M8 in parallel. Main merges and production deployments require Jon's explicit authorization.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.
