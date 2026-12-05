"""Adapt host-defined, sandboxed commands to the existing Agent tool contracts."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from typing import Any

from agent_engineering.async_tools import AsyncFunctionTool
from agent_engineering.container_validation import TOOL_ARGUMENTS_FILE, run_container_validation
from agent_engineering.execution import ToolExecutionContext
from agent_engineering.repository_workspace import LocalRepositoryWorkspace
from agent_engineering.tools import FunctionTool, ToolError
from agent_engineering.validation import (
    ValidationError,
    ValidationPolicy,
    ValidationProfile,
    ValidationRunner,
)


class IsolatedCommandTool:
    """Register one fixed container command with JSON arguments staged as data."""

    def __init__(
        self,
        workspace: LocalRepositoryWorkspace,
        profile: ValidationProfile,
        *,
        description: str,
        parameters: dict[str, Any],
        max_argument_bytes: int = 16 * 1024,
    ) -> None:
        if profile.sandbox is None:
            raise ValueError("isolated command tool requires a sandboxed profile")
        if any(
            path.split("/", 1)[0].casefold() == TOOL_ARGUMENTS_FILE
            for path in profile.sandbox.workspace_files
        ):
            raise ValueError("sandbox workspace includes the reserved tool input path")
        if type(max_argument_bytes) is not int or not 1 <= max_argument_bytes <= 64 * 1024:
            raise ValueError("max_argument_bytes must be between 1 and 65536")
        self._runner = ValidationRunner(workspace, ValidationPolicy((), require_isolation=True))
        self._profile = profile
        self._sandbox = profile.sandbox
        self._description = description
        self._parameters = parameters
        self._max_argument_bytes = max_argument_bytes

    def as_function_tool(self) -> FunctionTool:
        return FunctionTool(
            self._profile.name, self._description, self._parameters,
            self._requires_context, context_handler=self._execute,
        )

    def as_async_function_tool(self) -> AsyncFunctionTool:
        return AsyncFunctionTool(
            self._profile.name, self._description, self._parameters,
            self._requires_async_context, context_handler=self._execute_async,
        )

    @staticmethod
    def _requires_context(**arguments: Any) -> None:
        raise ToolError("isolated command tool requires execution context")

    @staticmethod
    async def _requires_async_context(**arguments: Any) -> None:
        raise ToolError("isolated command tool requires execution context")

    def _encode_arguments(self, arguments: dict[str, Any]) -> bytes:
        data = bytearray()
        try:
            chunks: Iterator[str] = json.JSONEncoder(allow_nan=False).iterencode(arguments)
            for chunk in chunks:
                encoded = chunk.encode("utf-8")
                if len(data) + len(encoded) > self._max_argument_bytes:
                    raise ToolError("isolated tool arguments exceed the byte limit")
                data.extend(encoded)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ToolError("isolated tool arguments must be valid JSON") from exc
        return bytes(data)

    def _execute(
        self, context: ToolExecutionContext, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        payload = self._encode_arguments(arguments)
        key = hashlib.sha256(context.idempotency_key.encode()).hexdigest()[:32]
        try:
            result = run_container_validation(
                self._runner, self._profile, self._sandbox,
                min(self._profile.timeout_seconds, self._runner.policy.max_timeout_seconds),
                min(self._profile.max_output_bytes, self._runner.policy.max_output_bytes),
                f"aep-validation-{key}", tool_arguments=payload,
                execution_id=context.run_id, operation_id=context.tool_call_id,
            )
        except ValidationError as exc:
            raise ToolError(str(exc)) from exc
        return {
            "status": result.status,
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "stdout_truncated": result.stdout_truncated,
            "stderr_truncated": result.stderr_truncated,
        }

    async def _execute_async(
        self, context: ToolExecutionContext, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        execution = asyncio.create_task(asyncio.to_thread(self._execute, context, arguments))
        try:
            return await asyncio.shield(execution)
        except asyncio.CancelledError:
            await asyncio.gather(execution, return_exceptions=True)
            raise
