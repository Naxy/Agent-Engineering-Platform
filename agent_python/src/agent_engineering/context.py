"""Provider-independent context budgeting and history selection."""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from agent_engineering.models import Message


class TokenCounter(Protocol):
    """Estimates the input-token cost of normalized messages."""

    def count(self, messages: Sequence[Message]) -> int:
        """Return a non-negative token estimate."""


class ApproximateTokenCounter:
    """Conservative, dependency-free estimate; not a model tokenizer.

    The estimate uses roughly four characters per token plus per-message
    overhead. Production integrations should inject the target model tokenizer.
    """

    def count(self, messages: Sequence[Message]) -> int:
        total = 0
        for message in messages:
            content = message.content or ""
            tool_payload = json.dumps(
                [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in message.tool_calls
                ],
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            text_size = len(content) + len(tool_payload)
            total += 4 + math.ceil(text_size / 4)
        return total


@dataclass(frozen=True, slots=True)
class ContextBuildResult:
    """Selected provider messages and budget diagnostics."""

    messages: tuple[Message, ...]
    estimated_tokens: int
    budget_tokens: int
    dropped_messages: int
    total_messages: int = 0
    retained_messages: int = 0
    retained_groups: int = 0


class ContextBudgetExceeded(ValueError):
    """Raised when pinned or newest context cannot fit the configured budget."""


class InvalidContextHistory(ValueError):
    """Raised when the transcript contains an incomplete or orphaned tool exchange."""


class ContextManager:
    """Keeps system instructions and the newest complete conversation groups.

    Checkpoints should retain the full transcript. This manager only builds the
    bounded view sent to the provider, so trimming never destroys recovery data.
    """

    def __init__(
        self,
        *,
        max_tokens: int,
        reserve_tokens: int = 0,
        token_counter: TokenCounter | None = None,
    ) -> None:
        if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
            raise ValueError("max_tokens must be a positive integer")
        if (
            not isinstance(reserve_tokens, int)
            or isinstance(reserve_tokens, bool)
            or reserve_tokens < 0
            or reserve_tokens >= max_tokens
        ):
            raise ValueError("reserve_tokens must be in [0, max_tokens)")
        self.max_tokens = max_tokens
        self.reserve_tokens = reserve_tokens
        self.budget_tokens = max_tokens - reserve_tokens
        self.token_counter = token_counter or ApproximateTokenCounter()

    def build(self, messages: Sequence[Message]) -> ContextBuildResult:
        """Build a recent-history window without splitting tool-call exchanges."""
        pinned = [message for message in messages if message.role == "system"]
        groups = _conversation_groups(
            [message for message in messages if message.role != "system"]
        )
        selected_reversed: list[list[Message]] = []
        selected_flat = list(pinned)
        pinned_cost = self._count(selected_flat)
        if pinned_cost > self.budget_tokens:
            raise ContextBudgetExceeded(
                f"system context requires {pinned_cost} tokens; "
                f"budget is {self.budget_tokens}"
            )

        for group in reversed(groups):
            candidate = selected_flat + group
            cost = self._count(candidate)
            if cost > self.budget_tokens:
                if not selected_reversed:
                    raise ContextBudgetExceeded(
                        f"newest conversation group requires {cost} tokens; "
                        f"budget is {self.budget_tokens}"
                    )
                break
            selected_reversed.append(group)
            selected_flat.extend(group)
        selected_groups = [
            message for group in reversed(selected_reversed) for message in group
        ]
        result_messages = tuple(pinned + selected_groups)
        final_cost = self._count(result_messages)
        return ContextBuildResult(
            messages=result_messages,
            estimated_tokens=final_cost,
            budget_tokens=self.budget_tokens,
            dropped_messages=len(messages) - len(result_messages),
            total_messages=len(messages),
            retained_messages=len(result_messages),
            retained_groups=len(selected_reversed),
        )

    def _count(self, messages: Sequence[Message]) -> int:
        count = self.token_counter.count(messages)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise ValueError("token_counter must return a non-negative integer")
        return count


def _conversation_groups(messages: Sequence[Message]) -> list[list[Message]]:
    """Group complete assistant tool calls and their results atomically.

    A provider request must never contain an orphaned tool result or an
    assistant tool-call message with only a subset of its results. Incomplete
    checkpoints are expected to be repaired by Agent.resume before this method
    is called to build the next provider request.
    """
    groups: list[list[Message]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.role == "tool":
            raise InvalidContextHistory(
                f"orphaned tool result for tool_call_id={message.tool_call_id!r}"
            )

        group = [message]
        index += 1
        if message.role == "assistant" and message.tool_calls:
            expected_ids = [call.id for call in message.tool_calls]
            if len(set(expected_ids)) != len(expected_ids):
                raise InvalidContextHistory("assistant message contains duplicate tool call ids")
            remaining = set(expected_ids)
            while remaining:
                if index >= len(messages) or messages[index].role != "tool":
                    raise InvalidContextHistory(
                        "assistant tool-call message is missing one or more tool results"
                    )
                tool_message = messages[index]
                tool_call_id = tool_message.tool_call_id
                if tool_call_id not in remaining:
                    raise InvalidContextHistory(
                        f"unexpected or duplicate tool result for tool_call_id={tool_call_id!r}"
                    )
                group.append(tool_message)
                remaining.remove(tool_call_id)
                index += 1
        groups.append(group)
    return groups
