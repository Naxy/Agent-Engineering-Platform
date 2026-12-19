# M8.1 — Host-owned Structured Role Result Contracts

## Problem

The existing Multi-Agent coordinator commits each role's non-empty text as a task result. DAG dependencies can then release downstream roles, but downstream consumers receive an unversioned string. A role may return malformed, incomplete or unexpected content while still being marked completed.

## Design

The trusted host optionally configures `role_contracts` when constructing `MultiAgentCoordinator`. Each role maps to an immutable `RoleResultContract` with a stable name/version, a tuple of field declarations, strict additional-field behavior by default and a byte limit no larger than the existing 16 KiB result cap.

Supported top-level field types are string, integer, number, boolean, object and array. Required fields are enforced; optional fields may be omitted. Duplicate JSON keys, non-finite numbers, invalid JSON, non-object roots, undeclared fields and type mismatches are rejected. Valid objects are canonicalized to compact, key-sorted JSON before being returned to the existing task engine.

For `ModelRoleAgent`, the host contract is included in the system instruction. Custom host agents may return structured JSON directly; the same host validator is applied regardless of role implementation.

## Persistence and recovery

The contract definitions for roles used by a plan are included in the immutable registration payload stored alongside the TaskPlan and role assignments. This payload already participates in the execution ID. A host reopening an execution must present the same configured contracts; mismatch raises `TaskPlanConflict` before role execution. A changed contract yields a different execution ID.

When no contract is configured, the registration payload remains in its legacy shape and role outputs continue to use the existing unstructured text path. This preserves old execution IDs and recovery behavior for existing runs.

## Trust boundary

The JSON Host adapter accepts only a plan and task-to-role assignments. It does not accept role contracts, role instructions, provider configuration or execution state from the caller. Contracts are host code/configuration and must be selected from the same trusted role registry as the role implementation.

## Acceptance

- Valid structured result is canonicalized, committed and available to a dependent role.
- Missing required fields, wrong types, duplicate keys, unknown fields, NaN/Infinity, malformed JSON and non-object results fail the role before result commit; dependent DAG tasks remain blocked.
- The persisted registration contains the exact contract and binds it to the execution ID.
- Restart with the same contract reuses committed work; restart with a changed contract is rejected before any role is called.
- ModelRoleAgent receives the contract instruction while remaining tool-free.
- JSON callers cannot inject or override contracts.
- Existing unstructured roles and registrations without contracts continue to work.

## Non-goals

Nested JSON Schema, semantic truth checking, cross-role conflict resolution, Planner/Engineer/Reviewer orchestration, automatic retries/takeover policy and UI redesign are later M8 increments.
