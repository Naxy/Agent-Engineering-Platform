from __future__ import annotations

import asyncio

import pytest
from test_coding_agent import make_harness

from agent_engineering import CodingHostService, CodingRunStatus, QueueTaskStatus, TaskWriteScope
from agent_engineering.coding_run_handler import DurableCodingRunHandler
from agent_engineering.task_planning import Task, TaskPlan


def test_host_binds_approval_to_persisted_plan_and_recovers_publish_failure(tmp_path, monkeypatch):
    root, proposal, _, planner, generator, agent = make_harness(tmp_path)
    database = tmp_path / "host.sqlite"
    host = CodingHostService(database, agent, repository_id="repo-1", owner_id="host")

    async def exercise():
        planned = await host.submit("run", proposal.request)
        assert (await host.load_status("run")).status is CodingRunStatus.AWAITING_APPROVAL
        assert await host.dispatcher.run_once() is None
        assert await host.load_report("run") is None
        reader = CodingHostService(database, agent, repository_id="repo-1", owner_id="reader")
        assert await reader.load_proposal("run") == planned
        assert await reader.submit("run", proposal.request) == planned
        assert len(planner.calls) == 1
        with pytest.raises(ValueError, match="fingerprint"):
            await reader.approve("run", expected_fingerprint="stale", approved_by="operator")
        with pytest.raises(ValueError, match="subset"):
            await reader.approve(
                "run", expected_fingerprint=planned.fingerprint, approved_by="operator",
                write_scopes=(TaskWriteScope("implement", ("src/forbidden.py",)),),
            )
        assert not generator.calls

        decision = dict(
            expected_fingerprint=planned.fingerprint, approved_by="operator",
            write_scopes=planned.write_scopes, validation_profiles=("pytest",),
        )

        def fail(*args, **kwargs):
            raise RuntimeError("injected queue publish failure")

        with monkeypatch.context() as injected:
            injected.setattr(reader.dispatcher.queue, "submit", fail)
            with pytest.raises(RuntimeError, match="publish failure"):
                await reader.approve("run", **decision)
        status = await reader.load_status("run")
        assert status.status is CodingRunStatus.APPROVED
        assert status.queue_status is None

        restarted = CodingHostService(database, agent, repository_id="repo-1", owner_id="restart")
        assert (await restarted.approve("run", **decision)).queue_status is QueueTaskStatus.PENDING
        result = await restarted.dispatcher.run_once()
        assert result.task.status is QueueTaskStatus.COMPLETED
        report = await restarted.load_report("run")
        assert report["status"] == "succeeded"
        assert report["review"]["mode"] == "deterministic_evidence"
        assert report["review"]["verdict"] == "ready_for_human_acceptance"
        assert report["review"]["human_acceptance_required"] is True
        assert report["review"]["evidence_summary"]["completed_tasks"] == 2
        assert report["review"]["evidence_summary"]["passed_validation_profiles"] == 1
        assert report["review"]["findings"] == []
        repeated = await restarted.approve("run", **decision)
        assert repeated.queue_status is QueueTaskStatus.COMPLETED
        assert (root / "src" / "app.py").read_text() == "value = 2\n"
        assert len(generator.calls) == 1

        disposition = await restarted.human_review(
            "run", decision="accepted", actor="release-manager",
            comment="Reviewed evidence and accepted delivery.",
        )
        assert disposition["decision"] == "accepted"
        assert disposition["actor"] == "release-manager"
        assert (await restarted.load_status("run")).status is CodingRunStatus.ACCEPTED
        assert (await restarted.load_report("run"))["human_review"] == disposition
        assert await restarted.human_review(
            "run", decision="accepted", actor="release-manager",
            comment="Reviewed evidence and accepted delivery.",
        ) == disposition
        with pytest.raises(ValueError, match="different human disposition"):
            await restarted.human_review(
                "run", decision="rework_requested", actor="release-manager",
                comment="Changed decision.",
            )
        recovered = CodingHostService(
            database, agent, repository_id="repo-1", owner_id="recovered",
        )
        assert (await recovered.load_report("run"))["human_review"] == disposition
        assert (await recovered.load_status("run")).status is CodingRunStatus.ACCEPTED

        other = CodingHostService(database, agent, repository_id="other", owner_id="other")
        with pytest.raises(KeyError):
            await other.load_status("run")
        with pytest.raises(KeyError):
            await other.load_report("run")

    asyncio.run(exercise())


def test_evidence_review_blocks_incomplete_tasks_and_missing_validation():
    plan = TaskPlan(
        plan_id="review-plan",
        goal="Complete the requested change.",
        tasks=(Task("implement", "Implement", "Implement the change."),),
    )
    review = DurableCodingRunHandler._review_assessment(
        plan, [], {"patches": []}, None, None, ("pytest",),
    )
    assert review["verdict"] == "needs_attention"
    assert review["human_acceptance_required"] is True
    assert {item["code"] for item in review["findings"]} == {
        "task_incomplete", "validation_missing",
    }
    assert review["evidence_summary"]["completed_tasks"] == 0


def test_human_review_can_request_rework_and_is_bound_to_completed_run(tmp_path):
    _, proposal, _, _, _, agent = make_harness(tmp_path)
    host = CodingHostService(
        tmp_path / "review.sqlite", agent, repository_id="repo-1", owner_id="host",
    )

    async def scenario():
        planned = await host.submit("rework-run", proposal.request)
        await host.approve(
            "rework-run", expected_fingerprint=planned.fingerprint, approved_by="operator",
            write_scopes=planned.write_scopes, validation_profiles=("pytest",),
        )
        await host.dispatcher.run_once()
        result = await host.human_review(
            "rework-run", decision="rework_requested", actor="reviewer",
            comment="Please address the remaining acceptance criteria.",
        )
        assert result["decision"] == "rework_requested"
        assert (await host.load_status("rework-run")).status is CodingRunStatus.REWORK_REQUESTED
        assert (await host.load_report("rework-run"))["human_review"] == result

    asyncio.run(scenario())


@pytest.mark.parametrize("omit_review", [False, True])
def test_blocking_evidence_cannot_be_accepted_but_can_request_rework(
    tmp_path, monkeypatch, omit_review,
):
    if omit_review:
        monkeypatch.setattr(
            DurableCodingRunHandler, "_review_assessment",
            staticmethod(lambda *args: {"version": 1, "omitted_reason": "report_size_limit"}),
        )
    exit_code = "0" if omit_review else "1"
    _, proposal, _, _, _, agent = make_harness(
        tmp_path, validation_args=("-c", f"raise SystemExit({exit_code})"),
    )
    host = CodingHostService(
        tmp_path / "blocked-review.sqlite", agent, repository_id="repo-1", owner_id="host",
    )

    async def scenario():
        planned = await host.submit("blocked-run", proposal.request)
        await host.approve(
            "blocked-run", expected_fingerprint=planned.fingerprint, approved_by="operator",
            write_scopes=planned.write_scopes, validation_profiles=("pytest",),
        )
        result = await host.dispatcher.run_once()
        assert result.result["status"] == ("succeeded" if omit_review else "failed")
        report = await host.load_report("blocked-run")
        if omit_review:
            assert report["review"]["omitted_reason"] == "report_size_limit"
        else:
            assert report["review"]["verdict"] == "needs_attention"
        with pytest.raises(ValueError, match="blocking findings"):
            await host.human_review(
                "blocked-run", decision="accepted", actor="reviewer",
            )
        disposition = await host.human_review(
            "blocked-run", decision="rework_requested", actor="reviewer",
            comment="Validation must pass before acceptance.",
        )
        assert disposition["decision"] == "rework_requested"
        assert (await host.load_status("blocked-run")).status is CodingRunStatus.REWORK_REQUESTED

    asyncio.run(scenario())
