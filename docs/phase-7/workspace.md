# Phase 7.1 · Repository Workspace

**Status:** Completed — merged in PR #70 (2026-12-02)

## Scope

This slice establishes a local, host-created repository boundary and three read-only tools:

- list_repository_files
- read_repository_file
- search_repository

It deliberately adds no file mutation, subprocess execution, network access, or arbitrary shell capability.

## Security behavior

- Canonicalize and validate the workspace root at construction.
- Accept repository-relative POSIX paths only; reject absolute paths, Windows drive paths, backslashes, and traversal.
- Resolve every requested path beneath the canonical root and reject symbolic links.
- Deny VCS metadata, common generated directories, environment files, private-key formats, and common credential filenames by default.
- Bound file size, listing traversal, result count, query length, and returned snippets.
- Read UTF-8 text only; reject binary and invalid UTF-8 content.
- Return repository text as untrusted data. It must never be interpreted as instructions or permission changes.
- Reuse the existing ToolRegistry allowlist rather than introducing a parallel tool mechanism.

## Deliberate deferrals

The architecture's Phase 7.1 checklist mentions Git status and diff inspection, but also explicitly prohibits process execution in this slice. To preserve the stricter safety boundary, Git status/diff are deferred until a dedicated, fixed-argument, non-shell Git adapter is designed and tested. They will not be implemented using a generic command runner.

File writes and validation commands remain later slices (7.3 and 7.4), after plan approval and host policy controls exist.

## Verification

The new tests cover path traversal, absolute paths, symlink escape, denied paths, binary/invalid UTF-8 files, file/list/search bounds, and ToolRegistry allowlist enforcement.

Run from the repository root:

~~~powershell
python -m pytest tests/test_repository_workspace.py
python -m ruff check agent_python/src/agent_engineering/repository_workspace.py tests/test_repository_workspace.py agent_python/src/agent_engineering/__init__.py
~~~

Full local verification passed before merge: python -m pytest — 374 passed in 11.50s; python -m ruff check . — All checks passed. GitHub Actions logs were unavailable (BlobNotFound); no Actions success is claimed.
