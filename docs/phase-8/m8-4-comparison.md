# M8.4 — Comparative Product Acceptance

Status: active under [Issue #194](https://github.com/Naxy/Agent-Engineering-Platform/issues/194).
Parent: [Issue #185 — V1.2 Multi-Agent Engineering](https://github.com/Naxy/Agent-Engineering-Platform/issues/185).

## Goal

Demonstrate that the integrated Multi-Agent engineering product improves delivery quality, review quality or recovery over a Single-Agent baseline on at least two representative real repository tasks. The two arms must use the same immutable base SHA, goal, model identity, host permissions, approved file scope and validation oracle.

This is a product acceptance gate, not a count of Agent roles or successful workflow runs.

## Existing live evidence — incomplete

Historical evidence and artifacts are preserved in Draft [PR #186](https://github.com/Naxy/Agent-Engineering-Platform/pull/186). The recorded run contains 15 completed provider requests and one request that started but did not complete. The partial outcomes were:

- Single-Agent arm: both tasks failed the required validation after the bounded repair attempt.
- Multi-Agent arm: one task reached Reviewer `needs_rework`; the other reached Reviewer `ready` and produced an approved Coding Agent plan, but patch generation was interrupted.
- Pricing was not configured; USD cost is unknown. Do not infer or fill in a zero cost.
- The two tasks therefore do not satisfy the required completed Single-Agent/Multi-Agent comparison.

Jon explicitly stopped further live model calls because of quota. This remains a hard boundary. Continue all offline preparation and deterministic verification; do not resume live provider requests while that stop remains in effect.

## Work in this slice

1. Port Workflow role-result contracts, Planner/Engineer/Reviewer orchestration and Reviewer-to-Coding-Agent intake from historical PR #186 onto current main. Do not copy its superseded M8.1–M8.3 implementation; use current `RoleResultContract`, `RoleRetryPolicy` and fencing/evidence APIs.
2. Keep all role instructions and contracts host-owned. Structured outputs are validated before DAG commit. Reviewer handoff must be terminal, successful, conflict-free and explicitly `ready`.
3. Coding Agent intake stores workflow provenance as untrusted repository context. It must not grant write scopes, bypass explicit approval, alter validation profiles or invoke arbitrary shell.
4. Enable bounded retry only for tool-free engineering roles. Tool-enabled roles are not marked replay-safe, to avoid repeating side effects after provider failures.
5. Harden the real-repository comparison harness: immutable base SHA, isolated clones, same goal/model/permissions/validation per arm, bounded per-arm request counts, exact changed-path oracle, complete result persistence and interruption-safe reporting.
6. Record provider-reported input/output tokens, per-call latency, total latency and USD cost when both token prices are explicitly supplied. If price or usage is missing, cost remains null/unknown. The harness must never invent prices.
7. Run deterministic provider tests and the Windows/Chrome product journey without external model calls. Verify that credentials are not inherited by generated-code subprocesses.

## Comparison protocol

For each task, record:

- task ID, goal, immutable base SHA and repository identity;
- model/provider identity, prompt/version, host role assignments and allowed tools;
- approved write paths, patch/repair limit and validation command/oracle;
- Single-Agent and Multi-Agent status, changed paths, validation exit codes and test results;
- retry/takeover path, Reviewer disposition, human Coding Agent approval and final result;
- request count, input/output tokens, per-call and end-to-end latency, USD cost or explicit unknown;
- unresolved risks and artifact hashes.

Both arms run in separate disposable clones. No original checkout or production repository is modified. A Multi-Agent result is not considered successful merely because Reviewer says ready; the Coding Agent must apply the approved bounded patch and pass the same validation oracle.

## Exit criteria

- Two representative real-repository tasks have complete Single-Agent and Multi-Agent arms.
- Same model, input, permissions, write scope and validation baseline are evidenced for each pair.
- At least one measurable quality or recovery benefit is demonstrated without hiding failures or cost.
- All required browser/product journeys pass on the exact candidate build.
- Final code review, cost/latency report, unresolved-risk list and M8 exit report are complete.

Until the live quota stop is explicitly lifted, M8.4 remains partially prepared and M8 is not complete. M9–M11 must not start.
