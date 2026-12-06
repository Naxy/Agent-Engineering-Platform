from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_engineering.async_chat_completions import AsyncOpenAICompatibleChatClient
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
        self.response = response or FakeResponse({"choices": [{"message": {"content": "ok"}}]})
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    async def post(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        await asyncio.sleep(0)
        return self.response

    async def aclose(self) -> None:
        self.closed = True


def test_async_chat_client_posts_chat_completions_and_parses_tool_call() -> None:
    http = FakeAsyncHTTPClient(
        FakeResponse(
            {
                "usage": {
                    "prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28,
                    "prompt_tokens_details": {"cached_tokens": 5},
                    "completion_tokens_details": {"reasoning_tokens": 3},
                },
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "multiply",
                                        "arguments": '{"left": 23, "right": 19}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        )
    )
    provider = AsyncOpenAICompatibleChatClient(
        api_key="test-key",
        base_url="https://example.test/v1/",
        model="qwen-plus",
        http_client=http,
    )
    response = asyncio.run(
        provider.complete(
            [Message(role="user", content="multiply")],
            [
                {
                    "type": "function",
                    "function": {
                        "name": "multiply",
                        "description": "Multiply integers",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        )
    )

    request = http.calls[0]
    assert request["url"] == "https://example.test/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer test-key"
    assert request["timeout"] == 60.0
    assert request["json"]["messages"] == [{"role": "user", "content": "multiply"}]
    assert request["json"]["tools"][0]["function"]["name"] == "multiply"
    assert request["json"]["tool_choice"] == "auto"
    assert response.usage == TokenUsage(20, 8, 28, 5, 3)
    assert response.tool_calls == (
        ToolCall(id="call-1", name="multiply", arguments={"left": 23, "right": 19}),
    )


@pytest.mark.parametrize(
    ("usage", "expected"),
    [(None, TokenUsage()), ({"input_tokens": 12}, TokenUsage(input_tokens=12))],
)
def test_compatible_gateway_usage(usage, expected) -> None:
    http = FakeAsyncHTTPClient(FakeResponse({
        "choices": [{"message": {"content": "ok"}}], "usage": usage,
    }))
    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", base_url="https://gateway.test/v1", http_client=http,
    )
    assert asyncio.run(provider.complete([])).usage == expected


def test_chat_output_limit_rejects_incomplete_response_with_usage() -> None:
    http = FakeAsyncHTTPClient(FakeResponse({
        "choices": [{"finish_reason": "length", "message": {"content": "partial"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 32},
    }))
    provider = AsyncOpenAICompatibleChatClient(api_key="key", model="model", http_client=http)
    with pytest.raises(ProviderError, match="incomplete") as error:
        asyncio.run(provider.complete_with_output_limit([], [], max_output_tokens=32))
    assert http.calls[0]["json"]["max_completion_tokens"] == 32
    assert error.value.usage == TokenUsage(7, 32)


def test_async_chat_client_serializes_assistant_and_tool_messages() -> None:
    http = FakeAsyncHTTPClient()
    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", http_client=http
    )
    messages = [
        Message(role="assistant", tool_calls=(ToolCall("c1", "lookup", {"id": 7}),)),
        Message(role="tool", tool_call_id="c1", name="lookup", content='{"ok": true}'),
    ]

    asyncio.run(provider.complete(messages))

    assert http.calls[0]["json"]["messages"] == [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": '{"id": 7}'},
                }
            ],
        },
        {
            "role": "tool",
            "content": '{"ok": true}',
            "tool_call_id": "c1",
            "name": "lookup",
        },
    ]


def test_async_chat_client_parses_text_and_closes_owned_client() -> None:
    http = FakeAsyncHTTPClient(
        FakeResponse({"choices": [{"message": {"content": "hello"}}]})
    )
    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", http_client=http
    )

    assert asyncio.run(provider.complete([Message(role="user", content="hi")])).content == "hello"
    asyncio.run(provider.aclose())
    assert http.closed is False


def test_async_chat_client_preserves_task_cancellation() -> None:
    class CancelledHTTPClient:
        async def post(self, url: str, **kwargs: Any) -> FakeResponse:
            raise asyncio.CancelledError

    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", http_client=CancelledHTTPClient()
    )

    async def run() -> None:
        with pytest.raises(asyncio.CancelledError):
            await provider.complete([Message(role="user", content="hi")])

    asyncio.run(run())


def test_async_chat_client_wraps_http_errors() -> None:
    class FailedHTTPClient:
        async def post(self, url: str, **kwargs: Any) -> FakeResponse:
            raise OSError("connection refused")

    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", http_client=FailedHTTPClient()
    )

    async def run() -> None:
        with pytest.raises(ProviderError, match="connection refused"):
            await provider.complete([Message(role="user", content="hi")])

    asyncio.run(run())


def test_async_chat_client_validates_configuration_and_response() -> None:
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        AsyncOpenAICompatibleChatClient(api_key="", model="model")
    with pytest.raises(ValueError, match="DASHSCOPE_MODEL"):
        AsyncOpenAICompatibleChatClient(api_key="key", model="")
    with pytest.raises(ValueError, match="timeout"):
        AsyncOpenAICompatibleChatClient(api_key="key", model="model", timeout=float("inf"))

    http = FakeAsyncHTTPClient(
        FakeResponse({"choices": [{"message": {"tool_calls": [
            {"id": "bad", "function": {"name": "x", "arguments": "[]"}}
        ]}}]})
    )
    provider = AsyncOpenAICompatibleChatClient(
        api_key="key", model="model", http_client=http
    )

    async def run() -> None:
        with pytest.raises(ProviderError, match="unsupported response shape"):
            await provider.complete([Message(role="user", content="hi")])

    asyncio.run(run())


def test_async_chat_client_supports_dashscope_environment_names(monkeypatch) -> None:
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dash-key")
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://dashscope.example/v1")
    monkeypatch.setenv("DASHSCOPE_MODEL", "qwen-plus")
    provider = AsyncOpenAICompatibleChatClient(http_client=FakeAsyncHTTPClient())

    assert provider.api_key == "dash-key"
    assert provider.base_url == "https://dashscope.example/v1"
    assert provider.model == "qwen-plus"
