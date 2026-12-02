# Phase 7.4 · Validation Profiles and Result Capture

**Status:** Initial implementation slice — branch `feat/phase-7-4-validation-runner`.

## Scope

This slice introduces a host-owned registry of named validation profiles and a runner that accepts only a profile name. The model cannot provide an executable, argument list, working directory, environment variable, timeout, or output limit at invocation time.

## Safety contract

- The selected profile must exist in the host registry, be permitted by the coding proposal, and be explicitly present in the plan approval.
- Approval is revalidated against plan ID, version, and fingerprint before every run.
- Commands are passed as an argument tuple to `subprocess.Popen` with `shell=False`; stdin is disabled.
- The working directory is the canonical repository workspace root.
- The child environment is constructed from a small OS-required variable set plus host-authored profile variables; the caller's arbitrary environment is not inherited.
- Per-profile timeout/output limits are capped again by host-wide policy.
- stdout and stderr are drained concurrently while retaining only bounded bytes; truncation is explicitly reported.
- Timeout terminates the process group on POSIX and terminates the direct process on Windows. Strong Windows descendant-tree containment requires a future Job Object implementation.
- Process output is untrusted data. It is returned as evidence and is never interpreted as instructions.
- No shell, arbitrary command, network, Git mutation, commit, or push capability is exposed.

## API sketch

```python
profile = ValidationProfile(
    name="pytest",
    executable=sys.executable,
    args=("-m", "pytest"),
    timeout_seconds=120,
    max_output_bytes=64 * 1024,
)
policy = ValidationPolicy(profiles=(profile,))
runner = ValidationRunner(workspace, policy)
result = runner.run("pytest", proposal=proposal, approval=approval)
```

The host is responsible for selecting trusted executable paths and fixed arguments. Profiles should normally use an environment or virtual-environment interpreter path controlled by the host rather than relying on an ambient PATH lookup.

## Verification

```powershell
python -m pytest tests/test_validation.py
python -m ruff check agent_python/src/agent_engineering/validation.py tests/test_validation.py
python -m pytest
python -m ruff check .
```

The initial slice intentionally does not persist validation results to the durable task store or add automatic validation orchestration; those belong in the end-to-end integration slice after this boundary is reviewed.
