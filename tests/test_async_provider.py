import inspect

from agent_engineering.models import Message
from agent_engineering.provider import AsyncLLMProvider


def test_async_provider_protocol_accepts_native_async_implementation() -> None:
    class FakeAsyncProvider:
        async def complete(self, messages, tools=()):
            return Message(role="assistant", content="async response")

    provider: AsyncLLMProvider = FakeAsyncProvider()
    assert inspect.iscoroutinefunction(provider.complete)
