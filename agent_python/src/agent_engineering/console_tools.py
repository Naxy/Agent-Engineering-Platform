"""Host-owned, bounded tools exposed by the local Agent Console."""

from __future__ import annotations

import ast
import math
import operator
from datetime import UTC, datetime

from agent_engineering.async_tools import AsyncFunctionTool, AsyncToolRegistry

_MAX_EXPRESSION_CHARS = 200
_MAX_AST_NODES = 64
_MAX_DEPTH = 16
_MAX_ABS_VALUE = 1_000_000_000_000
_BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPERATORS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _bounded_number(value: int | float) -> int | float:
    if type(value) not in (int, float):
        raise ValueError("calculator result must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("calculator result must be finite")
    if abs(value) > _MAX_ABS_VALUE:
        raise ValueError("calculator result exceeds the supported range")
    return value


def _evaluate(node: ast.AST, depth: int = 0) -> int | float:
    if depth > _MAX_DEPTH:
        raise ValueError("calculator expression is too deeply nested")
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return _bounded_number(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
        return _bounded_number(_UNARY_OPERATORS[type(node.op)](_evaluate(node.operand, depth + 1)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
        left = _evaluate(node.left, depth + 1)
        right = _evaluate(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and abs(right) > 12:
            raise ValueError("calculator exponent magnitude must not exceed 12")
        try:
            return _bounded_number(_BINARY_OPERATORS[type(node.op)](left, right))
        except (ArithmeticError, OverflowError) as exc:
            raise ValueError("calculator expression is not defined") from exc
    raise ValueError("calculator supports only numeric literals and basic arithmetic")


def calculate(expression: str) -> int | float:
    """Evaluate a small arithmetic expression without eval or process access."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("expression must be non-empty text")
    if len(expression) > _MAX_EXPRESSION_CHARS:
        raise ValueError("expression is too long")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("expression is not valid arithmetic") from exc
    if sum(1 for _ in ast.walk(tree)) > _MAX_AST_NODES:
        raise ValueError("expression is too complex")
    return _evaluate(tree.body)


async def _calculate_tool(expression: str) -> int | float:
    return calculate(expression)


async def _utc_time_tool() -> str:
    return datetime.now(UTC).isoformat()


def build_console_tool_registry() -> AsyncToolRegistry:
    """Create a fresh registry of the tools approved for local-console Agents."""
    registry = AsyncToolRegistry()
    registry.register(AsyncFunctionTool(
        name="calculator",
        description="Evaluate a bounded arithmetic expression. No code or shell execution.",
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
            "additionalProperties": False,
        },
        handler=_calculate_tool,
    ))
    registry.register(AsyncFunctionTool(
        name="get_utc_time",
        description="Return the current UTC time in ISO 8601 format.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=_utc_time_tool,
    ))
    return registry


def list_console_tools() -> list[dict]:
    """Return the public metadata for the host-owned tool catalog."""
    registry = build_console_tool_registry()
    descriptions = {
        "calculator": "Safe arithmetic for totals, ratios, and simple calculations.",
        "get_utc_time": "Read the current UTC time.",
    }
    return [
        {
            "name": name,
            "description": descriptions[name],
            "schema": next(
                item["function"]["parameters"]
                for item in registry.schemas()
                if item["function"]["name"] == name
            ),
        }
        for name in sorted(registry.names)
    ]
