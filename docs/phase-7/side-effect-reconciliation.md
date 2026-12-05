# Phase 7.5.3.4 · Side-effect reconciliation

## Scope of this slice

This slice adds deterministic, side-effect-free recovery decisions. It does not
apply patches, spawn validation commands, or write journal records itself. The
host must use the current CodingRunExecutionContext to persist every operation
and run transition through lease-fenced store methods.

## Patch application recovery

Before applying a patch, persist an operation intent that binds the approved
target path, expected pre-image SHA-256 (or null for a new file), and
replacement SHA-256. Persist STARTED before entering the filesystem mutation.

After interruption, read the target without modifying it and compare its
observed SHA-256 with the persisted evidence:

| Observation | Decision | Recovery behavior |
|---|---|---|
| Observed hash equals replacement hash | APPLIED | Complete the interrupted operation with observed evidence |
| Observed hash equals expected hash (including missing/missing for a create) | NOT_APPLIED | A new operation attempt may be created under the current lease |
| Any other hash or existence state | CONFLICT | Transition the run to NEEDS_REVIEW; never overwrite automatically |

The reconciliation helper only classifies evidence. A later integration must
perform target resolution and hashing under a host-controlled mutation gate.
The current ScopedPatchApplier process-local lock is not a cross-process fence
and must not be treated as one.

## Validation process recovery

A validation operation must be persisted as STARTED before process spawn and
must store a terminal result after process exit. If a worker disappears while
the operation is STARTED, its outcome is unknown.

Automatic retry is permitted only when both conditions hold:

1. The host-owned validation profile explicitly declares retry-safe semantics.
2. The host proves the prior process (including its process group) is quiesced.

A lease takeover alone is not proof that the old subprocess stopped. If either
condition is absent, transition the operation to UNKNOWN and the run to
NEEDS_REVIEW. A permitted retry creates a new operation ID/sequence; it never
resets the interrupted journal entry.

## Guarantees and non-guarantees

- Hash comparison is evidence-based and fail-closed.
- The helpers are pure decision functions and perform no I/O.
- Durable state changes must use lease-fenced writes.
- No exactly-once side-effect guarantee is made.
- Crash-safe file mutation still requires a cross-process mutation gate and
  process-level crash/takeover tests, which remain part of Phase 7.5.3.5.
