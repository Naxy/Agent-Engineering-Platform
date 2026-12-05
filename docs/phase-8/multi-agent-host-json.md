# Phase 8.4 · Multi-Agent JSON Host Interface

This slice exposes the existing durable Multi-Agent coordinator through a versioned,
host-authorized JSON boundary. It does not add a network listener. The embedding host
owns authentication, transport, database selection, role construction, and process
lifecycle.

## Operations

All requests use this envelope:

```json
{"version":1,"id":"request-1","method":"status","params":{"execution_id":"multi-agent:v1:..."}}
```

Supported methods:

| Method | Required permission | Behavior |
| --- | --- | --- |
| `submit` | `submit` | Persist a pending TaskPlan and its task-to-role assignments. Does not execute roles. |
| `resume` | `resume` | Resume available work for an existing execution ID. |
| `status` | `status` | Return aggregate scheduler state without claiming work or exposing task payloads. |
| `report` | `report` | Return committed task results and bounded failure diagnostics. |

Responses echo the request ID and protocol version. Errors use stable codes:
`invalid_request`, `unsupported_version`, `unknown_method`, `forbidden`,
`invalid_params`, `not_found`, `request_too_large`, and `internal_error`.

## Authorization boundary

The host constructs `MultiAgentHostPrincipal` only after authenticating the caller.
The principal supplies an immutable actor label, method permissions, and allowed role
names. These values are never read from request JSON. The coordinator's role registry
is also constructed by trusted host code; the request can select only a role that is
both allowed by the principal and registered by the host.

The adapter accepts only a source plan definition: task IDs, titles, descriptions,
dependencies, and acceptance criteria. Execution state, task results, errors, role
instructions, model/provider configuration, database paths, and worker identity cannot
be supplied by the caller. The coordinator remains responsible for validating DAG
structure, assignment completeness, registered role names, execution ID binding,
and persistence.

The request body is limited to 160 KiB. Duplicate JSON keys, non-finite numbers,
unknown fields, malformed UTF-8, unsupported versions, and oversized JSON Lines
frames are rejected. The JSON Lines stream is supplied and owned by the host; this
module does not open sockets or authenticate network clients.

## Data exposure

`status` returns aggregate counts only. `report` returns persisted role results and
failure diagnostics, so hosts should grant it only to principals permitted to view
those results. The adapter does not add a new report redaction layer. The host must
apply tenant/repository isolation before constructing the coordinator and selecting
its SQLite database.

## Example integration

Construct the coordinator with host-owned role implementations, then create the
principal from the host's authenticated identity and policy:

```python
principal = MultiAgentHostPrincipal(
    actor="service-user",
    permissions=frozenset({"submit", "resume", "status", "report"}),
    allowed_roles=frozenset({"researcher", "reviewer"}),
)
adapter = MultiAgentHostJsonAdapter(coordinator)
response = await adapter.handle(request_bytes, principal)
```

For a process boundary, the host may call `serve_json_lines` with binary streams
that it created and supervises. The adapter uses a bounded frame size and does not
own the child process.

## Acceptance

`tests/test_multi_agent_host_json.py` covers submit/status/report/resume, role
authorization, method authorization, spoofed and unknown fields, invalid task state,
duplicate JSON keys, unknown methods, and oversized JSON Lines termination.

The adapter is synchronous-coordinator compatible through `asyncio.to_thread`.
It does not yet provide a Java relay, HTTP server, distributed database, global
multi-host concurrency quota, or network authentication. Those remain host/platform
responsibilities and separate future slices.
