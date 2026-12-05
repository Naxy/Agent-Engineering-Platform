# Phase 8.6.3 · Provider Token Usage

Providers still return an assistant `Message`. Its optional `usage` carries
one immutable `TokenUsage` per completion. Legacy providers can omit the field.
The synchronous and asynchronous Responses and Chat Completions clients populate
it without including it in subsequent prompts or conversation checkpoints.

Responses uses `input_tokens` and `output_tokens`. Chat Completions uses
`prompt_tokens` and `completion_tokens`. The endpoint's native keys take
precedence when a compatible gateway sends both sets. Cached and reasoning
tokens are already included in their respective parent counts. The reported
total is retained only when consistent with the available counts.

Counts are non-negative integers or `None`. Zero is a reported count.
`usage_available` indicates that at least one count is available. `status`
is `known` when both input and output are present, `partial` when only some
counts are present, `missing` when no counts are reported, and `invalid`
when one or more fields are malformed or inconsistent. Invalid fields are
listed in `invalid_fields`. Unaffected measurements remain usable.
Missing totals and missing input/output splits are never inferred.

With a ResourceBudget, AsyncAgent reserves one request and the configured
`input_token_estimate` and `output_token_estimate` before each call. Settlement
uses each reported count and retains that dimension's estimate if the count
is unknown. Exceptions and cancellation during the provider call use the full
estimate and count the attempt. Budget snapshots expose unknown input and
output request counts even when estimates default to zero. A positive estimate
enables preflight token protection. With a zero estimate, token caps react to
reported usage and can be exceeded by an individual request.
