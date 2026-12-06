from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_engineering.async_openai import AsyncOpenAIResponsesClient
from agent_engineering.models import Message, ToolCall
from agent_engineering.provider import ProviderError
from agent_engineering.token_usage import TokenUsage


class FakeResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.body


class FakeAsyncHTTPClient:
    def __init__(self, response: FakeResponse | None = None) -> None:
        self.response = response or FakeResponse({"output": []})
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        await asyncio.sleep(0)
        return self.response

    async def aclose(self) -> None:
        self.closed = True


def test_async_openai_provider_posts_and_parses_function_call() -> None:
    http = FakeAsyncHTTPClient(
        FakeResponse(
            {
                "usage": {
                    "input_tokens": 20, "output_tokens": 8, "total_tokens": 28,
                    "input_tokens_details": {"cached_tokens": 5},
                    "output_tokens_details": {"reasoning_tokens": 3},
                },
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call-1",
                        "name": "lookup",
                        "arguments": '{"key": "status"}',
                    }
                ]
            }
        )
    )
    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=http,
    )

    response = asyncio.run(
        provider.complete(
            [Message(role="user", content="check")],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "description": "Look up status",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        )
    )

    request = http.calls[0]
    assert request["url"] == "https://api.openai.com/v1/responses"
    assert request["headers"]["Authorization"] == "Bearer test-key"
    assert request["timeout"] == 60.0
    assert request["json"]["store"] is False
    assert request["json"]["tools"][0]["name"] == "lookup"
    assert response.usage == TokenUsage(20, 8, 28, 5, 3)
    assert response.tool_calls == (
        ToolCall(id="call-1", name="lookup", arguments={"key": "status"}),
    )


def test_responses_output_limit_rejects_incomplete_response_with_usage() -> None:
    http = FakeAsyncHTTPClient(FakeResponse({
        "status": "incomplete", "usage": {"input_tokens": 7, "output_tokens": 32}, "output": [],
    }))
    provider = AsyncOpenAIResponsesClient(api_key="key", model="model", http_client=http)
    with pytest.raises(ProviderError, match="incomplete") as error:
        asyncio.run(provider.complete_with_output_limit([], [], max_output_tokens=32))
    assert http.calls[0]["json"]["max_output_tokens"] == 32
    assert error.value.usage == TokenUsage(7, 32)


def test_async_openai_provider_parses_text_and_closes_owned_client() -> None:
    http = FakeAsyncHTTPClient(
        FakeResponse(
            {
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": "hello async"}],
                    }
                ]
            }
        )
    )
    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=http,
    )

    response = asyncio.run(provider.complete([Message(role="user", content="hello")]))

    assert response.content == "hello async"
    # Injected clients are caller-owned and must not be closed by the provider.
    asyncio.run(provider.aclose())
    assert http.closed is False


def test_async_openai_provider_preserves_task_cancellation() -> None:
    class CancelledHTTPClient:
        async def post(self, url: str, **kwargs: Any) -> FakeResponse:
            raise asyncio.CancelledError

    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=CancelledHTTPClient(),
    )

    async def run() -> None:
        with pytest.raises(asyncio.CancelledError):
            await provider.complete([Message(role="user", content="hello")])

    asyncio.run(run())


def test_async_openai_provider_wraps_http_errors() -> None:
    class FailedHTTPClient:
        async def post(self, url: str, **kwargs: Any) -> FakeResponse:
            raise OSError("connection refused")

    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=FailedHTTPClient(),
    )

    async def run() -> None:
        with pytest.raises(ProviderError, match="connection refused"):
            await provider.complete([Message(role="user", content="hello")])

    asyncio.run(run())


def test_async_openai_provider_round_trips_continuation_state() -> None:
    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=FakeAsyncHTTPClient(),
    )
    provider._response_items_by_call_id["call-1"] = [
        {"type": "reasoning", "id": "reason-1"},
        {
            "type": "function_call",
            "call_id": "call-1",
            "name": "lookup",
            "arguments": "{}",
        },
    ]
    restored = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=FakeAsyncHTTPClient(),
    )

    restored.import_state(provider.export_state())
    messages = [
        Message(role="assistant", tool_calls=(ToolCall("call-1", "lookup", {}),)),
        Message(role="tool", tool_call_id="call-1", name="lookup", content='"ready"'),
    ]

    assert restored._serialize_input(messages) == [
        {"type": "reasoning", "id": "reason-1"},
        {
            "type": "function_call",
            "call_id": "call-1",
            "name": "lookup",
            "arguments": "{}",
        },
        {
            "type": "function_call_output",
            "call_id": "call-1",
            "output": '"ready"',
        },
    ]
    exported = provider.export_state()
    exported["response_items_by_call_id"]["call-1"][0]["id"] = "mutated"
    assert restored.export_state()["response_items_by_call_id"]["call-1"][0]["id"] == "reason-1"


def test_async_openai_provider_validates_configuration_and_state() -> None:
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        AsyncOpenAIResponsesClient(api_key="", model="test-model")
    with pytest.raises(ValueError, match="OPENAI_MODEL"):
        AsyncOpenAIResponsesClient(api_key="test-key", model="")
    with pytest.raises(ValueError, match="timeout"):
        AsyncOpenAIResponsesClient(
            api_key="test-key", model="test-model", timeout=float("nan")
        )

    provider = AsyncOpenAIResponsesClient(
        api_key="test-key",
        model="test-model",
        http_client=FakeAsyncHTTPClient(),
    )
    with pytest.raises(ProviderError, match="state version"):
        provider.import_state({"version": 2, "response_items_by_call_id": {}})
