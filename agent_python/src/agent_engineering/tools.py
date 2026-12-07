"""Function tool definitions, registration, schema checks, and execution."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from agent_engineering.execution import ToolExecutionContext
from agent_engineering.external_tools import ExternalToolBinding


class ToolError(RuntimeError):
    """Raised when a tool cannot be resolved, validated, or executed."""


@dataclass(frozen=True, slots=True)
class FunctionTool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    context_handler: Callable[[ToolExecutionContext, dict[str, Any]], Any] | None = None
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


class ToolRegistry:
    """In-memory registry for explicitly approved local function tools."""

    def __init__(self) -> None:
        self._tools: dict[str, FunctionTool] = {}

    @property
    def names(self) -> frozenset[str]:
        """Return the names of all registered tools."""
        return frozenset(self._tools)

    @property
    def has_external_tools(self) -> bool:
        return any(tool.external is not None for tool in self._tools.values())

    def register(self, tool: FunctionTool) -> None:
        if not tool.name or not tool.name.replace("_", "").isalnum():
            raise ValueError("tool name must contain only letters, digits, and underscores")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        if tool.context_handler is not None and not callable(tool.context_handler):
            raise ValueError("context_handler must be callable")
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
        """Return provider schemas, optionally restricted to an explicit allowlist."""
        if allowed_names is None:
            selected = self._tools.keys()
        else:
            unknown = set(allowed_names) - self._tools.keys()
            if unknown:
                raise ToolError(f"unknown tools in allowlist: {', '.join(sorted(unknown))}")
            selected = (name for name in self._tools if name in allowed_names)
        return [self._tools[name].to_provider_schema() for name in selected]

    def execute(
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
                        f"tool {name} requires execution context; run it through Agent"
                    )
                return tool.context_handler(context, arguments)
            return tool.handler(**arguments)
        except Exception as exc:
            if isinstance(exc, ToolError):
                raise
            raise ToolError(f"tool {name} execution failed: {exc}") from exc


def _validate_tool_arguments(parameters: dict[str, Any], arguments: dict[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise ToolError("tool arguments must be a JSON object")
    properties = parameters.get("properties", {})
    required = parameters.get("required", [])
    missing = [key for key in required if key not in arguments]
    if missing:
        raise ToolError(f"missing required arguments: {', '.join(missing)}")
    if parameters.get("additionalProperties") is False:
        unexpected = set(arguments) - set(properties)
        if unexpected:
            raise ToolError(f"unexpected arguments: {', '.join(sorted(unexpected))}")
    for key, value in arguments.items():
        expected = properties.get(key, {}).get("type")
        if expected == "string" and not isinstance(value, str):
            raise ToolError(f"argument {key} must be a string")
        if expected == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
            raise ToolError(f"argument {key} must be an integer")
        if expected == "number" and (
            not isinstance(value, (int, float)) or isinstance(value, bool)
        ):
            raise ToolError(f"argument {key} must be a number")
        if expected == "boolean" and not isinstance(value, bool):
            raise ToolError(f"argument {key} must be a boolean")
        if expected == "object" and not isinstance(value, dict):
            raise ToolError(f"argument {key} must be an object")
        if expected == "array" and not isinstance(value, list):
            raise ToolError(f"argument {key} must be an array")
