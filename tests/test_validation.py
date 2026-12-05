from __future__ import annotations

import sys
import time
from dataclasses import replace

import pytest

from agent_engineering.coding_plan import (
    CodingPlanProposal,
    CodingTaskRequest,
    InMemoryPlanApprovalStore,
    PlanApprovalService,
)
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.task_planning import Task, TaskPlan
from agent_engineering.validation import (
    ValidationError,
    ValidationPolicy,
    ValidationProfile,
    ValidationRunner,
)


def make_runner(tmp_path, *, args, timeout=2, output_limit=1024, profile_name="pytest"):
    root = tmp_path / "repo"
    root.mkdir()
    workspace = LocalRepositoryWorkspace(root)
    proposal = CodingPlanProposal(
        request=CodingTaskRequest("repo-1", "Run validation"),
        plan=TaskPlan(
            plan_id="plan-1",
            goal="Run validation",
            tasks=(
                Task(
                    "validate", "Validate", "Run configured checks",
                    acceptance_criteria=("Validation result is captured",),
                ),
            ),
        ),
        write_scopes=(),
        permitted_validation_profiles=("pytest", "ruff"),
    )
    approval = PlanApprovalService(InMemoryPlanApprovalStore()).approve(
        proposal,
        approved_by="owner",
        approved_validation_profiles=(profile_name,),
    )
    profile = ValidationProfile(
        name=profile_name,
        executable=sys.executable,
        args=args,
        timeout_seconds=timeout,
        max_output_bytes=output_limit,
    )
    policy = ValidationPolicy((profile,), max_timeout_seconds=3, max_output_bytes=2048)
    return root, proposal, approval, ValidationRunner(workspace, policy)


def test_runs_registered_profile_and_captures_success(tmp_path):
    _, proposal, approval, runner = make_runner(
        tmp_path,
        args=(
            "-c",
            "print('tests passed'); print('warning', file=__import__('sys').stderr)",
        )
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.status == "passed"
    assert result.exit_code == 0
    assert "tests passed" in result.stdout
    assert "warning" in result.stderr
    assert result.duration_seconds >= 0
    assert result.command[0] == sys.executable


def test_nonzero_exit_is_a_failed_result_not_an_exception(tmp_path):
    _, proposal, approval, runner = make_runner(tmp_path, args=("-c", "raise SystemExit(7)"))
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.status == "failed"
    assert result.exit_code == 7


def test_timeout_terminates_process_and_returns_timed_out(tmp_path):
    _, proposal, approval, runner = make_runner(
        tmp_path, args=("-c", "import time; time.sleep(10)"), timeout=0.1
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.status == "timed_out"
    assert result.duration_seconds < 5


def test_inherited_output_pipe_cannot_block_runner_indefinitely(tmp_path):
    code = (
        "import subprocess, sys;"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'],"
        " stdout=sys.stdout, stderr=sys.stderr)"
    )
    _, proposal, approval, runner = make_runner(tmp_path, args=("-c", code))
    started = time.monotonic()
    with pytest.raises(ValidationError, match="output pipe is still held"):
        runner.run("pytest", proposal=proposal, approval=approval)
    assert time.monotonic() - started < 5


def test_stdout_and_stderr_are_bounded_and_truncation_is_reported(tmp_path):
    _, proposal, approval, runner = make_runner(
        tmp_path,
        args=(
            "-c",
            "import sys; print('x' * 10000); print('y' * 10000, file=sys.stderr)",
        ),
        output_limit=64,
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert len(result.stdout.encode("utf-8")) <= 64
    assert len(result.stderr.encode("utf-8")) <= 64
    assert result.stdout_truncated is True
    assert result.stderr_truncated is True


def test_unregistered_profile_is_rejected(tmp_path):
    _, proposal, approval, runner = make_runner(tmp_path, args=("-c", "pass"))
    with pytest.raises(ValidationError, match="not registered"):
        runner.run("arbitrary-shell", proposal=proposal, approval=approval)


def test_profile_must_be_permitted_by_proposal_and_approved(tmp_path):
    _, proposal, approval, runner = make_runner(tmp_path, args=("-c", "pass"))
    ruff_profile = ValidationProfile("ruff", sys.executable, args=("-c", "pass"))
    policy = ValidationPolicy(
        (*runner.policy.profiles, ruff_profile),
        max_timeout_seconds=runner.policy.max_timeout_seconds,
        max_output_bytes=runner.policy.max_output_bytes,
    )
    runner = ValidationRunner(runner.workspace, policy)
    restricted_proposal = replace(proposal, permitted_validation_profiles=("pytest",))
    ruff_approval = replace(
        approval,
        plan_fingerprint=restricted_proposal.fingerprint,
        approved_validation_profiles=("ruff",),
    )
    with pytest.raises(ValidationError, match="not permitted"):
        runner.run("ruff", proposal=restricted_proposal, approval=ruff_approval)

    altered_approval = replace(approval, approved_validation_profiles=())
    with pytest.raises(ValidationError, match="not been approved"):
        runner.run("pytest", proposal=proposal, approval=altered_approval)


def test_approval_must_match_exact_plan_fingerprint(tmp_path):
    _, proposal, approval, runner = make_runner(tmp_path, args=("-c", "pass"))
    altered = replace(proposal, plan=replace(proposal.plan, goal="changed"))
    with pytest.raises(ValidationError, match="fingerprint"):
        runner.run("pytest", proposal=altered, approval=approval)


def test_command_arguments_are_host_fixed_and_shell_metacharacters_are_literal(tmp_path):
    marker = tmp_path / "should-not-exist"
    code = "import sys; print(sys.argv[1])"
    _, proposal, approval, runner = make_runner(
        tmp_path, args=("-c", code, f"; touch {marker}")
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.status == "passed"
    assert f"; touch {marker}" in result.stdout
    assert not marker.exists()


def test_profile_environment_is_host_configured_and_inherited_secrets_are_absent(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-leak")
    root, proposal, approval, _ = make_runner(
        tmp_path,
        args=(
            "-c",
            "import os; print(os.getenv('HOST_FLAG')); print(os.getenv('UNRELATED_SECRET'))",
        )
    )
    profile = ValidationProfile(
        "pytest", sys.executable,
        (
            "-c",
            "import os; print(os.getenv('HOST_FLAG')); print(os.getenv('UNRELATED_SECRET'))",
        ),
        environment=(("HOST_FLAG", "configured"),),
    )
    runner = ValidationRunner(
        LocalRepositoryWorkspace(root), ValidationPolicy((profile,))
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.stdout.splitlines() == ["configured", "None"]


def test_profile_policy_rejects_duplicate_names_and_invalid_limits():
    profile = ValidationProfile("pytest", sys.executable)
    with pytest.raises(ValueError, match="unique"):
        ValidationPolicy((profile, profile))
    with pytest.raises(ValueError, match="timeout"):
        ValidationProfile("bad", sys.executable, timeout_seconds=0)
    with pytest.raises(ValueError, match="absolute"):
        ValidationProfile("bad", "python")
    with pytest.raises(ValueError, match="max_output_bytes"):
        ValidationProfile("bad", sys.executable, max_output_bytes=0)


def test_missing_executable_returns_structured_failure(tmp_path):
    _, proposal, approval, _ = make_runner(tmp_path, args=("-c", "pass"))
    profile = ValidationProfile("pytest", str(tmp_path / "missing-executable"))
    runner = ValidationRunner(
        LocalRepositoryWorkspace(tmp_path / "repo"), ValidationPolicy((profile,))
    )
    result = runner.run("pytest", proposal=proposal, approval=approval)
    assert result.status == "failed"
    assert result.exit_code is None
    assert "could not start" in result.stdout
