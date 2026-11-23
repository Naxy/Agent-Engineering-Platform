"""LLM provider abstraction and a standard-library OpenAI-compatible client."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any, Protocol

from agent_engineering.models import Message, ToolCall


class LLMProvider(Protocol):
    """Minimal interface required by the Agent loop."""

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        """Return the next assistant message."""


class ProviderError(RuntimeError):
    """Raised when a provider request or response is invalid."""


class OpenAICompatibleChatClient:
    """Chat Completions client compatible with OpenAI-style endpoints.

    Credentials are read at runtime and must never be committed to the repository.
    The client intentionally uses urllib so the first milestone has no runtime
    third-party dependencies.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key or os.getenv("LLM_API_KEY")
        self.base_url = (
            base_url or os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self.model = model or os.getenv("LLM_MODEL")
        self.timeout = timeout
        if not self.api_key:
            raise ValueError("LLM_API_KEY is required")
        if not self.model:
            raise ValueError("LLM_MODEL is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [self._serialize_message(message) for message in messages],
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"

        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise ProviderError(f"LLM provider returned HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ProviderError(f"LLM provider request failed: {exc}") from exc

        try:
            raw_message = body["choices"][0]["message"]
            tool_calls = tuple(
                ToolCall(
                    id=item["id"],
                    name=item["function"]["name"],
                    arguments=json.loads(item["function"]["arguments"]),
                )
                for item in raw_message.get("tool_calls", [])
            )
            return Message(
                role="assistant",
                content=raw_message.get("content"),
                tool_calls=tool_calls,
            )
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ProviderError("LLM provider returned an unsupported response shape") from exc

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
