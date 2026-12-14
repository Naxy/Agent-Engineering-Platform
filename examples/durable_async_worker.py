"""Run a durable async Agent worker backed by a SQLite queue.

Install:
    python -m pip install -e ".[async-openai]"

Submit work:
    python examples/durable_async_worker.py submit "What is 23 multiplied by 19?" --run-id demo-001

Start a worker:
    python examples/durable_async_worker.py worker

Inspect state:
    python examples/durable_async_worker.py status demo-001

Configure DASHSCOPE_API_KEY and DASHSCOPE_MODEL in the repository-root .env
file before starting a worker.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

import agent_engineering as ae
from agent_engineering.budget_host import BudgetHostConfig, TenantBudgetBindings

logger = logging.getLogger("durable_async_worker")


async def multiply(left: int, right: int) -> int:
    """Multiply two integers."""
    await asyncio.sleep(0)
    return left * right


def build_tools() -> ae.AsyncToolRegistry:
    registry = ae.AsyncToolRegistry()
    registry.register(
        ae.AsyncFunctionTool(
            name="multiply",
            description="Multiply two integers and return the product.",
            parameters={
                "type": "object",
                "properties": {
                    "left": {"type": "integer", "description": "First integer"},
                    "right": {"type": "integer", "description": "Second integer"},
                },
                "required": ["left", "right"],
                "additionalProperties": False,
            },
            handler=multiply,
        )
    )
    return registry


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Durable async Agent queue worker")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path("data/agent-runtime.db"),
        help="SQLite database shared by queue, checkpoint, lease, and ledger stores",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    submit = commands.add_parser("submit", help="Persist a new Agent run")
    submit.add_argument("prompt", help="User input to persist")
    submit.add_argument("--run-id", default=None, help="Optional stable run identifier")
    submit.add_argument("--max-attempts", type=int, default=3)

    worker = commands.add_parser("worker", help="Poll and execute durable runs")
    worker.add_argument(
        "--owner-id",
        default=f"{socket.gethostname()}:{os.getpid()}",
        help="Unique identity for this worker process",
    )
    worker.add_argument("--poll-interval", type=float, default=0.5)
    worker.add_argument("--queue-lease-seconds", type=float, default=30.0)
    worker.add_argument("--worker-lease-seconds", type=float, default=30.0)
    worker.add_argument("--enable-interventions", action="store_true")
    worker.add_argument(
        "--budget-config", type=Path,
        help="Optional host-owned JSON pricing and tenant budget policy",
    )

    status = commands.add_parser("status", help="Inspect a queued run")
    status.add_argument("run_id")

    commands.add_parser("queue-summary", help="Show bounded aggregate queue status")

    dead = commands.add_parser("dead-letters", help="List dead-lettered runs")
    dead.add_argument("--limit", type=int, default=20)
    intervention = commands.add_parser("intervention", help="Manage durable operator decisions")
    operations = intervention.add_subparsers(dest="operation", required=True)
    for action in ("pause", "recover", "approve", "reject", "history"):
        operation = operations.add_parser(action)
        operation.add_argument("run_id")
        if action != "history":
            operation.add_argument("request_id")
            operation.add_argument("--actor", required=True)
        if action in ("pause", "recover"):
            operation.add_argument("--reason", required=True)
    return parser.parse_args()


async def submit(args: argparse.Namespace) -> None:
    args.db.parent.mkdir(parents=True, exist_ok=True)
    queue = ae.SQLiteRunQueue(args.db)
    run_id = args.run_id or str(uuid4())
    task = await asyncio.to_thread(
        queue.submit, run_id, args.prompt, max_attempts=args.max_attempts
    )
    print(
        f"run_id={task.run_id} status={task.status.value} "
        f"attempts={task.attempts}/{task.max_attempts} database={args.db}"
    )


def _error_type(last_error: str | None) -> str:
    """Return only a safe exception-type token, never the stored error message."""
    if not last_error:
        return "-"
    candidate = last_error.split(":", 1)[0].strip()
    if (
        candidate
        and candidate[0].isupper()
        and candidate.replace("_", "").isalnum()
        and len(candidate) <= 80
    ):
        return candidate
    return "RecordedError"


def _format_age(value: float | None) -> str:
    return f"{value:.1f}" if value is not None else "-"


def show_queue_summary(args: argparse.Namespace) -> None:
    summary = ae.SQLiteRunQueue(args.db).summarize()
    print(
        f"queue_total={summary.total}\n"
        f"pending={summary.pending}\n"
        f"claimed={summary.claimed}\n"
        f"completed={summary.completed}\n"
        f"dead={summary.dead}\n"
        f"oldest_pending_age_seconds={_format_age(summary.oldest_pending_age_seconds)}\n"
        f"oldest_claimed_age_seconds={_format_age(summary.oldest_claimed_age_seconds)}"
    )


def show_status(args: argparse.Namespace) -> None:
    queue = ae.SQLiteRunQueue(args.db)
    checkpoints = ae.SQLiteFencedCheckpointStore(args.db)
    lease_store = ae.SQLiteWorkerLeaseStore(args.db)
    task = queue.load(args.run_id)
    if task is None:
        print(f"Run not found: {args.run_id}")
        return
    checkpoint = checkpoints.load(args.run_id)
    run_lease = lease_store.load(args.run_id)
    intervention = queue.active_intervention(args.run_id)
    print(
        f"run_id={task.run_id}\n"
        f"queue_status={task.status.value}\n"
        f"attempts={task.attempts}/{task.max_attempts}\n"
        f"queue_owner={task.lease_owner or '-'}\n"
        f"queue_lease_token={task.lease_token}\n"
        f"queue_lease_expires_at={task.lease_expires_at or '-'}\n"
        f"last_error_type={_error_type(task.last_error)}\n"
        f"run_lease_owner={run_lease.owner_id if run_lease else '-'}\n"
        f"run_fencing_token={run_lease.fencing_token if run_lease else '-'}\n"
        f"run_lease_expires_at={run_lease.expires_at if run_lease else '-'}"
    )
    if intervention is not None:
        print(f"intervention={intervention.kind} request_id={json.dumps(intervention.request_id)}")
    if checkpoint is None:
        print("checkpoint_status=not-created")
    else:
        print(
            f"checkpoint_status={checkpoint.status.value}\n"
            f"checkpoint_version={checkpoint.version}\n"
            f"turns={checkpoint.current_turn}\n"
            f"tool_calls={checkpoint.tool_call_count}"
        )


def show_dead_letters(args: argparse.Namespace) -> None:
    queue = ae.SQLiteRunQueue(args.db)
    if args.limit < 1:
        raise ValueError("limit must be positive")
    for task in queue.list_dead_letters(limit=min(args.limit, 100)):
        print(
            f"run_id={task.run_id} attempts={task.attempts}/{task.max_attempts} "
            f"last_error_type={_error_type(task.last_error)}"
        )


def manage_intervention(args: argparse.Namespace) -> None:
    queue = ae.SQLiteRunQueue(args.db)
    if args.operation == "history":
        records = queue.intervention_history(args.run_id)
    elif args.operation in ("pause", "recover"):
        request = queue.request_pause if args.operation == "pause" else queue.request_recovery
        records = (request(args.run_id, args.request_id, actor=args.actor, reason=args.reason),)
    else:
        records = (queue.decide_intervention(
            args.run_id, args.request_id, actor=args.actor, approved=args.operation == "approve",
        ),)
    for record in records:
        print(json.dumps({
            "run_id": record.run_id,
            "request_id": record.request_id,
            "kind": record.kind,
            "requested_by": record.requested_by,
            "requested_at": record.requested_at,
            "decision": record.decision,
            "decided_by": record.decided_by,
            "decided_at": record.decided_at,
        }))


def _on_agent_event(event: ae.AgentEvent) -> None:
    logger.info(
        "agent_event run_id=%s event=%s turn=%s tool=%s error_type=%s",
        event.run_id,
        event.event_type.value,
        event.turn,
        event.tool_name,
        event.error_type,
    )


async def run_worker(args: argparse.Namespace) -> None:
    load_dotenv()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    api_style = os.getenv("ASYNC_LLM_API", "chat_completions").strip().lower()
    if api_style == "responses":
        provider_client = ae.AsyncOpenAIResponsesClient()
    elif api_style == "chat_completions":
        provider_client = ae.AsyncOpenAICompatibleChatClient()
    else:
        raise ValueError("ASYNC_LLM_API must be 'chat_completions' or 'responses'")

    admission = ae.AsyncAdmissionController(max_concurrent=1, max_waiters=0)
    checkpoints = ae.SQLiteFencedCheckpointStore(args.db)
    ledger = ae.SQLiteExecutionLedger(args.db)
    queue = ae.SQLiteRunQueue(args.db)
    lease_store = ae.SQLiteWorkerLeaseStore(args.db)

    budget_runtime = None
    if args.budget_config is not None:
        budget_config = BudgetHostConfig.load(args.budget_config)
        bindings = TenantBudgetBindings(args.db, budget_config, model=provider_client.model)
        budget_runtime = bindings.runtime()

    async with provider_client as provider:
        agent = ae.AsyncAgent(
            provider=provider,
            tools=build_tools(),
            system_prompt=(
                "You are a concise assistant. Use the multiply tool for "
                "multiplication questions."
            ),
            checkpoint_store=checkpoints,
            execution_ledger=ledger,
            admission_controller=admission,
            persistent_budget=budget_runtime,
            event_handler=_on_agent_event,
        )
        worker = ae.AsyncAgentWorker(
            agent, lease_store, owner_id=args.owner_id,
            lease_seconds=args.worker_lease_seconds,
        )
        dispatcher = ae.AsyncRunDispatcher(
            queue=queue,
            agent=agent,
            worker=worker,
            owner_id=f"dispatcher:{args.owner_id}",
            queue_lease_seconds=args.queue_lease_seconds,
            enable_interventions=args.enable_interventions,
        )

        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))

        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s - %(message)s",
        )
        logger.info(
            "worker.started owner_id=%s database=%s poll_interval=%s budget_enabled=%s",
            args.owner_id, args.db, args.poll_interval, budget_runtime is not None,
        )
        worker_task = asyncio.create_task(
            dispatcher.run_forever(poll_interval=args.poll_interval),
            name=f"durable-dispatcher-{args.owner_id}",
        )
        worker_task.add_done_callback(lambda _: stop.set())
        try:
            await stop.wait()
        finally:
            await dispatcher.shutdown()
            await worker_task
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.remove_signal_handler(sig)
                except (NotImplementedError, RuntimeError):
                    pass
        logger.info("worker.stopped owner_id=%s", args.owner_id)


async def main() -> None:
    args = parse_args()
    if args.command == "submit":
        await submit(args)
    elif args.command == "worker":
        await run_worker(args)
    elif args.command == "status":
        show_status(args)
    elif args.command == "queue-summary":
        show_queue_summary(args)
    elif args.command == "dead-letters":
        show_dead_letters(args)
    elif args.command == "intervention":
        try:
            manage_intervention(args)
        except (ae.InterventionConflict, KeyError, ValueError) as exc:
            raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    asyncio.run(main())
