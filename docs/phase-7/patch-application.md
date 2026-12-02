# Phase 7.3 · Scoped Patch Application

**Status:** Implementation in progress — branch `feat/phase-7-3-scoped-patch-application`.

## Scope

This slice adds a host-controlled patch preview and file replacement primitive.
It is deliberately not a general filesystem write tool and does not parse or
execute arbitrary commands.

A patch is represented as a target path, the exact expected prior UTF-8 text
(or `None` for a new file), and the complete replacement text. Requiring the
expected content makes stale edits fail closed instead of silently overwriting
concurrent changes.

## Safety contract

- The proposal and approval must refer to the same plan ID, version, and
  fingerprint.
- The task must exist in the plan and the path must be explicitly approved for
  that task. Approval scopes are rechecked against the proposal at application
  time.
- Paths must be normalized repository-relative POSIX paths. Absolute paths,
  Windows paths, traversal, denied secret/VCS/generated names, and symlinks
  are rejected.
- The target parent directory must already exist within the workspace.
- Only UTF-8 text replacements are accepted; NUL bytes and oversized files are
  rejected.
- A bounded unified-diff preview is available without mutation. Existing content
  must match exactly before preview or apply. New-file creation requires the
  target not to exist.
- Writes use a temporary file in the target directory followed by
  `os.replace`, avoiding partially written target files.
- File count and cumulative written-byte budgets are enforced per applier
  instance.
- No directory creation, subprocess, shell, network, Git mutation, commit, or
  push capability is introduced.

The local applier assumes the host controls concurrent filesystem actors. It
does not claim distributed locking or protection from a hostile process racing
filesystem operations. The change budget is process-local and must be backed
by durable host orchestration before crash-recovery claims are made.

## Verification

Run from the repository root:

~~~powershell
python -m pytest tests/test_patch_application.py
python -m ruff check agent_python/src/agent_engineering/patch_application.py tests/test_patch_application.py
~~~

Full-suite verification is required before merge.
