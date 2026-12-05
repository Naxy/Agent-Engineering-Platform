# Phase 7.5.3.4.1 · Durable patch execution

This slice connects the operation journal to the approved file-patch boundary.

## Execution protocol

1. Acquire the workspace mutation lock. Load the durable run and require EXECUTING status plus exact persisted proposal/approval snapshots.
2. Run the non-mutating patch preview. This validates path, approval, expected content, and computes pre-image/replacement SHA-256 evidence.
3. Persist a version-zero PATCH_APPLICATION intent under the current worker fencing lease.
4. Persist STARTED with the immutable intent evidence before calling the file applier.
5. Apply the patch using the existing scoped, atomic replacement implementation.
6. Persist SUCCEEDED with the observed patch result under the current fencing lease.

The STARTED operation record temporarily stores its pre-execution evidence in result_json under the `intent` key. The terminal transition replaces this payload with the terminal result. This preserves the current record schema while ensuring that a process crash after the file replacement leaves enough durable evidence to reconcile.

## Failure and recovery

If execution raises after STARTED, the executor attempts to persist UNKNOWN with the intent and error details. If lease ownership was lost, that fenced write fails and the record remains STARTED. Both states are recoverable.

Call `reconcile_interrupted_patch_in_workspace` to read the journal-bound target through the applier's path policy and persist the recovery decision under the same workspace lock.
New journal entries bind the target to the canonical workspace root. For older entries, the host must still supply the original trusted workspace.

- Replacement hash matches: persist SUCCEEDED as recovered.
- Expected pre-image matches (including missing/missing for a create): leave the operation UNKNOWN and return RETRY_AS_NEW_OPERATION. The next attempt must use a new operation ID and sequence.
- Neither matches: leave the operation UNKNOWN and move an EXECUTING run to NEEDS_REVIEW.

The lower-level `reconcile_interrupted_patch` accepts an observed hash. Callers using that API must hold the workspace lock from safe path resolution through the fenced journal write.

## Workspace mutation lock

`ScopedPatchApplier.apply`, durable patch execution, and workspace-bound reconciliation share one OS lock per canonical workspace root. Durable execution holds it from before preview until the journal write finishes. Contention raises `WorkspaceMutationBusy` before any side effect or journal entry for that attempt. The caller can retry after the holder exits and must use the original expected content when revalidating a patch.

The lock uses `AEPMUTEX.LCK` in the workspace root on a local filesystem. Keep this reserved file in place for the lifetime of the workspace. The OS releases the lock when its descriptor closes or its process exits, including abrupt termination. All cooperating writers must use the same canonical workspace root. Editors, Git operations, external subprocesses, and other writers require host coordination. The lock is advisory and intended for a single host and local filesystem.

## Guarantees and limitations

- Intent and STARTED are persisted before the file mutation.
- Every durable mutation is lease-fenced and version-checked.
- Atomic replacement remains the file mutation primitive.
- A crash can leave STARTED/UNKNOWN; recovery is evidence-based and fail-closed.
- See [Validation Runner](validation-runner.md) for subprocess journaling and recovery.
