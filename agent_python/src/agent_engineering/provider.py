"""LLM provider abstractions and HTTP clients for OpenAI APIs."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Sequence
from typing import Any, Protocol

from agent_engineering.models import Message, ToolCall, parse_tool_arguments
from agent_engineering.token_usage import TokenUsage, normalize_openai_usage


class LLMProvider(Protocol):
    """Minimal interface required by the Agent loop."""

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        """Return the next assistant message."""


class AsyncLLMProvider(Protocol):
    """Native asynchronous provider contract used by AsyncAgent."""

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        """Return the next assistant message without blocking the event loop."""


class OutputLimitedAsyncProvider(AsyncLLMProvider, Protocol):
    """Optional contract used when AsyncAgent is configured to limit output."""

    async def complete_with_output_limit(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
        *,
        max_output_tokens: int,
    ) -> Message:
        """Request a provider-enforced limit for this completion."""


class ProviderError(RuntimeError):
    """Raised when a provider request or response is invalid."""

    def __init__(
        self,
        *args: object,
        usage: TokenUsage | None = None,
        retryable: bool = False,
        failure_category: str | None = None,
    ) -> None:
        super().__init__(*args)
        if type(retryable) is not bool:
            raise TypeError("retryable must be a boolean")
        self.usage = usage
        self.retryable = retryable
        self.failure_category = failure_category


class OpenAIResponsesClient:
    """OpenAI Responses API client using only the Python standard library."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = api_key or os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
        self.base_url = (
            base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        ).rstrip("/")
        self.model = model or os.getenv("OPENAI_MODEL") or os.getenv("LLM_MODEL")
        self.timeout = timeout
        self._response_items_by_call_id: dict[str, list[dict[str, Any]]] = {}
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY (or LLM_API_KEY) is required")
        if not self.model:
            raise ValueError("OPENAI_MODEL (or LLM_MODEL) is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")

    def export_state(self) -> dict[str, Any]:
        """Return JSON-serializable continuation data needed after a process restart."""
        return {
            "version": 1,
            "response_items_by_call_id": self._response_items_by_call_id,
        }

    def import_state(self, state: dict[str, Any]) -> None:
        """Restore continuation data exported by this provider implementation."""
        if state.get("version") != 1:
            raise ProviderError("unsupported OpenAI Responses provider state version")
        items = state.get("response_items_by_call_id")
        if not isinstance(items, dict) or any(
            not isinstance(key, str) or not isinstance(value, list)
            for key, value in items.items()
        ):
            raise ProviderError("invalid OpenAI Responses provider state")
        # Round-trip through JSON to detach caller-owned mutable structures and
        # ensure the checkpoint contains only serializable API output items.
        self._response_items_by_call_id = json.loads(json.dumps(items, ensure_ascii=False))

    def complete(
        self, messages: Sequence[Message], tools: Sequence[dict[str, Any]] = ()
    ) -> Message:
        payload: dict[str, Any] = {
            "model": self.model,
            "input": self._serialize_input(messages),
            "store": False,
        }
        if tools:
            payload["tools"] = [self._serialize_tool(tool) for tool in tools]

        request = urllib.request.Request(
            f"{self.base_url}/responses",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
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
            retryable = exc.code == 429 or 500 <= exc.code < 600
            category = (
                "rate_limited" if exc.code == 429
                else "provider_unavailable" if retryable else None
            )
            raise ProviderError(
                f"OpenAI API returned HTTP {exc.code}: {detail}",
                retryable=retryable,
                failure_category=category,
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            reason = getattr(exc, "reason", None)
            timed_out = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError)
            raise ProviderError(
                f"OpenAI API request failed: {type(exc).__name__}",
                retryable=True,
                failure_category="provider_timeout" if timed_out else "provider_unavailable",
            ) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError("OpenAI API returned invalid JSON") from exc

        try:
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
                usage=normalize_openai_usage(body.get("usage")),
            )
        except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            raise ProviderError("OpenAI API returned an unsupported Responses API shape") from exc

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
                    # Preserve reasoning and other provider output items required
                    # to continue a Responses API tool-calling turn.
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


class OpenAICompatibleChatClient:
    """Chat Completions client for providers exposing OpenAI-style endpoints.

    For new OpenAI integrations, prefer OpenAIResponsesClient.

    Environment variables: LLM_API_KEY / LLM_BASE_URL / LLM_MODEL take priority;
    OPENAI_API_KEY / OPENAI_BASE_URL / OPENAI_MODEL are accepted as fallbacks so
    that OpenAI-style providers without a Responses API (for example BigModel)
    can share the same .env file.
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key or os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY")
        self.base_url = (
            base_url
            or os.getenv("LLM_BASE_URL")
            or os.getenv("OPENAI_BASE_URL")
            or "https://api.openai.com/v1"
        ).rstrip("/")
        self.model = model or os.getenv("LLM_MODEL") or os.getenv("OPENAI_MODEL")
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
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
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
            retryable = exc.code == 429 or 500 <= exc.code < 600
            category = (
                "rate_limited" if exc.code == 429
                else "provider_unavailable" if retryable else None
            )
            raise ProviderError(
                f"LLM provider returned HTTP {exc.code}: {detail}",
                retryable=retryable,
                failure_category=category,
            ) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            reason = getattr(exc, "reason", None)
            timed_out = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError)
            raise ProviderError(
                f"LLM provider request failed: {type(exc).__name__}",
                retryable=True,
                failure_category="provider_timeout" if timed_out else "provider_unavailable",
            ) from exc
        except json.JSONDecodeError as exc:
            raise ProviderError("LLM provider returned invalid JSON") from exc

        try:
            raw_message = body["choices"][0]["message"]
            tool_calls = tuple(
                ToolCall(
                    id=item["id"],
                    name=item["function"]["name"],
                    arguments=parse_tool_arguments(item["function"]["arguments"]),
                )
                for item in raw_message.get("tool_calls", [])
            )
            return Message(
                role="assistant",
                content=raw_message.get("content"),
                tool_calls=tool_calls,
                usage=normalize_openai_usage(body.get("usage"), chat_completions=True),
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
