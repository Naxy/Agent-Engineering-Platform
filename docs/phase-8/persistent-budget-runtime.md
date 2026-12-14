# Persistent Runtime Budget · Shared Durable Worker

The durable worker can opt into the existing SQLite-backed `PersistentBudgetRuntime` without introducing a second database. The budget ledger, queue, checkpoint store and Worker lease store must all use the same SQLite file. This preserves the existing same-database Worker fencing checks.

## Configure

Copy `examples/durable-worker-budget.example.json` to a host-controlled file outside the repository, then set:

- `model`: exact provider model name. Startup fails if it differs from the selected provider.
- `input_price_usd_per_million` / `output_price_usd_per_million`: host-maintained USD rates. Confirm current provider pricing before use.
- `input_token_estimate` / `output_token_estimate`: positive admission estimates used before dispatch.
- `limits`: tenant-root limits for model requests, input tokens, output tokens and USD cost. A `null` dimension is unbounded.
- `concurrent_limit`: optional maximum number of outstanding reservations in the tenant hierarchy.

Run the worker with the same database path used by the Spring host:

~~~powershell
python examples/durable_async_worker.py --db data/agent-runtime.db worker --budget-config path/to/budget.json
~~~

Do not put API keys or other credentials in this JSON file. Provider credentials continue to come from the worker's host environment.

## Tenant binding and account hierarchy

The binding factory reads `tenant_id` and `submitted_by` from the durable `agent_run_queue_tenants` table. It never accepts tenant or account identity from model output or task input. The hierarchy is:

`tenant → user → durable-worker Agent → run`

A legacy local queue task without a tenant mapping is assigned to the explicit `local` budget scope. A malformed ownership record or a missing queue record fails closed.

Tenant account identifiers are deterministic hashes of the host-owned tenant identity. For example:

~~~python
import hashlib
tenant_account_id = "tenant-" + hashlib.sha256(b"team-a").hexdigest()[:32]
~~~

Use the existing read-only operator interface to inspect the ledger:

~~~powershell
python -m agent_engineering.budget_operations --database data/agent-runtime.db --tenant <tenant-account-id> account <tenant-account-id>
python -m agent_engineering.budget_operations --database data/agent-runtime.db --tenant <tenant-account-id> pending --limit 50
python -m agent_engineering.budget_operations --database data/agent-runtime.db --tenant <tenant-account-id> events --limit 50
python -m agent_engineering.budget_operations --database data/agent-runtime.db --tenant <tenant-account-id> verify account
python -m agent_engineering.budget_operations --database data/agent-runtime.db --tenant <tenant-account-id> verify reservation
~~~

Inspection is read-only, tenant-scoped and bounded. It omits provider-attempt identifiers, fingerprints, raw prompts and credentials. The CLI tenant argument is a filter, not authentication; restrict access to the local database file and run it only as an authorized operator.

## Policy changes and failure behavior

Account identity, limits, model pricing, token estimates and concurrency settings are bound into a durable tenant policy fingerprint. A changed policy fails closed until an authorized operator records an explicit versioned change. The operator command is:

~~~powershell
python -m agent_engineering.budget_admin reconfigure --database data/agent-runtime.db --tenant-id team-a --budget-config path/to/budget.json --expected-version 4 --confirm reconfigure
~~~

The tenant root account must already exist (the first budgeted run creates it). Obtain the current version from the read-only budget inspection API or CLI, then pass it as `--expected-version`. Existing ledgers created before versioned policy events were introduced must run this command once, even if the numeric limits are unchanged. Reconfiguration preserves committed and reserved usage, increments the account version and appends a `configure` lifecycle event. It refuses stale versions, pending or outcome-unknown reservations, inconsistent ledger evidence, and limits below already committed usage. Repeating the same successful operation is idempotent. This is a privileged local operator command requiring direct access to the runtime database; no HTTP write endpoint is exposed.

Missing, malformed or corrupt budget configuration/ledger fails closed when budgeting is enabled. If no `--budget-config` is supplied, the worker retains its existing unbudgeted behavior; it does not claim that a budget is enforced.

Spring Host exposes authenticated read-only inspection at `GET /v1/budgets` and `GET /v1/budgets/reservations/{reservationId}`. Both require the dedicated `BUDGET_READ` role, derive tenant scope from the authenticated host principal, recheck active tenant membership, cap pages at 100, and omit provider attempt IDs, fingerprints, prompts and credentials. Cross-tenant reservation lookup returns 404. The local read-only CLI remains available for authorized operators. Direct Agent Console budget configuration and an explicit operator policy-change workflow remain separate follow-up acceptance work.
