# ADR-0024: SQLite Connection Lifecycle

- Status: Accepted
- Date: 2026-11-29
- Scope: Phase 3.0 · SQLite Reliability

## Context

Python's `sqlite3.Connection` context manager commits or rolls back an
active transaction when leaving the context, but it does not close the
connection. Store methods that use `with self._connect() as connection`
therefore leave short-lived connections open until they are otherwise
finalized.

This is especially problematic for temporary SQLite databases on Windows,
where an open connection can prevent a temporary directory or database file
from being removed. It also creates unnecessary file-descriptor and resource
pressure in long-running processes.

## Decision

Every SQLite store that opens a short-lived connection must use an explicit
connection context manager with two separate responsibilities:

1. Enter the connection's transaction context so successful work commits and
   exceptional work rolls back.
2. Close the connection in a `finally` block, regardless of normal return,
   early return, or exception.

The SQLite store implementations use a private `_connection()` context
manager for this lifecycle. Locking and transaction boundaries such as
`BEGIN IMMEDIATE` remain unchanged.

The unified `SQLiteTaskExecutionStore` already follows this pattern. Apply
the same lifecycle to `SQLiteTraceStore`, `SQLiteWorkerLeaseStore`,
`SQLiteRunQueue`, and the legacy `SQLiteTaskLeaseStore`.

## Consequences

- Each short-lived SQLite connection is deterministically closed.
- Transaction commit/rollback behavior is preserved.
- Existing public store APIs and database schemas remain unchanged.
- Tests track actual connection objects and verify closure across store
  initialization, reads, writes, successful operations, early returns, and
  exceptional paths.
- SQLite remains a single-host, multi-process persistence option; this
  decision does not make it a multi-host distributed database.

## Alternatives Considered

- Continue relying on the connection context manager: rejected because it
  does not close the connection.
- Close connections manually in every store method: rejected because it
  duplicates lifecycle logic and makes exceptional paths easy to miss.
- Introduce a shared public database abstraction: deferred because a private
  context manager per store is sufficient and avoids unnecessary API surface.
