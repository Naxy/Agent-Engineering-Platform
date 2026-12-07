"""Optional native async OpenAI Responses API provider.

The httpx dependency is imported lazily so the core package remains dependency-free.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Sequence
from typing import Any

from agent_engineering.models import Message, ToolCall, parse_tool_arguments
from agent_engineering.provider import ProviderError
from agent_engineering.token_usage import normalize_openai_usage


class AsyncOpenAIResponsesClient:
    """Native async OpenAI Responses API client backed by httpx.

    Install with `pip install agent-engineering-platform[async-openai]`.
    An injected async HTTP client may be supplied for testing or host-managed
    connection pooling. Injected clients remain owned by the caller.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
        http_client: Any | None = None,
    ) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
        self.base_url = (
            base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self.model = model or os.getenv("OPENAI_MODEL") or os.getenv("LLM_MODEL")
        self.timeout = timeout
        self._client = http_client
        self._owns_client = http_client is None
        self._response_items_by_call_id: dict[str, list[dict[str, Any]]] = {}

        if not self.api_key:
            raise ValueError("OPENAI_API_KEY (or LLM_API_KEY) is required")
        if not self.model:
            raise ValueError("OPENAI_MODEL (or LLM_MODEL) is required")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout must be positive")

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] = (),
        *,
        max_output_tokens: int | None = None,
    ) -> Message:
        """Send one Responses API request without blocking the event loop."""
        payload: dict[str, Any] = {
            "model": self.model,
            "input": self._serialize_input(messages),
            "store": False,
        }
        if tools:
            payload["tools"] = [self._serialize_tool(tool) for tool in tools]
        if max_output_tokens is not None:
            if type(max_output_tokens) is not int or max_output_tokens < 1:
                raise ValueError("max_output_tokens must be a positive integer")
            payload["max_output_tokens"] = max_output_tokens

        client = self._get_client()
        try:
            response = await client.post(
                f"{self.base_url}/responses",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            body = response.json()
        except ProviderError:
            raise
        except Exception as exc:
            # asyncio.CancelledError derives from BaseException and deliberately
            # propagates unchanged so callers can distinguish task cancellation.
            raise ProviderError(f"OpenAI async request failed: {exc}") from exc

        try:
            usage = normalize_openai_usage(body.get("usage"))
            if max_output_tokens is not None and body.get("status") == "incomplete":
                raise ProviderError("OpenAI returned an incomplete response", usage=usage)
            output = body["output"]
            text_parts: list[str] = []
            tool_calls: list[ToolCall] = []
            for item in output:
                if item.get("type") == "function_call":
                    call_id = item["call_id"]
                    self._response_items_by_call_id[call_id] = output
                    tool_calls.append(
                        ToolCall(
                            id=call_id,
                            name=item["name"],
                            arguments=parse_tool_arguments(item["arguments"]),
                        )
                    )
                elif item.get("type") == "message":
                    for part in item.get("content", []):
                        if part.get("type") == "output_text":
                            text_parts.append(part["text"])
            return Message(
                role="assistant",
                content="".join(text_parts) or None,
                tool_calls=tuple(tool_calls),
                usage=usage,
            )
        except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            raise ProviderError(
                "OpenAI API returned an unsupported Responses API shape"
            ) from exc

    async def complete_with_output_limit(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]], *,
        max_output_tokens: int,
    ) -> Message:
        return await self.complete(messages, tools, max_output_tokens=max_output_tokens)

    def export_state(self) -> dict[str, Any]:
        """Return JSON-serializable provider continuation data."""
        return {
            "version": 1,
            "response_items_by_call_id": self._response_items_by_call_id,
        }

    def import_state(self, state: dict[str, Any]) -> None:
        """Restore continuation data from a compatible checkpoint."""
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ProviderError("unsupported OpenAI async provider state version")
        items = state.get("response_items_by_call_id")
        if not isinstance(items, dict) or any(
            not isinstance(key, str) or not isinstance(value, list)
            for key, value in items.items()
        ):
            raise ProviderError("invalid OpenAI async provider state")
        try:
            self._response_items_by_call_id = json.loads(
                json.dumps(items, ensure_ascii=False)
            )
        except (TypeError, ValueError) as exc:
            raise ProviderError("provider state must be JSON serializable") from exc

    async def aclose(self) -> None:
        """Close the internally-created HTTP client, if any."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> AsyncOpenAIResponsesClient:
        self._get_client()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        await self.aclose()

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import httpx
            except ImportError as exc:
                raise RuntimeError(
                    "AsyncOpenAIResponsesClient requires the optional 'async-openai' "
                    "dependency; install agent-engineering-platform[async-openai]"
                ) from exc
            self._client = httpx.AsyncClient()
        return self._client

    def _serialize_input(self, messages: Sequence[Message]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "tool":
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": message.content or "",
                    }
                )
                continue

            if message.role == "assistant" and message.tool_calls:
                original_output = self._response_items_by_call_id.get(
                    message.tool_calls[0].id
                )
                if original_output is not None:
                    items.extend(original_output)
                    continue

            if message.content is not None:
                items.append({"role": message.role, "content": message.content})
            if message.role == "assistant":
                for call in message.tool_calls:
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": call.id,
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        }
                    )
        return items

    @staticmethod
    def _serialize_tool(tool: dict[str, Any]) -> dict[str, Any]:
        function = tool.get("function", tool)
        return {
            "type": "function",
            "name": function["name"],
            "description": function.get("description", ""),
            "parameters": function["parameters"],
        }
