# Phase 7.4 · Validation Profiles and Result Capture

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
- Timeout attempts process-group termination on POSIX and terminates the direct process on Windows. If a descendant holds an output pipe open after the direct process exits, the runner raises after a bounded drain period. Windows descendant-tree containment requires a host supervisor.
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

## Durable execution and recovery

Worker handlers call `await run_validation_durably(context, runner, "pytest", operation_id=...)` for a run in `VALIDATING`. The executor uses the persisted proposal and approval and journals `INTENT` and `STARTED` before dispatching the runner. The worker can continue renewing its lease while the subprocess runs. The executor persists pass, failure, or timeout with exit code, elapsed time, and bounded output. A repeated call with the same ID and profile configuration returns the persisted result. Standard output and error are capped at 65,536 characters per stream in the journal, with truncation flags. Treat the stored output as untrusted and potentially sensitive.

After takeover, call `reconcile_interrupted_validation` under the new lease. An `INTENT` operation can be retired because launch requires `STARTED`. For `STARTED` and `UNKNOWN`, the profile must explicitly set `retry_safe=True`, its configuration must still match the journal, and the host must pass `prior_process_quiesced=True` based on evidence that the prior worker can no longer launch the check and its subprocess tree has stopped. A takeover, timeout, or direct-child PID check alone is insufficient evidence.

When evidence is missing, recovery puts the run in `NEEDS_REVIEW` and the operation in `UNKNOWN`. With sufficient evidence, recovery closes the earlier record as `FAILED` with a retry disposition. The handler can then start a fresh operation ID and sequence when the run is in `VALIDATING`. The executor and recovery APIs leave overall run completion to the handler.

## Verification

```powershell
python -m pytest tests/test_validation.py tests/test_coding_run_validation_executor.py
python -m pytest
python -m ruff check .
```

[Phase 10.1 验证命令隔离](../phase-10/validation-isolation.md) 说明如何为需要隔离的验证配置启用 Docker 后端。
