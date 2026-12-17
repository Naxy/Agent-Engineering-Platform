"""Lease-fenced async worker primitives for durable Coding Agent runs."""

from __future__ import annotations

import asyncio
import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

from agent_engineering.coding_run_store import CodingRunStore
from agent_engineering.durable_coding import (
    CodingOperationRecord,
    CodingRunRecord,
)
from agent_engineering.worker import (
    WorkerLease,
    WorkerLeaseLost,
    WorkerLeaseStore,
    WorkerLeaseUnavailable,
)

T = TypeVar("T")


class CodingRunHandler(Protocol):
    """Host-supplied async execution boundary for one durable coding run."""

    async def execute(self, context: CodingRunExecutionContext) -> object:
        """Execute or recover a run using only its fenced execution context."""


class CodingRunExecutionContext:
    """Lease-aware access to durable coding records for one active run.

    The current lease is resolved under the same in-process lock used by lease
    renewal. Each mutation then relies on the store's transactional fencing check.
    """

    def __init__(
        self,
        run_id: str,
        store: CodingRunStore,
        lease_provider: Callable[[], WorkerLease],
        lease_lock: threading.RLock,
        ensure_lease: Callable[[], None],
        execution_guard: Callable[[], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self._store = store
        self._lease_provider = lease_provider
        self._lease_lock = lease_lock
        self._ensure_lease = ensure_lease
        self._execution_guard = execution_guard

    def ensure_current(self) -> None:
        self._ensure_lease()

    def ensure_execution_allowed(self) -> None:
        """Check admission before a side effect while allowing its evidence to be saved."""
        self.ensure_current()
        if self._execution_guard is not None:
            self._execution_guard()

    def with_guard(self, guard: Callable[[], None]) -> CodingRunExecutionContext:
        """Share the run lease and require an additional ownership check."""
        def ensure_current() -> None:
            self.ensure_current()
            guard()

        return CodingRunExecutionContext(
            self.run_id, self._store, self._lease_provider, self._lease_lock, ensure_current,
            self._execution_guard,
        )

    async def load_run(self) -> CodingRunRecord | None:
        self._ensure_lease()
        record = await asyncio.to_thread(self._store.load_run, self.run_id)
        self._ensure_lease()
        return record

    async def load_operation(self, operation_id: str) -> CodingOperationRecord | None:
        self._ensure_lease()
        record = await asyncio.to_thread(self._store.load_operation, operation_id)
        self._ensure_lease()
        return record

    async def list_operations(self) -> tuple[CodingOperationRecord, ...]:
        self._ensure_lease()
        records = await asyncio.to_thread(self._store.list_operations, self.run_id)
        self._ensure_lease()
        return records

    def _fenced_call_sync(self, callback: Callable[[WorkerLease], T]) -> T:
        self._ensure_lease()
        with self._lease_lock:
            lease = self._lease_provider()
            self._ensure_lease()
            result = callback(lease)
            self._ensure_lease()
            return result

    async def _fenced_call(self, callback: Callable[[WorkerLease], T]) -> T:
        return await asyncio.to_thread(self._fenced_call_sync, callback)

    async def save_run(
        self, record: CodingRunRecord, *, expected_version: int
    ) -> CodingRunRecord:
        if record.run_id != self.run_id:
            raise ValueError("coding run record does not match execution context")
        return await self._fenced_call(
            lambda lease: self._store.save_run_fenced(
                record, lease, expected_version=expected_version
            )
        )

    async def create_operation(
        self, record: CodingOperationRecord
    ) -> CodingOperationRecord:
        if record.run_id != self.run_id:
            raise ValueError("coding operation does not match execution context")
        return await self._fenced_call(
            lambda lease: self._store.create_operation_fenced(record, lease)
        )

    async def save_operation(
        self, record: CodingOperationRecord, *, expected_version: int
    ) -> CodingOperationRecord:
        if record.run_id != self.run_id:
            raise ValueError("coding operation does not match execution context")
        return await self._fenced_call(
            lambda lease: self._store.save_operation_fenced(
                record, lease, expected_version=expected_version
            )
        )


class AsyncCodingRunWorker:
    """Execute a durable coding handler under a renewable, fenced run lease."""

    def __init__(
        self,
        *,
        store: CodingRunStore,
        lease_store: WorkerLeaseStore,
        handler: CodingRunHandler,
        owner_id: str,
        lease_seconds: float = 30.0,
        heartbeat_interval: float | None = None,
    ) -> None:
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must be a non-empty string")
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("lease_seconds must be finite and positive")
        interval = lease_seconds / 3 if heartbeat_interval is None else heartbeat_interval
        if not math.isfinite(interval) or interval <= 0 or interval >= lease_seconds:
            raise ValueError(
                "heartbeat_interval must be finite, positive, and less than lease_seconds"
            )
        if not callable(getattr(handler, "execute", None)):
            raise TypeError("handler must provide an async execute method")
        self.store = store
        self.lease_store = lease_store
        self.handler = handler
        self.owner_id = owner_id
        self.lease_seconds = lease_seconds
        self.heartbeat_interval = interval

    async def run(
        self,
        run_id: str,
        *,
        run_guard: Callable[[], None] | None = None,
        execution_guard: Callable[[], None] | None = None,
    ) -> object:
        """Acquire, heartbeat, execute, and release one run lease."""
        return await self.run_with_lease(
            run_id, self.handler.execute, run_guard=run_guard, execution_guard=execution_guard,
        )

    async def run_with_lease(
        self,
        run_id: str,
        execute: Callable[[CodingRunExecutionContext], Awaitable[T]],
        *,
        run_guard: Callable[[], None] | None = None,
        execution_guard: Callable[[], None] | None = None,
    ) -> T:
        """Run one workflow operation under the same renewable run lease."""
        acquire_task = asyncio.create_task(
            asyncio.to_thread(
                self.lease_store.acquire,
                run_id,
                self.owner_id,
                self.lease_seconds,
            )
        )
        try:
            lease = await asyncio.shield(acquire_task)
        except asyncio.CancelledError:
            lease = await acquire_task
            if lease is not None:
                await asyncio.to_thread(self.lease_store.release, lease)
            raise
        if lease is None:
            raise WorkerLeaseUnavailable(f"run is already leased: {run_id}")

        lease_lock = threading.RLock()
        current_lease = [lease]
        stop = asyncio.Event()
        lost = asyncio.Event()

        def ensure_lease() -> None:
            if lost.is_set() or stop.is_set() or current_lease[0].expires_at <= time.time():
                raise WorkerLeaseLost(f"worker lost lease for coding run: {run_id}")
            if run_guard is not None:
                run_guard()

        def renew_lease() -> WorkerLease | None:
            with lease_lock:
                renewed = self.lease_store.renew(
                    current_lease[0], self.lease_seconds
                )
                if renewed is not None:
                    current_lease[0] = renewed
                return renewed

        async def heartbeat() -> None:
            while True:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.heartbeat_interval)
                    return
                except TimeoutError:
                    pass
                try:
                    renewed = await asyncio.to_thread(renew_lease)
                except Exception:
                    lost.set()
                    return
                if renewed is None:
                    lost.set()
                    return

        heartbeat_task = asyncio.create_task(
            heartbeat(), name=f"coding-run-lease-{run_id}"
        )
        context = CodingRunExecutionContext(
            run_id,
            self.store,
            lambda: current_lease[0],
            lease_lock,
            ensure_lease,
            execution_guard,
        )
        try:
            ensure_lease()
            result = await execute(context)
            ensure_lease()
            return result
        finally:
            stop.set()
            try:
                await asyncio.shield(heartbeat_task)
            finally:
                with lease_lock:
                    release_lease = current_lease[0]
                release_task = asyncio.create_task(
                    asyncio.to_thread(self.lease_store.release, release_lease)
                )
                try:
                    await asyncio.shield(release_task)
                except asyncio.CancelledError:
                    await release_task
                    raise
