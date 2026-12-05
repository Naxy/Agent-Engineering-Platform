# Phase 7.5.3.4.1 · Durable patch execution

This slice connects the operation journal to the approved file-patch boundary.

## Execution protocol

1. Load the durable run and require EXECUTING status plus exact persisted proposal/approval snapshots.
2. Run the non-mutating patch preview. This validates path, approval, expected content, and computes pre-image/replacement SHA-256 evidence.
3. Persist a version-zero PATCH_APPLICATION intent under the current worker fencing lease.
4. Persist STARTED with the immutable intent evidence before calling the file applier.
5. Apply the patch using the existing scoped, atomic replacement implementation.
6. Persist SUCCEEDED with the observed patch result under the current fencing lease.

The STARTED operation record temporarily stores its pre-execution evidence in result_json under the `intent` key. The terminal transition replaces this payload with the terminal result. This preserves the current record schema while ensuring that a process crash after the file replacement leaves enough durable evidence to reconcile.

## Failure and recovery

If execution raises after STARTED, the executor attempts to persist UNKNOWN with the intent and error details. If lease ownership was lost, that fenced write fails and the record remains STARTED. Both states are recoverable.

The recovery coordinator requires the host to obtain the target's observed SHA-256 using a symlink-safe workspace read, then calls `reconcile_interrupted_patch`:

- Replacement hash matches: persist SUCCEEDED as recovered.
- Expected pre-image matches (including missing/missing for a create): leave the operation UNKNOWN and return RETRY_AS_NEW_OPERATION. The next attempt must use a new operation ID and sequence.
- Neither matches: leave the operation UNKNOWN and move an EXECUTING run to NEEDS_REVIEW.

The recovery coordinator does not read or mutate files itself. The caller must use a trusted workspace resolver; never derive a filesystem path from untrusted journal text and open it without the workspace's path/symlink policy.

## Guarantees and limitations

- Intent and STARTED are persisted before the file mutation.
- Every durable mutation is lease-fenced and version-checked.
- Atomic replacement remains the file mutation primitive.
- The process-local patch-applier lock is not a cross-process mutation gate.
- A crash can leave STARTED/UNKNOWN; recovery is evidence-based and fail-closed.
- This slice does not yet implement a safe cross-process workspace read/mutation gate or validation subprocess supervision. Those remain subsequent integration and crash-test work.
