from __future__ import annotations

from agent_engineering.worker import AgentWorker, InMemoryWorkerLeaseStore


def test_agent_worker_invokes_external_run_guard_once_per_check() -> None:
    calls = 0
    result_marker = object()

    def run_guard() -> None:
        nonlocal calls
        calls += 1

    class GuardAwareAgent:
        def resume(self, run_id: str, *, run_guard=None):
            assert run_id == "guard-check"
            assert run_guard is not None
            run_guard()
            return result_marker

    worker = AgentWorker(
        GuardAwareAgent(),
        InMemoryWorkerLeaseStore(),
        owner_id="test-worker",
        lease_seconds=3,
        heartbeat_interval=1,
    )

    result = worker.resume("guard-check", run_guard=run_guard)

    # One check from Agent.resume and one final ownership check after it returns.
    assert result is result_marker
    assert calls == 2
