"""Host-registered MCP stdio tools for the local console."""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from agent_engineering.async_tools import AsyncFunctionTool
from agent_engineering.tools import ToolError

_ALIAS = re.compile(r"mcp_[a-z0-9_]{1,60}")
_REMOTE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_MAX_PAYLOAD = 8192


@dataclass(frozen=True, slots=True)
class _StdioTool:
    command: str
    args: tuple[str, ...]
    name: str
    timeout: float
    validate: Any

    async def __call__(self, **arguments: Any) -> Any:
        from anyio import fail_after
        from jsonschema import ValidationError
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        try:
            if len(json.dumps(arguments, allow_nan=False)) > _MAX_PAYLOAD:
                raise ToolError("MCP tool arguments exceed the size limit")
            self.validate(arguments)
        except (ValidationError, ValueError) as exc:
            raise ToolError("MCP tool arguments do not match the host schema") from exc

        try:
            with open(os.devnull, "w", encoding="utf-8") as stderr, fail_after(self.timeout):
                server = StdioServerParameters(command=self.command, args=list(self.args), env={})
                async with stdio_client(server, errlog=stderr) as (read, write):
                    async with ClientSession(
                        read, write, read_timeout_seconds=timedelta(seconds=self.timeout),
                    ) as session:
                        await session.initialize()
                        result = await session.call_tool(self.name, arguments=arguments)
        except TimeoutError as exc:
            raise ToolError("MCP tool timed out") from exc
        except Exception as exc:
            raise ToolError("MCP server unavailable or protocol request failed") from exc

        if result.isError:
            raise ToolError("MCP server returned a tool error")
        if result.structuredContent is not None:
            content = result.structuredContent
        else:
            if any(item.type != "text" for item in result.content):
                raise ToolError("MCP tool returned unsupported content")
            content = [item.text for item in result.content]
        try:
            size = len(json.dumps(content, allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ToolError("MCP tool returned invalid JSON content") from exc
        if size > _MAX_PAYLOAD:
            raise ToolError("MCP tool result exceeds the size limit")
        return content


def load_mcp_tools(path: Path | None) -> tuple[AsyncFunctionTool, ...]:
    """Load an explicit host allowlist without starting a server."""
    if path is None:
        return ()
    try:
        import mcp  # noqa: F401
        from jsonschema import Draft202012Validator, SchemaError, ValidationError
        from referencing import Registry
    except ImportError as exc:
        raise ValueError("MCP configuration requires the project's mcp extra") from exc

    config_schema = {
        "type": "object",
        "required": ["command", "tools"],
        "additionalProperties": False,
        "properties": {
            "command": {"type": "string", "minLength": 1},
            "args": {"type": "array", "items": {"type": "string"}},
            "timeout": {"type": "number", "minimum": 0.1, "maximum": 30},
            "tools": {
                "type": "object", "minProperties": 1, "maxProperties": 16,
                "additionalProperties": {
                    "type": "object", "additionalProperties": False,
                    "required": ["name", "description", "schema"],
                    "properties": {
                        "name": {"type": "string"},
                        "description": {"type": "string", "minLength": 1, "maxLength": 400},
                        "schema": {
                            "type": "object", "required": ["type", "additionalProperties"],
                            "properties": {
                                "type": {"const": "object"},
                                "additionalProperties": {"const": False},
                            },
                        },
                    },
                },
            },
        },
    }
    try:
        with path.open(encoding="utf-8-sig") as source:
            raw = source.read(32769)
        if len(raw) > 32768:
            raise ValueError("MCP configuration exceeds the size limit")
        config = json.loads(raw)
        Draft202012Validator(config_schema).validate(config)
        timeout = config.get("timeout", 10)
        if not math.isfinite(timeout):
            raise ValueError("MCP timeout must be finite")
        tools = []
        for alias, entry in config["tools"].items():
            if not _ALIAS.fullmatch(alias) or not _REMOTE_NAME.fullmatch(entry["name"]):
                raise ValueError("invalid MCP tool name")
            schema = entry["schema"]
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema, registry=Registry())
            tools.append(AsyncFunctionTool(
                name=alias,
                description=entry["description"],
                parameters=schema,
                handler=_StdioTool(
                    config["command"], tuple(config.get("args", [])), entry["name"],
                    timeout, validator.validate,
                ),
            ))
    except (OSError, ValueError, ValidationError, SchemaError) as exc:
        raise ValueError("Invalid host MCP configuration") from exc
    return tuple(tools)
