"""Function tool definitions, registration, schema checks, and execution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


class ToolError(RuntimeError):
    """Raised when a tool cannot be resolved, validated, or executed."""


@dataclass(frozen=True, slots=True)
class FunctionTool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]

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

    def register(self, tool: FunctionTool) -> None:
        if not tool.name or not tool.name.replace("_", "").isalnum():
            raise ValueError("tool name must contain only letters, digits, and underscores")
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.to_provider_schema() for tool in self._tools.values()]

    def execute(self, name: str, arguments: dict[str, Any]) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool: {name}")
        if not isinstance(arguments, dict):
            raise ToolError("tool arguments must be a JSON object")

        properties = tool.parameters.get("properties", {})
        required = tool.parameters.get("required", [])
        missing = [key for key in required if key not in arguments]
        if missing:
            raise ToolError(f"missing required arguments: {', '.join(missing)}")

        if tool.parameters.get("additionalProperties") is False:
            unexpected = set(arguments) - set(properties)
            if unexpected:
                raise ToolError(f"unexpected arguments: {', '.join(sorted(unexpected))}")

        for key, value in arguments.items():
            definition = properties.get(key, {})
            expected = definition.get("type")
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

        try:
            return tool.handler(**arguments)
        except Exception as exc:
            raise ToolError(f"tool {name} execution failed: {exc}") from exc
