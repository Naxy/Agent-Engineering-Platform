# M8.4 — Comparative Product Acceptance

Status: active under [Issue #194](https://github.com/Naxy/Agent-Engineering-Platform/issues/194).
Parent: [Issue #185 — V1.2 Multi-Agent Engineering](https://github.com/Naxy/Agent-Engineering-Platform/issues/185).
Offline product integration: merged in [PR #195](https://github.com/Naxy/Agent-Engineering-Platform/pull/195), main baseline `a409a19`.
Current offline hardening branch: `codex/m8-4-resume-safe-harness` (based on main `6aec9e9`).

## Goal

Demonstrate that the integrated Multi-Agent engineering product improves delivery quality, review quality or recovery over a Single-Agent baseline on at least two representative real repository tasks. The two arms must use the same immutable base SHA, goal, model identity, host permissions, approved file scope and validation oracle.

This is a product acceptance gate, not a count of Agent roles or successful workflow runs.

## Existing live evidence — incomplete

Historical evidence and artifacts are preserved in closed Draft [PR #186](https://github.com/Naxy/Agent-Engineering-Platform/pull/186). The recorded run contains 15 completed provider requests and one request that started but did not complete. The partial outcomes were:

- Single-Agent arm: both tasks failed the required validation after the bounded repair attempt.
- Multi-Agent arm: one task reached Reviewer `needs_rework`; the other reached Reviewer `ready` and produced an approved Coding Agent plan, but patch generation was interrupted.
- Pricing was not configured; USD cost is unknown. Do not infer or fill in a zero cost.
- The two tasks therefore do not satisfy the required completed Single-Agent/Multi-Agent comparison.

Jon explicitly stopped further live model calls because of quota. This remains a hard boundary. Continue all offline preparation and deterministic verification; do not resume live provider requests while that stop remains in effect.

## M8.4 offline product integration — PR #195

PR #195 merged the Workflow role contract and Planner/Engineer/Reviewer experience, terminal Reviewer → Coding Agent handoff, workflow/run UI and isolated two-task comparison harness onto current M8.3 main. It passed exact-head Python Quality (1037 passed / 15 skipped, Ruff clean), Spring Host Quality and Windows Coding Agent Acceptance.

Important boundaries:
- Role contracts are host-derived from the saved workflow version and validated before DAG commit.
- Transient retries are enabled only for tool-free engineering roles; provider errors are mapped into the host-owned retry policy.
- Coding handoff provenance is stored as untrusted context and does not grant write scopes or bypass M7 approval/validation.
- Comparison arms use separate disposable clones, the same base SHA, goal, model, write paths and validation oracle.
- Per-arm request counts are bounded. Token prices are optional; cost remains null if prices or provider usage are unavailable.

## Current hardening slice

1. Preserve known per-call token and USD usage when another call is interrupted; report complete totals as null while exposing known partial totals separately.
2. Include staged, unstaged and untracked non-ignored files in changed-path checks so new files cannot evade the approved-path oracle.
3. Record explicit role tool scopes, Coding Agent write paths, approval mode, repair limit and a hash of the fixed validation oracle in each arm result.
4. Add deterministic offline tests for partial usage, interrupted calls, exact changed-path detection, permission evidence and resume decisions.
5. Resume only terminal arm artifacts that match the original base SHA, goal hash, model/provider and permission profile. Existing incomplete/started requests are marked interrupted and never automatically retried; missing artifacts are not silently rerun when the report already references them.
6. Live provider calls are disabled by default. The harness requires `--allow-live-provider-calls` explicitly, and `--resume` must match the original report's model, base SHA, task/arm selection, request limits and pricing.
7. Keep Windows/Chrome product journey and installed-package acceptance green.

## Comparison protocol

For each task, record:
- task ID, goal hash, immutable base SHA and repository identity;
- model/provider identity, host role assignments, tool scopes and permission profile;
- approved write paths, patch/repair limit and validation oracle hash;
- Single-Agent and Multi-Agent status, changed paths, validation exit codes and test results;
- retry/takeover path, Reviewer disposition, Coding Agent approval and final result;
- request count, known and complete input/output tokens, per-call and end-to-end latency, known and complete USD cost;
- unresolved risks and artifact hashes.

Both arms run in separate disposable clones. No original checkout or production repository is modified. A Multi-Agent result is not considered successful merely because Reviewer says ready; the Coding Agent must apply the approved bounded patch and pass the same validation oracle.

## Exit criteria

- Two representative real-repository tasks have complete Single-Agent and Multi-Agent arms.
- Same model, input, permissions, write scope and validation baseline are evidenced for each pair.
- At least one measurable quality or recovery benefit is demonstrated without hiding failures or cost.
- All required browser/product journeys pass on the exact candidate build.
- Final code review, cost/latency report, unresolved-risk list and M8 exit report are complete.

Until the live quota stop is explicitly lifted, M8.4 remains partially prepared and M8 is not complete. M9–M11 must not start.
