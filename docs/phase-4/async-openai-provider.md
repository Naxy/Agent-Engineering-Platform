# Optional Async OpenAI Responses Provider

The core package keeps its provider contracts independent of third-party HTTP
libraries. The native async OpenAI Responses API client is an optional adapter.

## Install

```bash
pip install "agent-engineering-platform[async-openai]"
```

## Use with AsyncAgent

```python
import asyncio

from agent_engineering import (
    AsyncAgent,
    AsyncOpenAIResponsesClient,
    AsyncToolRegistry,
)


async def main() -> None:
    async with AsyncOpenAIResponsesClient(model="gpt-4.1-mini") as provider:
        agent = AsyncAgent(provider=provider, tools=AsyncToolRegistry())
        result = await agent.run_with_result("Say hello")
        print(result.output)


asyncio.run(main())
```

Configure `OPENAI_API_KEY` and `OPENAI_MODEL` in the environment, or pass
credentials and model explicitly. The client defaults to the OpenAI API base URL
and supports `OPENAI_BASE_URL` for compatible gateways.

## Lifecycle and cancellation

The provider uses `httpx.AsyncClient` and awaits the HTTP request directly. Use
the async context manager or call `await provider.aclose()` to close a client
created internally. If a client is injected, its lifecycle remains owned by the
caller.

HTTP timeout is a per-request timeout. It is not the total Agent run deadline.
`asyncio.Task.cancel()` propagates through the awaited HTTP operation; the
provider does not swallow task cancellation. A cancelled request may have been
received by the remote service, so callers must not infer remote non-execution
from local cancellation alone.

## Checkpoint continuation state

The Responses API may return reasoning and other output items needed to continue
a tool-calling turn. The provider retains those items by tool call ID and exposes
versioned `export_state()` / `import_state()` methods so AsyncAgent checkpoints
can preserve that continuation data. As with the synchronous provider, treat
checkpoint provider state as operational data and protect it with the same
storage access controls as conversation checkpoints.

## Scope

This adapter implements the Responses API only. It does not add streaming,
automatic retries, background mode, or implicit retries after cancellation.
The core package can still be installed and imported without `httpx`; the
dependency is loaded lazily when the adapter creates its own HTTP client.

Both asynchronous OpenAI clients expose response-level tokens via
[`Message.usage`](../phase-8/provider-token-usage.md).
