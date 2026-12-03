# Phase 7.5.2 · LLM-backed Coding Patch Generator

**Status:** Initial provider-backed implementation submitted for review.

## Purpose

Replace the deterministic fake patch generator used by the 7.5.1 orchestration tests with a concrete adapter backed by the existing `LLMProvider` contract. The adapter generates candidate full-file replacements only. It does not approve, preview, apply, validate, or persist changes.

## Contract

`LLMCodingPatchGenerator.generate(task, approved_paths, file_contents)`:

1. Requires an immutable tuple of unique approved paths.
2. Requires snapshot keys to match the approved path set exactly. No additional repository context is accepted.
3. Sends task metadata and the bounded snapshots to the configured `LLMProvider`; repository and task data are explicitly labelled untrusted.
4. Calls the provider with `tools=()` and rejects tool-call responses.
5. Accepts only strict JSON with exactly one top-level key, `patches`.
6. Accepts only patch objects with exactly `path` and `replacement_content`.
7. Rejects duplicate paths, unapproved paths, malformed values, NUL characters, excessive response size, excessive patch count, and oversized replacement payloads.
8. Binds each `FilePatch.expected_content` from the host-provided immutable snapshot. The model cannot choose or weaken the expected prior content.

An empty patch array is valid when the task requires no file changes.

## Security boundary

The adapter has no workspace, filesystem, subprocess, network-tool, Git, approval-store, patch-applier, or validation-runner dependency. It can only return candidate `FilePatch` objects for the existing orchestrator. All actual writes remain subject to explicit `PlanApproval`, task-level approved paths, stale-content checks, and `ScopedPatchApplier`.

The model response is untrusted even when it is syntactically valid JSON. The adapter validates structure and bounds; the orchestrator and patch applier remain responsible for authorization and mutation safety.

## Configuration

`CodingPatchGenerationPolicy` is host-owned and defaults to:

- Maximum provider response: 512,000 characters.
- Maximum patches per task: 20.
- Maximum replacement per file: 256 KiB.
- Maximum aggregate replacement payload: 1 MiB.

These limits are independent of, and do not replace, the stricter workspace and patch-applier limits.

## Verification

The new unit tests cover normal generation, expected-content binding, empty output, malformed and duplicate-key JSON, tool-call rejection, scope escape, duplicate paths, snapshot mismatch, and output bounds. Tests have been added but have not been executed in this change environment. GitHub Actions are not being triggered during the current quota pause.

## Out of scope

- Provider-specific structured-output APIs or automatic repair/retry.
- Streaming generation.
- Multi-turn autonomous editing.
- Filesystem reads or writes inside the generator.
- Validation, rollback, durable recovery, or Git operations.
