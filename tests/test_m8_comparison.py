"""Deterministic tests for the bounded M8.4 comparison harness."""

import hashlib
import hashlib
import importlib.util
import json
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "m8_real_repository_comparison.py"
SPEC = importlib.util.spec_from_file_location("m8_real_repository_comparison", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
COMPARISON = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COMPARISON)


class _Provider:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0

    def complete(self, messages, tools=()):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


def test_provider_identity_uses_endpoint_host_without_credentials():
    provider = SimpleNamespace(
        base_url="https://user:secret@api.example.invalid/v1",
        model="test-model",
    )
    assert COMPARISON.provider_identity(provider) == "api.example.invalid"


def test_metered_provider_enforces_request_limit_and_estimates_cost():
    provider = _Provider(
        SimpleNamespace(usage=SimpleNamespace(input_tokens=100, output_tokens=50))
    )
    meter = COMPARISON.MeteredProvider(
        provider,
        1,
        input_price_usd_per_million=Decimal("2"),
        output_price_usd_per_million=Decimal("4"),
    )

    meter.complete((), ())

    with pytest.raises(RuntimeError, match="request limit"):
        meter.complete((), ())

    summary = meter.summary()
    assert provider.calls == 1
    assert summary["requests"] == 1
    assert summary["input_tokens"] == 100
    assert summary["output_tokens"] == 50
    assert summary["cost_usd"] == "0.0004"
    assert summary["pricing_configured"] is True


def test_metered_provider_keeps_cost_unknown_without_usage_or_price():
    provider = _Provider(SimpleNamespace(usage=None))
    meter = COMPARISON.MeteredProvider(provider, 2)
    meter.complete((), ())
    summary = meter.summary()

    assert summary["requests"] == 1
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] is None
    assert summary["cost_usd"] is None
    assert summary["pricing_configured"] is False


def test_metered_provider_records_failed_request_without_inventing_usage():
    provider = _Provider(error=TimeoutError("provider timeout"))
    meter = COMPARISON.MeteredProvider(provider, 2)

    with pytest.raises(TimeoutError):
        meter.complete((), ())

    summary = meter.summary()
    assert summary["requests"] == 1
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] is None
    assert summary["cost_usd"] is None
    assert summary["calls"][0]["status"] == "TimeoutError"


class _SequenceProvider:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)

    def complete(self, messages, tools=()):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def test_metered_provider_retains_known_usage_for_interrupted_arm():
    provider = _SequenceProvider([
        SimpleNamespace(usage=SimpleNamespace(input_tokens=100, output_tokens=50)),
        TimeoutError("interrupted provider call"),
    ])
    meter = COMPARISON.MeteredProvider(
        provider,
        2,
        input_price_usd_per_million=Decimal("2"),
        output_price_usd_per_million=Decimal("4"),
    )
    meter.complete((), ())
    with pytest.raises(TimeoutError):
        meter.complete((), ())

    summary = meter.summary()
    assert summary["usage_complete"] is False
    assert summary["input_tokens"] is None
    assert summary["output_tokens"] is None
    assert summary["known_input_tokens"] == 100
    assert summary["known_output_tokens"] == 50
    assert summary["cost_usd"] is None
    assert summary["known_cost_usd"] == "0.0004"


def test_comparison_change_detection_includes_staged_and_untracked_files(tmp_path):
    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "init", str(repository)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.name", "M8 Test"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "m8@example.invalid"],
        check=True, capture_output=True,
    )
    tracked = repository / "tracked.py"
    tracked.write_text("value = 1\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repository), "add", "tracked.py"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", "base"],
        check=True, capture_output=True,
    )
    tracked.write_text("value = 2\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repository), "add", "tracked.py"],
        check=True, capture_output=True,
    )
    (repository / "new.py").write_text("value = 3\n", encoding="utf-8")

    assert COMPARISON.changed_paths(repository) == ["new.py", "tracked.py"]


def test_comparison_permission_profile_records_host_boundaries():
    task = COMPARISON.TASKS[0]
    profile = COMPARISON.permission_profile(task)

    assert profile["workflow_role_tools"] == []
    assert profile["coding_write_paths"] == list(task["paths"])
    assert profile["arbitrary_shell"] is False
    assert profile["max_repair_attempts"] == 1
    assert len(profile["validation_oracle_sha256"]) == 64


def test_comparison_tasks_use_two_files_and_independent_validation_oracles():
    assert [task["id"] for task in COMPARISON.TASKS] == [
        "summary-markers", "strict-tool-json",
    ]
    for task in COMPARISON.TASKS:
        assert len(task["paths"]) == 2
        assert len(set(task["paths"])) == 2
        assert "assert " in task["oracle"]
        code = COMPARISON.validation_code(task, tests=True)
        assert task["oracle"] in code
        assert task["paths"][1] in code
        assert "pytest.main" in code


def _create_arm_repository(tmp_path, task):
    arm_dir = tmp_path / "arm"
    repository = arm_dir / "repository"
    repository.mkdir(parents=True)
    for path in task["paths"]:
        target = repository / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("base source for M8 resume test\\n", encoding="utf-8")
    subprocess.run(["git", "init", str(repository)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.name", "M8 Resume Test"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "m8-resume@example.invalid"],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "add", "-A"], check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", "base"],
        check=True, capture_output=True,
    )
    return arm_dir, repository, COMPARISON.git(repository, "rev-parse", "HEAD")


def _write_resume_result(arm_dir, repository, task, sha, *, call_status="returned"):
    goal = COMPARISON.build_goal(task, repository, sha)
    result = {
        "status": "succeeded" if call_status == "returned" else "failed",
        "task_id": task["id"],
        "base_sha": sha,
        "goal_sha256": hashlib.sha256(goal.encode("utf-8")).hexdigest(),
        "model": "test-model",
        "provider": "test-provider",
        "permission_profile": COMPARISON.permission_profile(task),
        "checks": {"validation_passed": call_status == "returned"},
        "usage": {
            "calls": [{"status": call_status, "input_tokens": 10, "output_tokens": 5}],
        },
    }
    (arm_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")


def test_resume_loader_reuses_completed_arm_without_repeating_provider_calls(tmp_path):
    task = COMPARISON.TASKS[0]
    arm_dir, repository, sha = _create_arm_repository(tmp_path, task)
    _write_resume_result(arm_dir, repository, task, sha)

    result = COMPARISON.load_existing_arm_result(
        arm_dir, task, sha, "test-model", "test-provider",
    )

    assert result["status"] == "succeeded"
    assert "reused" in result["resume_disposition"]


def test_resume_loader_marks_started_request_interrupted_without_retry(tmp_path):
    task = COMPARISON.TASKS[0]
    arm_dir, repository, sha = _create_arm_repository(tmp_path, task)
    _write_resume_result(arm_dir, repository, task, sha, call_status="started")

    result = COMPARISON.load_existing_arm_result(
        arm_dir, task, sha, "test-model", "test-provider",
    )

    assert result["status"] == "interrupted"
    assert result["original_status"] == "failed"
    assert "not automatically retried" in result["resume_disposition"]


def test_resume_loader_rejects_model_mismatch(tmp_path):
    task = COMPARISON.TASKS[0]
    arm_dir, repository, sha = _create_arm_repository(tmp_path, task)
    _write_resume_result(arm_dir, repository, task, sha)

    with pytest.raises(ValueError, match="model"):
        COMPARISON.load_existing_arm_result(
            arm_dir, task, sha, "different-model", "test-provider",
        )


def test_resume_loader_marks_arm_without_result_artifact_interrupted(tmp_path):
    task = COMPARISON.TASKS[0]
    arm_dir = tmp_path / "arm"
    arm_dir.mkdir()

    result = COMPARISON.load_existing_arm_result(
        arm_dir, task, "a" * 40, "test-model", "test-provider",
    )

    assert result["status"] == "interrupted"
    assert "result.json is missing" in result["resume_disposition"]


def test_live_comparison_requires_explicit_provider_call_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "m8_real_repository_comparison.py",
            "--env-file", str(tmp_path / ".env"),
            "--output", str(tmp_path / "comparison"),
        ],
    )
    with pytest.raises(SystemExit):
        COMPARISON.main()


def test_live_comparison_requires_both_prices_when_one_is_supplied(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "m8_real_repository_comparison.py",
            "--env-file", str(tmp_path / ".env"),
            "--output", str(tmp_path / "comparison"),
            "--allow-live-provider-calls",
            "--input-price-usd-per-million", "1.0",
        ],
    )
    with pytest.raises(SystemExit):
        COMPARISON.main()
