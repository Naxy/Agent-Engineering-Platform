"""Native asynchronous Agent execution loop.

The loop awaits native async providers and tools. Checkpoint and execution-ledger
interfaces are intentionally reused from the synchronous runtime; their I/O may
briefly block the event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Collection, Mapping
from threading import Event
from typing import Any, cast
from uuid import uuid4

from agent_engineering.admission import AdmissionPermit, AsyncAdmissionController
from agent_engineering.agent import RunGuardRejected
from agent_engineering.async_tools import AsyncToolRegistry
from agent_engineering.checkpoint import (
    AgentRunState,
    CheckpointLeaseRejected,
    CheckpointStore,
    RunStatus,
    SQLiteFencedCheckpointStore,
)
from agent_engineering.execution import (
    ExecutionLedger,
    ToolExecutionContext,
    ToolExecutionPreviouslyFailed,
    ToolExecutionRecord,
    ToolExecutionStatus,
    ToolOutcomeUnknown,
    default_execution_ledger,
    require_fenced_tool_ledger,
    tool_ledger_worker_lease,
)
from agent_engineering.model_pricing import ModelCostLedger, ModelCostRecord, ModelPrice
from agent_engineering.models import Message
from agent_engineering.persistent_budget import PersistentBudgetRuntime
from agent_engineering.provider import AsyncLLMProvider, OutputLimitedAsyncProvider, ProviderError
from agent_engineering.resource_budget import (
    BudgetRequestContext,
    ResourceBudget,
    ResourceBudgetExceeded,
    ResourceReservation,
    ResourceUsage,
)
from agent_engineering.runtime import AgentEvent, AgentEventType, AgentRunResult
from agent_engineering.runtime_control import (
    RunCancelledError,
    RunControl,
    RunDeadlineExceeded,
)
from agent_engineering.token_usage import TokenUsage

logger = logging.getLogger(__name__)
AsyncEventHandler = Callable[[AgentEvent], None]


class AsyncAgent:
    """Run an Agent loop using genuinely asynchronous provider and tool contracts.

    Checkpoint and ledger calls are synchronous and may briefly block the event
    loop. Context compaction is deliberately not integrated in this first version:
    the current ContextManager and provider-backed summarizer are synchronous.
    """

    def __init__(
        self,
        *,
        provider: AsyncLLMProvider,
        tools: AsyncToolRegistry,
        system_prompt: str = "You are a helpful assistant. Use tools when needed.",
        max_turns: int = 8,
        event_handler: AsyncEventHandler | None = None,
        allowed_tools: Collection[str] | None = None,
        checkpoint_store: CheckpointStore | None = None,
        execution_ledger: ExecutionLedger | None = None,
        admission_controller: AsyncAdmissionController | None = None,
        resource_budget: ResourceBudget | None = None,
        persistent_budget: PersistentBudgetRuntime | None = None,
        input_token_estimate: int | None = None,
        output_token_estimate: int | None = None,
        model_prices: Mapping[str, ModelPrice] | None = None,
        pricing_model: str | None = None,
        cost_ledger: ModelCostLedger | None = None,
        fallback_output_token_limit: int | None = None,
    ) -> None:
        if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        self.provider = provider
        self.tools = tools
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.event_handler = event_handler
        self.allowed_tools = None if allowed_tools is None else frozenset(allowed_tools)
        self.checkpoint_store = checkpoint_store
        self.execution_ledger = (
            execution_ledger if execution_ledger is not None
            else default_execution_ledger(checkpoint_store)
        )
        self.admission_controller = admission_controller
        if resource_budget is not None and not isinstance(resource_budget, ResourceBudget):
            raise TypeError("resource_budget must be a ResourceBudget or None")
        if persistent_budget is not None and resource_budget is not None:
            raise ValueError("configure one model budget admission policy")
        self.resource_budget = resource_budget
        self.persistent_budget = persistent_budget
        self._strict_budget = resource_budget is not None and resource_budget.policy.strict
        self.agent_id = str(uuid4())
        self._model_prices = None if model_prices is None else dict(model_prices)
        self._pricing_model = pricing_model
        if self._model_prices is None and (pricing_model is not None or cost_ledger is not None):
            raise ValueError("pricing_model and cost_ledger require model_prices")
        if self._model_prices is not None and any(
            not isinstance(price, ModelPrice) for price in self._model_prices.values()
        ):
            raise TypeError("model_prices values must be ModelPrice instances")
        if cost_ledger is not None and not isinstance(cost_ledger, ModelCostLedger):
            raise TypeError("cost_ledger must be a ModelCostLedger")
        self.cost_ledger = cost_ledger
        if self._model_prices is not None:
            self.cost_ledger = cost_ledger if cost_ledger is not None else ModelCostLedger()
            self._resolve_model_price()
        self._estimates_known = (
            input_token_estimate is not None and output_token_estimate is not None
        )
        self._request_estimate = ResourceUsage(
            model_requests=1,
            input_tokens=0 if input_token_estimate is None else input_token_estimate,
            output_tokens=0 if output_token_estimate is None else output_token_estimate,
        )
        if fallback_output_token_limit is not None:
            if (
                type(fallback_output_token_limit) is not int
                or not 0 < fallback_output_token_limit < self._request_estimate.output_tokens
            ):
                raise ValueError("fallback output limit must be positive and below the estimate")
            if resource_budget is None:
                raise ValueError("fallback output limit requires a resource_budget")
            if not callable(getattr(provider, "complete_with_output_limit", None)):
                raise TypeError("fallback output limit requires an OutputLimitedAsyncProvider")
        self._fallback_output_limit = fallback_output_token_limit
        self.tools.schemas(self.allowed_tools)

    def _resolve_model_price(self) -> tuple[str, ModelPrice] | None:
        if self._model_prices is None:
            return None
        model = self._pricing_model
        if model is None:
            model = getattr(self.provider, "model", None)
        if not isinstance(model, str) or not model.strip() or model not in self._model_prices:
            if self._strict_budget:
                return None
            raise ValueError("the selected provider model requires a configured ModelPrice")
        return model, self._model_prices[model]

    def _settle_model_attempt(
        self,
        run_id: str,
        turn: int,
        usage: TokenUsage | None,
        pricing: tuple[str, ModelPrice] | None,
        reservation: ResourceReservation | None,
    ) -> None:
        try:
            if pricing is not None and self.cost_ledger is not None:
                model, price = pricing
                estimate = (
                    reservation.estimate if reservation is not None else self._request_estimate
                )
                cost = price.calculate(
                    usage,
                    input_estimate=estimate.input_tokens,
                    output_estimate=estimate.output_tokens,
                )
                self.cost_ledger.record(ModelCostRecord(self.agent_id, run_id, turn, model, cost))
                if reservation is not None:
                    reservation.settle_model_request(usage, cost_usd=float(cost.total_usd))
        finally:
            if reservation is not None and reservation.active:
                reservation.settle_model_request(usage)

    def _estimate_attempt(
        self, output_limit: int, pricing: tuple[str, ModelPrice] | None
    ) -> ResourceUsage:
        input_tokens = self._request_estimate.input_tokens
        cost_usd = 0.0
        if pricing is not None:
            _, price = pricing
            cost = price.calculate(None, input_estimate=input_tokens, output_estimate=output_limit)
            cost_usd = float(cost.total_usd)
        return ResourceUsage(1, input_tokens, output_limit, cost_usd)

    def _reserve_model_attempt(
        self, run_id: str, turn: int, pricing: tuple[str, ModelPrice] | None
    ) -> ResourceReservation | None:
        if self.resource_budget is None:
            return None
        estimate = self._estimate_attempt(self._request_estimate.output_tokens, pricing)
        options = (
            {"estimates_known": self._estimates_known, "pricing_known": pricing is not None}
            if self._strict_budget else {}
        )
        try:
            return self.resource_budget.reserve(
                estimate, context=BudgetRequestContext(run_id, turn), **options
            )
        except ResourceBudgetExceeded as exc:
            if (
                self._fallback_output_limit is None
                or exc.dimension not in ("output_tokens", "cost_usd")
            ):
                raise
            estimate = self._estimate_attempt(self._fallback_output_limit, pricing)
            return self.resource_budget.reserve(
                estimate, context=BudgetRequestContext(run_id, turn, fallback=True), **options
            )

    async def run(
        self,
        user_input: str,
        *,
        run_control: RunControl | None = None,
        admission_wait: bool = True,
        admission_timeout: float | None = None,
        run_id: str | None = None,
    ) -> str:
        """Run a new conversation and return its final assistant text."""
        return (
            await self.run_with_result(
                user_input,
                run_control=run_control,
                admission_wait=admission_wait,
                admission_timeout=admission_timeout,
                run_id=run_id,
            )
        ).output

    async def run_with_result(
        self,
        user_input: str,
        *,
        run_control: RunControl | None = None,
        admission_wait: bool = True,
        admission_timeout: float | None = None,
        run_id: str | None = None,
    ) -> AgentRunResult:
        """Run a new conversation, acquiring configured runtime capacity first."""
        if not isinstance(user_input, str) or not user_input.strip():
            raise ValueError("user_input must not be empty")
        if run_id is not None and (
            not isinstance(run_id, str) or not run_id or len(run_id) > 128
            or any(ord(char) < 33 for char in run_id)
        ):
            raise ValueError("run_id must be a bounded, non-whitespace identifier")
        permit = await self._acquire_admission(admission_wait, admission_timeout)
        try:
            return await self._run_new_run(
                user_input, run_control=run_control, run_id=run_id,
            )
        finally:
            if permit is not None:
                await permit.release()

    async def _run_new_run(
        self, user_input: str, *, run_control: RunControl | None, run_id: str | None = None,
    ) -> AgentRunResult:
        run_id = run_id or str(uuid4())
        messages = [
            Message(role="system", content=self.system_prompt),
            Message(role="user", content=user_input),
        ]
        checkpoint = self._save_checkpoint(
            None,
            run_id=run_id,
            messages=messages,
            status=RunStatus.RUNNING,
            current_turn=0,
            tool_call_count=0,
        )
        self._emit(run_id, AgentEventType.RUN_STARTED)
        return await self._continue_run(
            run_id,
            messages,
            checkpoint=checkpoint,
            current_turn=0,
            tool_call_count=0,
            run_control=run_control,
        )

    async def _acquire_admission(
        self, wait: bool, timeout: float | None
    ) -> AdmissionPermit | None:
        if self.admission_controller is None:
            if not wait or timeout is not None:
                raise ValueError(
                    "admission_wait and admission_timeout require an admission_controller"
                )
            return None
        return await self.admission_controller.acquire(wait=wait, timeout=timeout)

    def initialize_run(self, user_input: str, *, run_id: str | None = None) -> str:
        """Persist an initial RUNNING checkpoint for an externally queued run."""
        if self.checkpoint_store is None:
            raise RuntimeError("initialize_run requires a configured checkpoint_store")
        if not isinstance(user_input, str) or not user_input.strip():
            raise ValueError("user_input must not be empty")
        run_id = run_id or str(uuid4())
        existing = self.checkpoint_store.load(run_id)
        if existing is not None:
            original_input = next(
                (message.content for message in existing.messages if message.role == "user"),
                None,
            )
            if original_input != user_input:
                raise ValueError(f"run_id already exists with different input: {run_id}")
            if existing.status == RunStatus.RUNNING:
                return run_id
            raise ValueError(
                f"run already exists and is not RUNNING: {run_id} ({existing.status.value})"
            )
        self._save_checkpoint(
            None,
            run_id=run_id,
            messages=[
                Message(role="system", content=self.system_prompt),
                Message(role="user", content=user_input),
            ],
            status=RunStatus.RUNNING,
            current_turn=0,
            tool_call_count=0,
        )
        return run_id

    async def resume(
        self,
        run_id: str,
        *,
        run_control: RunControl | None = None,
        admission_wait: bool = True,
        admission_timeout: float | None = None,
        run_guard: Callable[[], None] | None = None,
        checkpoint_lease: Any | None = None,
    ) -> AgentRunResult:
        """Resume a RUNNING run, optionally fenced by a worker lease."""
        permit = await self._acquire_admission(admission_wait, admission_timeout)
        try:
            database = (
                self.checkpoint_store.database if checkpoint_lease is not None
                and isinstance(self.checkpoint_store, SQLiteFencedCheckpointStore) else None
            )
            with tool_ledger_worker_lease(database, checkpoint_lease):
                return await self._resume_admitted(
                    run_id,
                    run_control=run_control,
                    run_guard=run_guard,
                    checkpoint_lease=checkpoint_lease,
                )
        finally:
            if permit is not None:
                await permit.release()

    async def _resume_admitted(
        self,
        run_id: str,
        *,
        run_control: RunControl | None,
        run_guard: Callable[[], None] | None,
        checkpoint_lease: Any | None,
    ) -> AgentRunResult:
        if self.checkpoint_store is None:
            raise RuntimeError("resume requires a configured checkpoint_store")
        state = self.checkpoint_store.load(run_id)
        if state is None:
            raise LookupError(f"checkpoint not found: {run_id}")
        if state.status != RunStatus.RUNNING:
            raise ValueError(
                f"only RUNNING runs can be resumed; {run_id} is {state.status.value}"
            )

        importer = getattr(self.provider, "import_state", None)
        if state.provider_state:
            if importer is None:
                raise TypeError(
                    "checkpoint contains provider state but provider cannot import it"
                )
            importer(state.provider_state)

        if run_guard is not None:
            run_guard()
        if run_control is not None:
            run_control.check()
        messages = list(state.messages)
        checkpoint = state
        current_turn = state.current_turn
        tool_call_count = state.tool_call_count
        self._emit(run_id, AgentEventType.RUN_STARTED)

        try:
            pending_response = next(
                (
                    message
                    for message in reversed(messages)
                    if message.role == "assistant" and message.tool_calls
                ),
                None,
            )
            if pending_response is not None:
                completed_ids = {
                    message.tool_call_id
                    for message in messages
                    if message.role == "tool" and message.tool_call_id
                }
                for call in pending_response.tool_calls:
                    if call.id in completed_ids:
                        continue
                    if run_guard is not None:
                        run_guard()
                    if run_control is not None:
                        run_control.check()
                    tool_call_count += 1
                    content = await self._run_tool(
                        run_id, call.id, call.name, call.arguments
                    )
                    if run_guard is not None:
                        run_guard()
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                        )
                    )
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=current_turn,
                        tool_call_count=tool_call_count,
                        checkpoint_lease=checkpoint_lease,
                    )

            if messages and messages[-1].role == "assistant" and not messages[-1].tool_calls:
                output = messages[-1].content or ""
                if run_control is not None:
                    run_control.check()
                self._save_checkpoint(
                    checkpoint,
                    run_id=run_id,
                    messages=messages,
                    status=RunStatus.COMPLETED,
                    current_turn=current_turn,
                    tool_call_count=tool_call_count,
                    output=output,
                    checkpoint_lease=checkpoint_lease,
                )
                self._emit(run_id, AgentEventType.RUN_COMPLETED, turn=current_turn)
                return AgentRunResult(run_id, output, current_turn, tool_call_count)

        except (
            ToolOutcomeUnknown,
            ToolExecutionPreviouslyFailed,
            RunCancelledError,
            RunDeadlineExceeded,
            CheckpointLeaseRejected,
            RunGuardRejected,
        ):
            raise
        except Exception as exc:
            self._save_checkpoint(
                checkpoint,
                run_id=run_id,
                messages=messages,
                status=RunStatus.FAILED,
                current_turn=current_turn,
                tool_call_count=tool_call_count,
                checkpoint_lease=checkpoint_lease,
            )
            self._emit(run_id, AgentEventType.RUN_FAILED, error_type=type(exc).__name__)
            raise

        return await self._continue_run(
            run_id,
            messages,
            checkpoint=checkpoint,
            current_turn=current_turn,
            tool_call_count=tool_call_count,
            run_control=run_control,
            run_guard=run_guard,
            checkpoint_lease=checkpoint_lease,
        )

    async def _continue_run(
        self,
        run_id: str,
        messages: list[Message],
        *,
        checkpoint: AgentRunState | None,
        current_turn: int,
        tool_call_count: int,
        run_control: RunControl | None,
        run_guard: Callable[[], None] | None = None,
        checkpoint_lease: Any | None = None,
    ) -> AgentRunResult:
        try:
            for turn in range(current_turn + 1, self.max_turns + 1):
                if run_guard is not None:
                    run_guard()
                if run_control is not None:
                    run_control.check()
                schemas = self.tools.schemas(self.allowed_tools)
                pricing = self._resolve_model_price()
                reservation = self._reserve_model_attempt(run_id, turn, pricing)
                started_at = time.perf_counter()
                try:
                    self._emit(run_id, AgentEventType.MODEL_REQUEST_STARTED, turn=turn)
                except BaseException:
                    if reservation is not None:
                        reservation.release()
                    raise
                usage = None
                try:
                    if self.persistent_budget is not None:
                        response = await self.persistent_budget.complete_async(
                            self.provider, messages, schemas, run_id=run_id, turn=turn,
                            require_worker=run_guard is not None or checkpoint_lease is not None,
                            guard=run_guard, run_control=run_control,
                        )
                    elif self._fallback_output_limit is None:
                        response = await self.provider.complete(messages, schemas)
                    else:
                        assert reservation is not None
                        provider = cast(OutputLimitedAsyncProvider, self.provider)
                        response = await provider.complete_with_output_limit(
                            messages, schemas, max_output_tokens=reservation.estimate.output_tokens
                        )
                    if isinstance(response, Message) and response.role == "assistant":
                        usage = response.usage
                except ProviderError as exc:
                    usage = exc.usage
                    raise
                finally:
                    # A failed or cancelled await may still have reached the provider.
                    self._settle_model_attempt(run_id, turn, usage, pricing, reservation)
                if run_guard is not None:
                    run_guard()
                if not isinstance(response, Message) or response.role != "assistant":
                    raise TypeError("async provider must return an assistant Message")
                self._emit(
                    run_id,
                    AgentEventType.MODEL_RESPONSE_RECEIVED,
                    turn=turn,
                    duration_ms=(time.perf_counter() - started_at) * 1000,
                )
                messages.append(response)
                current_turn = turn
                checkpoint = self._save_checkpoint(
                    checkpoint,
                    run_id=run_id,
                    messages=messages,
                    status=RunStatus.RUNNING,
                    current_turn=turn,
                    tool_call_count=tool_call_count,
                    checkpoint_lease=checkpoint_lease,
                )

                if not response.tool_calls:
                    output = response.content or ""
                    if run_control is not None:
                        run_control.check()
                    self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.COMPLETED,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                        output=output,
                        checkpoint_lease=checkpoint_lease,
                    )
                    self._emit(run_id, AgentEventType.RUN_COMPLETED, turn=turn)
                    return AgentRunResult(run_id, output, turn, tool_call_count)

                for call in response.tool_calls:
                    if run_guard is not None:
                        run_guard()
                    if run_control is not None:
                        run_control.check()
                    tool_call_count += 1
                    content = await self._run_tool(
                        run_id, call.id, call.name, call.arguments
                    )
                    if run_guard is not None:
                        run_guard()
                    messages.append(
                        Message(
                            role="tool",
                            tool_call_id=call.id,
                            name=call.name,
                            content=content,
                        )
                    )
                    # Persist successful tool evidence before the next safe-point
                    # check can observe cooperative cancellation.
                    checkpoint = self._save_checkpoint(
                        checkpoint,
                        run_id=run_id,
                        messages=messages,
                        status=RunStatus.RUNNING,
                        current_turn=turn,
                        tool_call_count=tool_call_count,
                        checkpoint_lease=checkpoint_lease,
                    )

            raise RuntimeError(f"agent exceeded maximum turns ({self.max_turns})")
        except (
            ToolOutcomeUnknown,
            ToolExecutionPreviouslyFailed,
            RunCancelledError,
            RunDeadlineExceeded,
            CheckpointLeaseRejected,
            RunGuardRejected,
        ):
            raise
        except Exception as exc:
            self._save_checkpoint(
                checkpoint,
                run_id=run_id,
                messages=messages,
                status=RunStatus.FAILED,
                current_turn=current_turn,
                tool_call_count=tool_call_count,
                checkpoint_lease=checkpoint_lease,
            )
            self._emit(run_id, AgentEventType.RUN_FAILED, error_type=type(exc).__name__)
            raise

    async def _run_tool(
        self, run_id: str, tool_call_id: str, name: str, arguments: dict[str, Any]
    ) -> str:
        require_fenced_tool_ledger(self.execution_ledger)
        context = ToolExecutionContext.create(run_id, tool_call_id)
        external = self.tools.external_binding(name, arguments, self.allowed_tools)
        if external is not None:
            external.require_checkpoint_store(self.checkpoint_store)
            cancelled = Event()
            try:
                result = await asyncio.to_thread(
                    external.execute, context, name, arguments, cancelled=cancelled,
                )
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return json.dumps(result, ensure_ascii=False, allow_nan=False)
        requested = ToolExecutionRecord(
            run_id=run_id,
            tool_call_id=tool_call_id,
            idempotency_key=context.idempotency_key,
            tool_name=name,
            status=ToolExecutionStatus.RUNNING,
        )
        record, created = self.execution_ledger.start(requested)
        if not created:
            if record.status == ToolExecutionStatus.SUCCEEDED:
                result = json.loads(record.result_content or "null")
                return json.dumps(result, ensure_ascii=False, default=str)
            if record.status == ToolExecutionStatus.RUNNING:
                raise ToolOutcomeUnknown(
                    f"tool outcome is unknown for {name} ({tool_call_id}); "
                    "reconcile the external side effect before retrying"
                )
            raise ToolExecutionPreviouslyFailed(
                f"tool previously failed for {name} ({tool_call_id}); "
                "manual reconciliation is required"
            )

        self._emit(run_id, AgentEventType.TOOL_CALL_REQUESTED, tool_name=name)
        started_at = time.perf_counter()
        self._emit(run_id, AgentEventType.TOOL_EXECUTION_STARTED, tool_name=name)
        try:
            result = await self.tools.execute(
                name,
                arguments,
                allowed_names=self.allowed_tools,
                context=context,
            )
            serialized = json.dumps(result, ensure_ascii=False, default=str)
            self.execution_ledger.succeed(context.idempotency_key, serialized)
            self._emit(
                run_id,
                AgentEventType.TOOL_EXECUTION_COMPLETED,
                tool_name=name,
                duration_ms=(time.perf_counter() - started_at) * 1000,
            )
            return serialized
        except CheckpointLeaseRejected:
            raise
        except Exception as exc:
            self.execution_ledger.fail(context.idempotency_key, str(exc))
            self._emit(
                run_id,
                AgentEventType.TOOL_EXECUTION_FAILED,
                tool_name=name,
                duration_ms=(time.perf_counter() - started_at) * 1000,
                error_type=type(exc).__name__,
            )
            return json.dumps({"error": str(exc)}, ensure_ascii=False)

    def _save_checkpoint(
        self,
        previous: AgentRunState | None,
        *,
        run_id: str,
        messages: list[Message],
        status: RunStatus,
        current_turn: int,
        tool_call_count: int,
        output: str | None = None,
        checkpoint_lease: Any | None = None,
    ) -> AgentRunState | None:
        if self.checkpoint_store is None:
            return None
        exporter = getattr(self.provider, "export_state", None)
        provider_state = exporter() if exporter is not None else {}
        if not isinstance(provider_state, dict):
            raise TypeError("provider export_state() must return a dictionary")
        state = AgentRunState(
            run_id=run_id,
            status=status,
            messages=tuple(messages),
            current_turn=current_turn,
            tool_call_count=tool_call_count,
            output=output,
            provider_state=provider_state,
            version=previous.version if previous else 0,
            created_at=previous.created_at if previous else AgentRunState(
                run_id=run_id, status=status, messages=tuple(messages)
            ).created_at,
        )
        if checkpoint_lease is not None:
            save_fenced = getattr(self.checkpoint_store, "save_fenced", None)
            if save_fenced is None:
                raise TypeError(
                    "checkpoint_store must support save_fenced when checkpoint_lease is supplied"
                )
            return save_fenced(state, checkpoint_lease)
        return self.checkpoint_store.save(state)

    def _emit(
        self,
        run_id: str,
        event_type: AgentEventType,
        *,
        turn: int | None = None,
        tool_name: str | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
    ) -> None:
        if self.event_handler is None:
            return
        event = AgentEvent.create(
            run_id=run_id,
            event_type=event_type,
            turn=turn,
            tool_name=tool_name,
            duration_ms=duration_ms,
            error_type=error_type,
        )
        try:
            self.event_handler(event)
        except Exception as exc:
            logger.warning(
                "AsyncAgent event handler failed: error_type=%s", type(exc).__name__
            )
