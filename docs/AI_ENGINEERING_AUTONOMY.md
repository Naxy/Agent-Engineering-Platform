# AI Engineering Autonomy & Handoff Protocol

**Status:** Active
**Last updated:** 2026-12-12
**Canonical startup:** [AGENT_HANDOFF.md](AGENT_HANDOFF.md)
**Current plan:** [ROADMAP_V2.md](ROADMAP_V2.md)

## 1. Operating principle

Jon sets product outcomes and chooses the single executor (Codex or 小G) based on available quota and environment. The selected executor owns the task end-to-end. Product delivery is the current priority; non-P0 engineering governance is paused.

## 2. Responsibilities

### Jon
- Defines product outcomes and priorities.
- Chooses the executor.
- Reviews key product milestones.
- Explicitly authorizes main merges, production deployment, destructive operations, material security/architecture changes and material spending.

### Selected executor (Codex or 小G)
- Reads the current handoff, charter, roadmap, governance and status before work.
- Inspects the actual repository and reuses existing capabilities.
- Implements the approved product slice, tests it, diagnoses and fixes routine failures, updates docs/status, and delivers evidence.
- Does not ask Jon to relay routine tasks or approve ordinary implementation details.
- Does not hand off routine work to the other agent.

## 3. Execution rules

1. One task has one primary executor.
2. Continue through implementation, tests, repair, documentation and delivery within the available tools/environment.
3. Routine test failures and lint findings are diagnosed and fixed autonomously.
4. Do not expand scope into generic IAM, multi-host scheduling, extra worker/fencing infrastructure or non-P0 governance.
5. Stop only for P0 risks, missing required authorization/credentials, unavailable execution environment, destructive operations or material scope/architecture decisions.
6. At a blocker, preserve work and report the exact limitation and shortest recovery path; never claim unexecuted tests or code as completed.
7. Remote GitHub Actions unavailable due to billing limits must be marked not run; do not misrepresent local verification.

## 4. Jon milestone checkpoints

Jon is interrupted only for:
- Key product milestone acceptance.
- Material product/architecture/security scope changes.
- P0 risk.
- Explicitly authorized operations such as main merge or production deployment.

No recurring confirmation for already agreed decisions.

## 5. Anti-drift checks

At task start, verify the task maps to a V1.0 capability and a real user scenario. At each product milestone and about every 20 conversation turns, check product progress, scope creep, unnecessary handoffs and compliance with stop conditions. The executor must self-correct deviations without waiting for Jon.
