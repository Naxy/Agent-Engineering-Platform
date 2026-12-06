from argparse import Namespace
from subprocess import run
from sys import executable

from agent_engineering.queue import SQLiteRunQueue
from examples import durable_async_worker as cli


def test_intervention_cli_keeps_reason_out_of_operator_output(tmp_path):
    database = tmp_path / "operated.db"
    queue = SQLiteRunQueue(database)
    queue.submit("run", "private input")
    command = [executable, "-m", "examples.durable_async_worker", "--db", str(database)]
    pause = run(
        [*command, "intervention", "pause", "run", "hold", "--actor", "op",
         "--reason", "private note"],
        capture_output=True, text=True, check=True,
    )
    assert '"decision": null' in pause.stdout
    assert "private note" not in pause.stdout
    status = run([*command, "status", "run"], capture_output=True, text=True, check=True)
    assert 'intervention=pause request_id="hold"' in status.stdout
    approved = run(
        [*command, "intervention", "approve", "run", "hold", "--actor", "reviewer"],
        capture_output=True, text=True, check=True,
    )
    assert '"decision": "approved"' in approved.stdout
    assert queue.claim("worker", 5) is not None


def test_queue_summary_cli_reports_bounded_aggregate_state(tmp_path, capsys):
    database = tmp_path / "queue.db"
    queue = SQLiteRunQueue(database)
    queue.submit("pending-run", "private pending input", now=100.0)
    queue.submit("claimed-run", "private claimed input", now=100.0)
    claimed = queue.claim("worker-a", 30.0, now=101.0)
    assert claimed is not None

    cli.show_queue_summary(Namespace(db=database))
    output = capsys.readouterr().out

    assert "queue_total=2" in output
    assert "pending=1" in output
    assert "claimed=1" in output
    assert "completed=0" in output
    assert "dead=0" in output
    assert "private pending input" not in output


def test_status_and_dead_letters_never_print_raw_error_or_payload(tmp_path, capsys):
    database = tmp_path / "queue.db"
    queue = SQLiteRunQueue(database)
    queue.submit("dead-run", "private prompt payload")
    claimed = queue.claim("worker-a", 30.0)
    assert claimed is not None
    queue.dead_letter(claimed, "RuntimeError: SECRET-RAW-ERROR-CONTENT")

    cli.show_status(Namespace(db=database, run_id="dead-run"))
    status_output = capsys.readouterr().out
    assert "last_error_type=RuntimeError" in status_output
    assert "SECRET-RAW-ERROR-CONTENT" not in status_output
    assert "private prompt payload" not in status_output

    cli.show_dead_letters(Namespace(db=database, limit=1000))
    dead_output = capsys.readouterr().out
    assert "last_error_type=RuntimeError" in dead_output
    assert "SECRET-RAW-ERROR-CONTENT" not in dead_output
    assert "private prompt payload" not in dead_output
