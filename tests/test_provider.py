from __future__ import annotations

import io
import json
import urllib.error
from collections.abc import Sequence
from typing import Any

import pytest

from agent_engineering.models import Message, ToolCall
from agent_engineering.provider import (
    OpenAICompatibleChatClient,
    OpenAIResponsesClient,
    ProviderError,
)


class FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def __enter__(self) -> FakeHTTPResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload).encode("utf-8")


def test_responses_client_parses_function_call(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_urlopen(request: Any, timeout: float) -> FakeHTTPResponse:
        captured["url"] = request.full_url
        captured["headers"] = request.headers
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeHTTPResponse(
            {
                "output": [
                    {
                        "type": "function_call",
                        "call_id": "call_123",
                        "name": "lookup",
                        "arguments": '{"key": "status"}',
                    }
                ]
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")
    response = client.complete(
        [Message(role="user", content="Check status")],
        [
            {
                "type": "function",
                "function": {
                    "name": "lookup",
                    "description": "Look up a value",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
    )

    assert captured["url"] == "https://api.openai.com/v1/responses"
    assert captured["headers"]["Authorization"] == "Bearer test-key"
    assert captured["payload"]["store"] is False
    assert captured["payload"]["input"] == [{"role": "user", "content": "Check status"}]
    assert captured["payload"]["tools"][0]["name"] == "lookup"
    assert response.tool_calls == (
        ToolCall(id="call_123", name="lookup", arguments={"key": "status"}),
    )


def test_responses_client_parses_final_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: Any, timeout: float) -> FakeHTTPResponse:
        return FakeHTTPResponse(
            {
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {"type": "output_text", "text": "Hello"},
                            {"type": "output_text", "text": " from OpenAI"},
                        ],
                    }
                ]
            }
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")

    response = client.complete([Message(role="user", content="Say hello")])

    assert response.content == "Hello from OpenAI"
    assert response.tool_calls == ()


def test_responses_client_serializes_tool_round_trip() -> None:
    messages: Sequence[Message] = [
        Message(role="system", content="Be helpful"),
        Message(role="user", content="Find status"),
        Message(
            role="assistant",
            tool_calls=(ToolCall(id="call_1", name="lookup", arguments={"key": "status"}),),
        ),
        Message(role="tool", tool_call_id="call_1", name="lookup", content='"ready"'),
    ]

    client = OpenAIResponsesClient(api_key="test-key", model="test-model")
    client._response_items_by_call_id["call_1"] = [
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {
            "type": "function_call",
            "call_id": "call_1",
            "name": "lookup",
            "arguments": '{"key": "status"}',
        },
    ]

    serialized = client._serialize_input(messages)

    assert serialized[0] == {"role": "system", "content": "Be helpful"}
    assert serialized[2]["type"] == "reasoning"
    assert serialized[3]["type"] == "function_call"
    assert serialized[4] == {
        "type": "function_call_output",
        "call_id": "call_1",
        "output": '"ready"',
    }


def test_responses_client_requires_credentials_and_model() -> None:
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        OpenAIResponsesClient(api_key="", model="test-model")
    with pytest.raises(ValueError, match="OPENAI_MODEL"):
        OpenAIResponsesClient(api_key="test-key", model="")


def test_responses_client_rejects_invalid_response(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: Any, timeout: float) -> FakeHTTPResponse:
        return FakeHTTPResponse({"unexpected": []})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")

    with pytest.raises(ProviderError, match="unsupported Responses API shape"):
        client.complete([Message(role="user", content="Hello")])


def test_chat_client_reads_llm_variables_with_openai_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    client = OpenAICompatibleChatClient()

    assert client.api_key == "openai-key"
    assert client.base_url == "https://open.bigmodel.cn/api/paas/v4"
    assert client.model == "test-model"


def test_chat_client_prefers_llm_variables_over_openai_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "llm-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("LLM_MODEL", "llm-model")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://open.bigmodel.cn/api/paas/v4")
    monkeypatch.setenv("OPENAI_MODEL", "openai-model")

    client = OpenAICompatibleChatClient()

    assert client.api_key == "llm-key"
    assert client.base_url == "https://api.openai.com/v1"
    assert client.model == "llm-model"


def test_responses_provider_state_survives_export_and_import() -> None:
    original = OpenAIResponsesClient(api_key="test-key", model="test-model")
    original._response_items_by_call_id["call_1"] = [
        {"type": "reasoning", "id": "rs_1", "summary": []},
        {"type": "function_call", "call_id": "call_1", "name": "lookup", "arguments": "{}"},
    ]

    exported = original.export_state()
    restored = OpenAIResponsesClient(api_key="test-key", model="test-model")
    restored.import_state(exported)

    assert restored.export_state() == exported
    exported["response_items_by_call_id"]["call_1"][0]["id"] = "mutated"
    assert restored.export_state()["response_items_by_call_id"]["call_1"][0]["id"] == "rs_1"


def test_responses_provider_rejects_unknown_state_version() -> None:
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")
    with pytest.raises(ProviderError, match="state version"):
        client.import_state({"version": 99, "response_items_by_call_id": {}})


def test_responses_client_classifies_rate_limit_as_retryable(monkeypatch):
    def rate_limited(request: Any, timeout: float):
        raise urllib.error.HTTPError(
            request.full_url,
            429,
            "Too Many Requests",
            hdrs=None,
            fp=io.BytesIO(b"error"),
        )

    monkeypatch.setattr("urllib.request.urlopen", rate_limited)
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")

    with pytest.raises(ProviderError) as captured:
        client.complete([Message(role="user", content="Hello")])

    assert captured.value.retryable is True
    assert captured.value.failure_category == "rate_limited"


def test_responses_client_does_not_retry_client_authentication_errors(monkeypatch):
    def unauthorized(request: Any, timeout: float):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            hdrs=None,
            fp=io.BytesIO(b"error"),
        )

    monkeypatch.setattr("urllib.request.urlopen", unauthorized)
    client = OpenAIResponsesClient(api_key="test-key", model="test-model")

    with pytest.raises(ProviderError) as captured:
        client.complete([Message(role="user", content="Hello")])

    assert captured.value.retryable is False
    assert captured.value.failure_category is None
