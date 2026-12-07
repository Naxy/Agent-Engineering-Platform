"""Provider-independent data models used by the Agent runtime."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

from agent_engineering.token_usage import TokenUsage

Role = Literal["system", "user", "assistant", "tool"]


def parse_tool_arguments(value: str | dict[str, Any]) -> dict[str, Any]:
    """Decode provider tool arguments without accepting ambiguous JSON fields."""
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("duplicate tool argument field")
        return fields

    def reject_constant(_: str) -> None:
        raise ValueError("non-finite tool argument")

    decoded = (
        json.loads(value, object_pairs_hook=unique, parse_constant=reject_constant)
        if isinstance(value, str) else value
    )
    if not isinstance(decoded, dict):
        raise TypeError("tool arguments must decode to a JSON object")
    return decoded


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A function/tool call requested by a model."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Message:
    """A normalized chat message independent of a specific model provider."""

    role: Role
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = field(default_factory=tuple)
    tool_call_id: str | None = None
    name: str | None = None
    usage: TokenUsage | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.usage is not None and not isinstance(self.usage, TokenUsage):
            raise TypeError("usage must be TokenUsage or None")
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool messages must include tool_call_id")
        if self.role != "assistant" and self.tool_calls:
            raise ValueError("only assistant messages may contain tool_calls")
