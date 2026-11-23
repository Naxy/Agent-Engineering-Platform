import pytest

from agent_engineering.tools import FunctionTool, ToolError, ToolRegistry


def make_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        FunctionTool(
            name="add",
            description="Add two integers",
            parameters={
                "type": "object",
                "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            handler=lambda a, b: a + b,
        )
    )
    return registry


def test_register_and_execute_tool() -> None:
    assert make_registry().execute("add", {"a": 2, "b": 3}) == 5


def test_unknown_tool_is_rejected() -> None:
    with pytest.raises(ToolError, match="unknown tool"):
        make_registry().execute("missing", {})


def test_required_arguments_are_checked() -> None:
    with pytest.raises(ToolError, match="missing required"):
        make_registry().execute("add", {"a": 1})


def test_argument_types_are_checked() -> None:
    with pytest.raises(ToolError, match="must be an integer"):
        make_registry().execute("add", {"a": True, "b": 2})


def test_unexpected_arguments_are_rejected() -> None:
    with pytest.raises(ToolError, match="unexpected arguments"):
        make_registry().execute("add", {"a": 1, "b": 2, "c": 3})
