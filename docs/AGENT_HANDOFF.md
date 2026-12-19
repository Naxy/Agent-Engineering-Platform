# Agent Handoff — Agent Engineering Platform

**Repository:** `Naxy/Agent-Engineering-Platform`  
**Local workspace:** `<local-workspace>`  
**Canonical entry point:** this file  
**Live snapshot:** [Project Status](PROJECT_STATUS.md)

## 当前交付

V1.0 / M6 已由 Jon 确认目标环境验收完成。原始 2026-11-23 的 180 天 M1–M6 路线永久保留。
当前长期北极星和路线见 [项目章程 V3.0](PROJECT_CHARTER.md) 与 [总体路线图 V3.0](ROADMAP_V2.md)；当前执行计划见 [V1.2_ROADMAP.md](V1.2_ROADMAP.md)。
当前唯一开发主线为 V1.2 / M8 Multi-Agent Engineering；M7 / V1.1、M8.1、M8.2 均已完成并合并（M8.2 由 PR #189/#190/#191 交付）。M8 总任务 #185；当前执行 M8.3 Conflict, Retry, Takeover & Correlated Evidence（Issue #192，PR #193，分支 `codex/m8-3-retry-takeover-evidence`）。M8.4 和 M9–M11 仍按路线顺序推进，不并行启动。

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
- [V1.1 Execution Roadmap](V1.1_ROADMAP.md): current M7 scope, execution sequence and exit criteria.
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

M8.1 and M8.2 are complete. M8.2 final evidence: PR #191 exact head `9b32395` passed Python Quality (1004 passed / 15 skipped, Ruff clean); PR #190 exact head `8f3a6c4` passed Windows Coding Agent Acceptance.

M8.3 is active under [Issue #192](https://github.com/Naxy/Agent-Engineering-Platform/issues/192), branch `codex/m8-3-retry-takeover-evidence`. Initial implementation adds host-owned `RoleRetryPolicy` (1–5 attempts, explicit retryable categories, bounded backoff and replay-safe policy), durable SQLite attempt start/finish spans, fencing conflict evidence, and sanitized provider/model/token/cost/latency measurements. Tests cover retry success/exhaustion, interrupted non-replay-safe work, expired-lease takeover with a new fencing token, model cost evidence and retry-policy identity. Provider HTTP status classification tests are also included.

PR #193 is open for M8.3. Current implementation includes finite host-owned retry policies, durable attempt journaling, fencing conflict evidence, sanitized model usage/cost/latency, and restart-safe replay decisions. CI has passed Python Quality and Windows acceptance on the previous candidate; the exact current head is undergoing final verification. Fix any remaining review/CI findings, merge only after all exact-head checks pass, then start M8.4 comparative product acceptance. Do not start M9.

## Autonomous execution rules

Codex may autonomously implement, test, repair, document and create/update Draft PRs within the approved scope. 小G must review the actual diff and final tested SHA, distinguish reported tests from independently rerun evidence, and classify findings as blockers, non-blocking suggestions or P2 debt.

Stop and escalate only for P0 security/data risks, destructive actions, material architecture/scope changes, required unavailable credentials/spending, or unsafe branch/migration conditions. Routine failures should be diagnosed and repaired without asking Jon to relay each step.
