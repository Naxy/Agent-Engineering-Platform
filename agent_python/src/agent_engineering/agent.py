"""A small, framework-free Agent loop."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from agent_engineering.models import Message
from agent_engineering.provider import LLMProvider
from agent_engineering.tools import ToolRegistry

logger = logging.getLogger(__name__)


class Agent:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        tools: ToolRegistry,
        system_prompt: str = "You are a helpful assistant. Use tools when needed.",
        max_turns: int = 8,
    ) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        self.provider = provider
        self.tools = tools
        self.system_prompt = system_prompt
        self.max_turns = max_turns

    def run(self, user_input: str) -> str:
        if not user_input.strip():
            raise ValueError("user_input must not be empty")

        messages = [
            Message(role="system", content=self.system_prompt),
            Message(role="user", content=user_input),
        ]
        for _ in range(self.max_turns):
            response = self.provider.complete(messages, self.tools.schemas())
            messages.append(response)

            if not response.tool_calls:
                return response.content or ""

            for call in response.tool_calls:
                started_at = time.perf_counter()
                logger.info(
                    "Tool call requested: name=%s arguments=%s",
                    call.name,
                    call.arguments,
                )
                try:
                    result: Any = self.tools.execute(call.name, call.arguments)
                    content = json.dumps(result, ensure_ascii=False, default=str)
                    duration_ms = (time.perf_counter() - started_at) * 1000
                    logger.info(
                        "Tool execution completed: name=%s result=%s duration_ms=%.2f",
                        call.name,
                        result,
                        duration_ms,
                    )
                except Exception as exc:
                    content = json.dumps({"error": str(exc)}, ensure_ascii=False)
                    duration_ms = (time.perf_counter() - started_at) * 1000
                    logger.exception(
                        "Tool execution failed: name=%s duration_ms=%.2f",
                        call.name,
                        duration_ms,
                    )
                messages.append(
                    Message(role="tool", tool_call_id=call.id, name=call.name, content=content)
                )

        raise RuntimeError(f"agent exceeded maximum turns ({self.max_turns})")
