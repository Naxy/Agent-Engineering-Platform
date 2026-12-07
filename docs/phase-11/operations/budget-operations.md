# SQLite budget operations

## Authorization and backup

Use the single host that owns the SQLite ledger. A trusted host must authenticate the
operator, authorize tenant-level access and create a `BudgetReadScope` for the selected
tenant account. The scope carries that authorization decision. Keep it out of
untrusted request JSON. Restrict the CLI and read access to the full ledger file
and backups to trusted local administrators authorized for every tenant in the
file. Apply filesystem permissions to the file, containing directory and SQLite
sidecars. The `--tenant` flag filters records and supplies no authentication.
Tenant-limited operators must use a trusted host that authorizes a specific tenant
before creating a scope and exposing the Python query API.

Use the established [SQLite backup procedure](../../phase-10/coding-operations.md)
where its shared-database scope applies and verify the backup
before investigating an incident. Use a verified, consistent backup for exhaustive
scans or for strict filesystem immutability. Avoid copying a live database file
without its WAL state. The reader uses SQLite read-only mode, query-only transactions
and schema v4 validation. It never initializes or upgrades a file. SQLite can still
need WAL shared-memory sidecar access on a live database. Keep the backup and reports
under the same access controls as the ledger.

## Inspection

Run from an environment with the project installed. Set the database and tenant
options on each command. Replace the example paths and IDs with authorized values.

```powershell
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t account run-account
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t reservation attempt
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t settlements attempt
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t events --reservation-id attempt
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t pending --limit 50
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t recovery --older-than 2026-12-07T00:00:00Z
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t verify reservation
python -m agent_engineering.budget_operations --database backup.sqlite --tenant t verify account
```

The Python entry point is `BudgetOperations(path, authorized_scope)`. The
reservation result shows its path and dispatch marker count. Page the related
settlements and events separately. Events support combined `--account-id`,
`--reservation-id` and `--event-type` filters. Account snapshots list the root first
and include the current occupied concurrency slots, limits, projections, versions
and timestamps. Costs use USD microdollars. Reports exclude subject IDs, Run IDs,
provider attempt IDs, fingerprints, raw event IDs, prompts, provider response bodies
and exception text. Use opaque ledger IDs, because account, reservation and settlement
IDs are emitted for correlation. Treat the reports as tenant-restricted.

Pages default to 50 items and accept 1–200. Advance `--after-id` to the last ID
in a pending, recovery or settlement page. Advance `--after-sequence` to the last
event sequence in an event page. Cursors are exclusive and valid with the same query
filters. The sequence can have gaps, including gaps from other tenants. Each page
uses its own SQLite snapshot. On a live database, membership may change and inserts
with lexically earlier IDs may require a fresh scan. A complete, point-in-time
audit requires both verification passes against the same fixed, verified backup.
Treat a multi-page live scan as triage.

## Interpreting findings

- `reserved` holds estimated capacity. A migrated reservation without dispatch
  tracking cannot establish that it was unused.
- `outcome_unknown` holds capacity after dispatch intent or incomplete usage.
  Dispatch intent alone cannot establish that a provider received the call.
  Holds may grow as partial evidence arrives.
- `settled` records complete usage, including an overrun when applicable. A
  `released` reservation no longer holds capacity and has an unused-release record.
- Run both verifier subjects. Advance with `next_after_id` until it is null.
  The first page also checks for tenant-scoped orphaned evidence. Account verification
  checks held and committed projections and versioned event history. Reservation
  verification checks the stored path and lifecycle transitions against durable
  operations, settlement and events.
- `inconsistent` means evidence is missing, invalid or conflicting, or the projection
  fails a definite check. Preserve the backup and report the affected object, finding
  code and sequence or page cursor. `indeterminate` means unresolved usage prevents
  an exact committed total. Known complete settlements still establish a lower
  bound. Use provider receipt evidence to resolve an incident.
- Each page reads the history behind its selected objects. Large tenants can take
  longer even with a small page size. The verifier covers ledger invariants and
  cannot authenticate external provider evidence or prove the absence of manual
  tampering that rewrites all related records consistently. New releases include
  direct-release or recovery-cutoff evidence in the existing v4 event ID. A legacy
  event without that marker can prove a direct-release fingerprint match. If it does
  not match, it may be a historical recovery or an altered fingerprint, so the
  verifier reports `historical_release_fingerprint_indeterminate`.

The CLI exits 0 for readable results, including indeterminate findings, 1 for definite
inconsistencies and 2 for unavailable or invalid input. Preserve the database and
check schema/version, file access and SQLite integrity if inspection returns an error.

## Explicit actions through a trusted host

The CLI only reads. Review the read-only reservation, related events and settlements
before selecting an action. Preserve the evidence and escalate if the verifier finds
an inconsistency affecting the action. The trusted host must independently authorize the operator
for the tenant and write action and capture approval for the exact reservation,
verified evidence or UTC cutoff, and unique stable operation ID. Preserve the exact
payload when retrying an approved action.

- For reconciliation, require complete, verified usage for the exact provider attempt,
  including requests, input/output tokens and USD microdollars. Record zero only
  when verified. Call `reconcile(store, scope, reservation_id, operation_id=...,
  actual=BudgetUsage(...))` from the trusted host.
- For unused recovery, review `recovery` at the chosen cutoff. A candidate can be
  non-releasable because dispatch is possible or legacy evidence is incomplete.
  Call `recover_unused(store, scope, reservation_id, operation_id=..., older_than=...)`
  only with credible unused evidence. The store rechecks cutoff, state, dispatch
  evidence and Worker leases in its write transaction. A Worker can acquire a lease
  after discovery. Use the existing same-database lease and fencing context when
  acting as a Worker.
- Both actions use the existing authoritative writes. The same operation ID and
  payload returns the recorded result when current access and lease checks allow
  it. Conflicting payloads fail closed. Leave unresolved holds in place and escalate
  through the incident workflow.

This workflow covers single-host SQLite operations. The running system has no new
background budget scanner or automatic lifecycle actions.
