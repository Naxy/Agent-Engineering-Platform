"""Deterministic tests for the bounded M8.4 comparison harness."""

import importlib.util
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


def test_live_comparison_requires_both_prices_when_one_is_supplied(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "m8_real_repository_comparison.py",
            "--env-file", str(tmp_path / ".env"),
            "--output", str(tmp_path / "comparison"),
            "--input-price-usd-per-million", "1.0",
        ],
    )
    with pytest.raises(SystemExit):
        COMPARISON.main()
