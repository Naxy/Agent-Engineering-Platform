# External tool operations

## Configure a trusted host

Use the same SQLite file for the Worker lease store, fenced Agent checkpoint
store, legacy tool ledger and `SQLiteExternalToolLedger`. Register each external
write explicitly on its synchronous or asynchronous function tool using an
`ExternalToolBinding`. The binding must resolve an authenticated
`ExternalToolScope` for the specific run and tenant. Keep tenant, actor, target
scope, adapter credentials, approval decisions and evidence outside model tool
arguments. Function tool arguments can be persisted in the run checkpoint. Use
opaque business references for details that must stay in the host or target.

Configure the binding with an `ExternalToolContract`. Declare its version,
capability, bounded timeout and request/result sizes. An idempotent adapter must
declare the target key scope and documented retention. Reconcilable adapters
provide an authoritative lookup. The target adapter can correlate by the
opaque operation ID even when the target has no idempotency facility. Adapter
lookup must itself be read-only. Supply the host's approval-policy revision in the
binding. The ledger binds it to the operation, so a policy change requires review
of existing approvals before reuse. Manual-only writes always require independent
approval. Adapter code sends only
allowlisted sanitized results and SHA-256 evidence references back to the ledger.

The existing Coding and Multi-Agent JSON routes do not authorize external tool
administration. Integrate the Python APIs below only at a host that authorizes
the principal for the exact tenant, run and action. There is no administrative
CLI. Operations inherit the same-host boundary of SQLite and Worker leases.

## Approval and incident response

1. Inspect the operation with `ledger.inspect(admin_scope, operation_id)`.
   Compare tool, contract version and payload digest with the approved change.
   Use `ledger.audit(..., after_version=..., limit=...)` for bounded, immutable
   history. Authorization must be established before constructing the
   administrative scope. An Agent's execution scope carries no administrative role.
2. Approve or deny through `ledger.approve` with the exact payload digest. The
   execution actor cannot approve its own operation. New requests have a one-hour
   approval deadline. Approval expiry is checked again at dispatch. Denials,
   expiries and pre-dispatch cancellations remain in audit.
3. An uncertain response, timeout or cancelled wait means the target may have
   applied the operation. Resume can check authoritative evidence using lookup.
   It never automatically dispatches again off an uncertain record. A Worker
   replacement can mark an abandoned claim uncertain; a trusted administrator
   can use `require_manual_review` once no active Worker remains.
4. For manual resolution, use `ledger.reconcile` with the observed version and
   verified evidence. Evidence of no effect includes authority that the earlier
   request cannot still apply. A negative point-in-time lookup is insufficient.
5. If retry is appropriate and the host has authoritative evidence of both
   absence and quiescence, call `binding.authorize_retry` for the same operation,
   tool version and observed state. Resume claims a new attempt with the
   original operation identity, exact payload and target key. A previously
   approval-gated write requires fresh approval. Manual-only writes cannot
   enter this retry path.

An adapter must honor transport timeouts even when the Agent stops waiting.
The Worker can mark a timed-out call uncertain while target I/O is still active.
A late target response cannot change the local operation record. Old or expired
Worker leases cannot update the ledger or checkpoint.

## Migration and rollback

Back up the database with the established verified SQLite backup procedure.
First open creates three v1 tables and audit immutability triggers atomically in
the existing file. An incompatible catalog fails closed. The existing
`tool_executions` table is untouched. Existing tool-call identities, including
legacy RUNNING records, require separate review before adoption. Downgrading
the binary does not delete the new evidence. Disable external tool registration
before any downgrade and resume external runs only in a compatible deployment.
Do not restore an older production snapshot over active target operations.
