import threading

import pytest

from agent_engineering.runtime_control import (
    CancellationToken,
    RunCancelledError,
    RunControl,
    RunDeadline,
    RunDeadlineExceeded,
)


def test_cancellation_token_is_one_way_and_first_reason_wins() -> None:
    token = CancellationToken()

    assert not token.is_cancelled
    assert token.reason is None
    assert token.cancel("operator request")
    assert token.is_cancelled
    assert token.reason == "operator request"
    assert not token.cancel("later request")

    with pytest.raises(RunCancelledError, match="operator request"):
        token.raise_if_cancelled()


def test_cancellation_token_is_safe_to_signal_from_another_thread() -> None:
    token = CancellationToken()
    thread = threading.Thread(target=lambda: token.cancel("shutdown"))
    thread.start()
    thread.join(timeout=1)

    assert not thread.is_alive()
    with pytest.raises(RunCancelledError, match="shutdown"):
        token.raise_if_cancelled()


def test_deadline_uses_monotonic_clock_and_reports_remaining_budget() -> None:
    now = [100.0]
    deadline = RunDeadline.after(5.0, clock=lambda: now[0])

    assert deadline.remaining_seconds == 5.0
    assert not deadline.is_expired
    now[0] = 103.5
    assert deadline.remaining_seconds == 1.5
    now[0] = 105.0
    assert deadline.remaining_seconds == 0.0
    assert deadline.is_expired
    with pytest.raises(RunDeadlineExceeded):
        deadline.raise_if_expired()


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("-inf"), float("nan"), True])
def test_deadline_rejects_invalid_timeout(timeout: float) -> None:
    with pytest.raises(ValueError):
        RunDeadline.after(timeout)


def test_zero_timeout_is_immediately_expired() -> None:
    deadline = RunDeadline.after(0)

    assert deadline.is_expired
    with pytest.raises(RunDeadlineExceeded):
        deadline.raise_if_expired()


def test_run_control_checks_cancellation_before_deadline() -> None:
    token = CancellationToken()
    token.cancel("user requested")
    control = RunControl(
        cancellation=token,
        deadline=RunDeadline.after(0),
    )

    with pytest.raises(RunCancelledError, match="user requested"):
        control.check()


def test_run_control_checks_deadline() -> None:
    control = RunControl(deadline=RunDeadline.after(0))

    with pytest.raises(RunDeadlineExceeded):
        control.check()


def test_run_control_without_limits_is_noop() -> None:
    RunControl().check()
