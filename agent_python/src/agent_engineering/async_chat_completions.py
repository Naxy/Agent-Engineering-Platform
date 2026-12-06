"""Native async client for OpenAI-compatible Chat Completions APIs."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Sequence
from typing import Any

from agent_engineering.models import Message, ToolCall
from agent_engineering.provider import ProviderError
from agent_engineering.token_usage import normalize_openai_usage


class AsyncOpenAICompatibleChatClient:
    """Async Chat Completions client for OpenAI-compatible model gateways.

    Supports DashScope, generic LLM_* settings, and OpenAI environment variables.
    The HTTP transport is backed by the optional httpx dependency.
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
        self.api_key = (
            api_key
            or os.getenv("DASHSCOPE_API_KEY")
            or os.getenv("LLM_API_KEY")
            or os.getenv("OPENAI_API_KEY")
        )
        self.base_url = (
            base_url
            or os.getenv("DASHSCOPE_BASE_URL")
            or os.getenv("LLM_BASE_URL")
            or os.getenv("OPENAI_BASE_URL")
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self.model = (
            model
            or os.getenv("DASHSCOPE_MODEL")
            or os.getenv("LLM_MODEL")
            or os.getenv("OPENAI_MODEL")
        )
        self.timeout = timeout
        self._client = http_client
        self._owns_client = http_client is None

        if not self.api_key:
            raise ValueError(
                "DASHSCOPE_API_KEY, LLM_API_KEY, or OPENAI_API_KEY is required"
            )
        if not self.model:
            raise ValueError("DASHSCOPE_MODEL, LLM_MODEL, or OPENAI_MODEL is required")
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
        """Send one Chat Completions request without blocking the event loop."""
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._serialize_message(message) for message in messages],
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        if max_output_tokens is not None:
            if type(max_output_tokens) is not int or max_output_tokens < 1:
                raise ValueError("max_output_tokens must be a positive integer")
            payload["max_completion_tokens"] = max_output_tokens

        try:
            response = await self._get_client().post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
            )
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            if isinstance(exc, ProviderError):
                raise
            # CancelledError derives from BaseException and intentionally propagates.
            raise ProviderError(f"Chat Completions request failed: {exc}") from exc

        try:
            usage = normalize_openai_usage(body.get("usage"), chat_completions=True)
            choice = body["choices"][0]
            if max_output_tokens is not None and choice.get("finish_reason") == "length":
                raise ProviderError("Chat Completions returned an incomplete response", usage=usage)
            raw_message = choice["message"]
            tool_calls = tuple(
                ToolCall(
                    id=item["id"],
                    name=item["function"]["name"],
                    arguments=self._parse_arguments(item["function"]["arguments"]),
                )
                for item in raw_message.get("tool_calls", [])
            )
            content = raw_message.get("content")
            if isinstance(content, list):
                content = "".join(
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") in {"text", "output_text"}
                )
            if content is not None and not isinstance(content, str):
                raise TypeError("assistant content must be a string or null")
            return Message(
                role="assistant",
                content=content,
                tool_calls=tool_calls,
                usage=usage,
            )
        except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            raise ProviderError(
                "Chat Completions API returned an unsupported response shape"
            ) from exc

    async def complete_with_output_limit(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]], *,
        max_output_tokens: int,
    ) -> Message:
        return await self.complete(messages, tools, max_output_tokens=max_output_tokens)

    @staticmethod
    def _parse_arguments(value: str | dict[str, Any]) -> dict[str, Any]:
        parsed = json.loads(value) if isinstance(value, str) else value
        if not isinstance(parsed, dict):
            raise TypeError("tool arguments must decode to a JSON object")
        return parsed

    @staticmethod
    def _serialize_message(message: Message) -> dict[str, Any]:
        result: dict[str, Any] = {"role": message.role}
        if message.content is not None:
            result["content"] = message.content
        if message.tool_call_id:
            result["tool_call_id"] = message.tool_call_id
        if message.name:
            result["name"] = message.name
        if message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in message.tool_calls
            ]
        return result

    async def aclose(self) -> None:
        """Close the internally-created HTTP client, if any."""
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> AsyncOpenAICompatibleChatClient:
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
                    "AsyncOpenAICompatibleChatClient requires the optional "
                    "'async-openai' dependency; install agent-engineering-platform"
                    "[async-openai]"
                ) from exc
            self._client = httpx.AsyncClient()
        return self._client
