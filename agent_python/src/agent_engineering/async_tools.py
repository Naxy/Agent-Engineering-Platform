"""Native asynchronous function tools and registry.

Handlers are validated as coroutine functions at registration and awaited exactly once.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import Any

from agent_engineering.execution import ToolExecutionContext
from agent_engineering.external_tools import ExternalToolBinding
from agent_engineering.tools import ToolError, _validate_tool_arguments


def _is_async_callable(handler: object) -> bool:
    return callable(handler) and (
        inspect.iscoroutinefunction(handler)
        or inspect.iscoroutinefunction(type(handler).__call__)
    )


@dataclass(frozen=True, slots=True)
class AsyncFunctionTool:
    """A tool whose handler is a genuine asynchronous callable."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Awaitable[Any]]
    context_handler: (
        Callable[[ToolExecutionContext, dict[str, Any]], Awaitable[Any]] | None
    ) = None
    external: ExternalToolBinding | None = None

    def to_provider_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class AsyncToolRegistry:
    """In-memory registry that awaits explicitly asynchronous tool handlers."""

    def __init__(self) -> None:
        self._tools: dict[str, AsyncFunctionTool] = {}

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def register(self, tool: AsyncFunctionTool) -> None:
        if not tool.name or not tool.name.replace("_", "").isalnum():
            raise ValueError("tool name must contain only letters, digits, and underscores")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        if not _is_async_callable(tool.handler):
            raise ValueError("async tool handler must be an async callable")
        if tool.context_handler is not None and not _is_async_callable(tool.context_handler):
            raise ValueError("async context_handler must be an async callable")
        if tool.external is not None and (
            not isinstance(tool.external, ExternalToolBinding) or tool.context_handler is not None
        ):
            raise ValueError("external tools require an unambiguous external binding")
        self._tools[tool.name] = tool

    def external_binding(
        self, name: str, arguments: dict[str, Any], allowed_names: Collection[str] | None,
    ) -> ExternalToolBinding | None:
        tool = self._tools.get(name)
        if tool is None or tool.external is None:
            return None
        if allowed_names is not None and name not in allowed_names:
            raise ToolError("external tool not allowed by run policy")
        _validate_tool_arguments(tool.parameters, arguments)
        return tool.external

    def schemas(self, allowed_names: Collection[str] | None = None) -> list[dict[str, Any]]:
        if allowed_names is None:
            selected = self._tools.keys()
        else:
            unknown = set(allowed_names) - self._tools.keys()
            if unknown:
                raise ToolError(f"unknown tools in allowlist: {', '.join(sorted(unknown))}")
            selected = (name for name in self._tools if name in allowed_names)
        return [self._tools[name].to_provider_schema() for name in selected]

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        allowed_names: Collection[str] | None = None,
        context: ToolExecutionContext | None = None,
    ) -> Any:
        if allowed_names is not None and name not in allowed_names:
            raise ToolError(f"tool not allowed by run policy: {name}")
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool: {name}")
        if tool.external is not None:
            raise ToolError("external tools must be dispatched through the Agent protocol")
        _validate_tool_arguments(tool.parameters, arguments)
        try:
            if tool.context_handler is not None:
                if context is None:
                    raise ToolError(
                        f"tool {name} requires execution context; run it through AsyncAgent"
                    )
                result = await tool.context_handler(context, arguments)
            else:
                result = await tool.handler(**arguments)
            return result
        except Exception as exc:
            if isinstance(exc, ToolError):
                raise
            raise ToolError(f"tool {name} execution failed: {exc}") from exc
