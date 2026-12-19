# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `<local-workspace>`  
**Canonical entry point:** this file  
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## 当前交付

V1.0 / M6 已由 Jon 确认目标环境验收完成。原始 2026-11-23 的 180 天 M1–M6 路线永久保留。
当前长期北极星和路线见 [项目章程 V3.0](PROJECT_CHARTER.md) 与 [总体路线图 V3.0](ROADMAP_V2.md)；当前执行计划见 [V1.2_ROADMAP.md](V1.2_ROADMAP.md)。
当前唯一开发主线为 V1.2 / M8 Multi-Agent Engineering；M7 / V1.1 已由 PR #184 合并退出，M8.1 已由 PR #187 合并退出。M8.2 首个纵向切片由 PR #189 合并。M8 总任务 #185；当前继续 M8.2（Issue #188）：逐个 coding subtask 建立 Engineer DAG 节点，独立验证节点和 Reviewer 节点，执行身份绑定精确审批范围与验证配置。M8.3–M8.4 和 M9–M11 仍按路线顺序推进，不并行启动。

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

M8.1 exited through PR #187 (squash commit `59a7c09`). M8.2's first vertical slice merged through PR #189 as `bfb790c`; exact PR head `7701636` passed Python Quality (1002 passed / 15 skipped; Ruff clean) and Windows Coding Agent Acceptance.

M8.2 continues on `codex/m8-2-per-task-engineering-roles` under Issue #188. The next slice maps every original M7 coding subtask to a distinct Engineer DAG node, preserving original dependencies; adds a separate validation node and final advisory Reviewer node; derives per-task narrowed M7 proposals/approvals so every patch still passes through the original M7 orchestrator; and binds the exact approved write scopes, validation profiles, actor and approval timestamp into a separate approved execution identity. A changed approval cannot take over an in-flight run.

Current head: `d5bfe1f` plus the regression-test commit `5bf6f14`. Full tests and code review remain pending. Keep M8.3 and M9 deferred until M8.2 exit.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.
