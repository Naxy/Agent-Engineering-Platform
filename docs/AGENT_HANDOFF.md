# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `<local-workspace>`  
**Canonical entry point:** this file  
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## 当前交付

V1.0 / M6 已由 Jon 确认目标环境验收完成。原始 2026-11-23 的 180 天 M1–M6 路线永久保留。
当前长期北极星和路线见 [项目章程 V3.0](PROJECT_CHARTER.md) 与 [总体路线图 V3.0](ROADMAP_V2.md)；当前执行计划见 [V1.2_ROADMAP.md](V1.2_ROADMAP.md)。
当前唯一开发主线为 V1.2 / M8 Multi-Agent Engineering；M7 / V1.1、M8.1、M8.2、M8.3 均已完成并合并。M8.3 PR #193 已合并至 main `87f9145`。当前执行 M8.4 Comparative Product Acceptance（Issue #194，分支 `codex/m8-4-comparative-product-acceptance`），从历史 PR #186 移植 UI/交接能力与对照 harness，并完成离线验收。Jon 此前因模型额度停止 live calls；不得发起新的 live provider 请求，除非预算限制被明确恢复。M9–M11 继续顺序等待 M8 退出。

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
6. Confirm the task traces to the North Star V3.0 and the current V1.2/M8 scope before implementation.
7. Post one concise verified startup note, then execute authorized work without asking Jon to relay routine details.

## Governance source of truth

- [Project Charter V3.0](PROJECT_CHARTER.md): North Star, original 180-day M1–M6 strategy, long-term platform boundary and approval constraints.
- [Overall Roadmap V3.0](ROADMAP_V2.md): original M1–M6 history and sequential V1.1–V1.5 evolution.
- [V1.2 Execution Roadmap](V1.2_ROADMAP.md): current M8 scope, execution sequence and exit criteria.
- [Project Governance](PROJECT_GOVERNANCE.md): task gates, P0/P1/P2, dual acceptance and anti-drift controls.
- [AI Engineering Autonomy](AI_ENGINEERING_AUTONOMY.md): roles, execution loop and approval boundaries.
- [Project Status](PROJECT_STATUS.md): sole dynamic status snapshot.
- [Project History](PROJECT_HISTORY.md): historical status snapshot before governance V2.0.

## Roles and authority

- **Jon:** owns outcomes, product priorities and material decisions; has granted standing authorization for routine implementation, branch/commit/push, Draft PR, GitHub Actions, test repair, review fixes and merge when the work remains within the confirmed roadmap and budget.
- **小G:** owns roadmap alignment, architecture planning, task briefs, independent review, engineering/product acceptance, phase exit and anti-drift checks; may autonomously complete routine engineering gates and merges under Jon's standing authorization.
- **Codex:** owns implementation within approved scope: inspect, plan, code, test, repair, document, commit, push, Draft PR and review fixes.

Routine PR merge is covered by Jon's standing authorization when exact-head checks and review pass. Explicit Jon approval is still required for material product/architecture/security changes, irreversible/destructive operations, production deployment and spending beyond the agreed budget.

## Current verified project state

- For the verified main baseline and active PR state, see [Project Status](PROJECT_STATUS.md).
- Phase 11.0, 11.1, 11.2, 11.3-A (#128) and 11.3-B (#129) are merged.
- GitHub Actions is enabled for this public repository. Verify checks on the exact PR head SHA and report each workflow result; never infer CI success from local tests.
- Current SQLite/Worker architecture is single-host oriented; do not describe it as multi-host distributed scheduling.
- Track TD-11.1-F ordering verification, Coding Agent E2E, Multi-Agent E2E, Platform Registry/UI and Memory/RAG gaps in `PROJECT_STATUS.md`.

## Next authorized engineering action

M8.3 exited through PR #193, merged as `87f9145`. Its exact tested head `a54c3a2` passed Python Quality (1017 passed / 15 skipped, Ruff clean), Spring Host Quality and Windows Coding Agent Acceptance.

M8.4 is active under [Issue #194](https://github.com/Naxy/Agent-Engineering-Platform/issues/194). PR #195 has ported the Workflow role contracts, Reviewer→Coding Agent intake and offline comparison harness onto current main. The current hardening slice adds partial usage/cost accounting for interrupted arms, complete staged/untracked changed-path detection, and explicit permission/oracle fingerprints. Complete deterministic tests and exact-head CI for safe resume. The harness must reuse terminal arms, preserve interrupted arms without automatically retrying potentially billed requests, and require an explicit `--allow-live-provider-calls` flag before any live request. Merge this non-live slice. The historical live comparison remains incomplete and model pricing was not configured. Jon explicitly stopped further live calls due to quota; do not consume additional live-model budget. Preserve this stop while autonomously completing all non-live engineering work. Do not start M9.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.
