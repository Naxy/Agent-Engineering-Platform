from __future__ import annotations

import asyncio

import pytest

from agent_engineering.async_tools import AsyncFunctionTool, AsyncToolRegistry
from agent_engineering.tools import ToolError


def make_tool(handler):
    return AsyncFunctionTool(
        name="add",
        description="Add two integers",
        parameters={
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
            "additionalProperties": False,
        },
        handler=handler,
    )


def test_register_and_await_async_tool() -> None:
    async def add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    registry = AsyncToolRegistry()
    registry.register(make_tool(add))
    assert asyncio.run(registry.execute("add", {"a": 2, "b": 3})) == 5


def test_sync_handler_is_rejected_at_registration() -> None:
    registry = AsyncToolRegistry()
    with pytest.raises(ValueError, match="async callable"):
        registry.register(make_tool(lambda a, b: a + b))


def test_unknown_tool_is_rejected() -> None:
    registry = AsyncToolRegistry()
    with pytest.raises(ToolError, match="unknown tool"):
        asyncio.run(registry.execute("missing", {}))


def test_required_arguments_are_checked() -> None:
    async def add(a: int, b: int) -> int:
        return a + b
    registry = AsyncToolRegistry()
    registry.register(make_tool(add))
    with pytest.raises(ToolError, match="missing required"):
        asyncio.run(registry.execute("add", {"a": 1}))


def test_argument_types_are_checked() -> None:
    async def add(a: int, b: int) -> int:
        return a + b
    registry = AsyncToolRegistry()
    registry.register(make_tool(add))
    with pytest.raises(ToolError, match="must be an integer"):
        asyncio.run(registry.execute("add", {"a": True, "b": 2}))


def test_allowlist_is_enforced() -> None:
    async def add(a: int, b: int) -> int:
        return a + b
    registry = AsyncToolRegistry()
    registry.register(make_tool(add))
    with pytest.raises(ToolError, match="not allowed by run policy"):
        asyncio.run(registry.execute("add", {"a": 1, "b": 2}, allowed_names=set()))


def test_asyncio_cancellation_is_propagated() -> None:
    async def wait_forever(a: int, b: int) -> int:
        await asyncio.Event().wait()
        return a + b

    async def run() -> None:
        registry = AsyncToolRegistry()
        registry.register(make_tool(wait_forever))
        task = asyncio.create_task(registry.execute("add", {"a": 1, "b": 2}))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
