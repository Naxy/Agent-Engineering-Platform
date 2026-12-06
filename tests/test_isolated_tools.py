import asyncio
import json
import sys
from dataclasses import replace
from threading import Event

import pytest
from test_validation import docker_test_settings

from agent_engineering import (
    AsyncToolRegistry,
    ContainerValidationPolicy,
    IsolatedCommandTool,
    LocalRepositoryWorkspace,
    ToolExecutionContext,
    ToolRegistry,
    ValidationProfile,
)
from agent_engineering.tools import ToolError


def build_tool(tmp_path, docker, image, *, max_bytes=1024):
    sandbox = ContainerValidationPolicy(docker, image)
    profile = ValidationProfile(
        "inspect_input", "/bin/cat", ("/workspace/.aep-tool-arguments.json",),
        sandbox=sandbox,
    )
    return IsolatedCommandTool(
        LocalRepositoryWorkspace(tmp_path), profile, description="Return supplied JSON",
        parameters={
            "type": "object", "properties": {"text": {"type": "string"}},
            "required": ["text"], "additionalProperties": False,
        },
        max_argument_bytes=max_bytes,
    )


@pytest.mark.parametrize("asynchronous", [False, True])
def test_model_arguments_cross_real_docker_as_json(tmp_path, asynchronous):
    docker, image = docker_test_settings()
    tool = build_tool(tmp_path, docker, image)
    context = ToolExecutionContext.create(str(tmp_path), "call")
    arguments = {"text": "你好; $(echo test)\n--privileged"}
    if asynchronous:
        registry = AsyncToolRegistry()
        registry.register(tool.as_async_function_tool())
        result = asyncio.run(registry.execute("inspect_input", arguments, context=context))
    else:
        registry = ToolRegistry()
        registry.register(tool.as_function_tool())
        result = registry.execute("inspect_input", arguments, context=context)
    assert result["status"] == "passed"
    assert json.loads(result["stdout"]) == arguments
    assert not (tmp_path / ".aep-tool-arguments.json").exists()


def test_isolated_tool_requires_permission_context_and_bounded_arguments(tmp_path):
    tool = build_tool(tmp_path, sys.executable, "sha256:" + "a" * 64, max_bytes=16)
    registry = ToolRegistry()
    registry.register(tool.as_function_tool())
    args = {"text": "a" * 64}
    context = ToolExecutionContext.create("run", "call")
    with pytest.raises(ToolError, match="not allowed"):
        registry.execute("inspect_input", args, allowed_names=[], context=context)
    with pytest.raises(ToolError, match="requires execution context"):
        registry.execute("inspect_input", args)
    with pytest.raises(ToolError, match="byte limit"):
        registry.execute("inspect_input", args, context=context)
    with pytest.raises(ToolError, match="unexpected arguments"):
        registry.execute("inspect_input", {"text": "ok", "command": "shell"}, context=context)


def test_isolated_tool_rejects_host_commands_and_reserved_snapshot_path(tmp_path):
    workspace = LocalRepositoryWorkspace(tmp_path)
    local = ValidationProfile("local", sys.executable)
    with pytest.raises(ValueError, match="requires a sandboxed profile"):
        IsolatedCommandTool(workspace, local, description="local", parameters={})
    policy = ContainerValidationPolicy(
        sys.executable, "sha256:" + "a" * 64,
        workspace_files=(".AEP-TOOL-ARGUMENTS.JSON",),
    )
    with pytest.raises(ValueError, match="reserved"):
        IsolatedCommandTool(
            workspace, replace(local, executable="/bin/cat", sandbox=policy),
            description="reserved", parameters={},
        )


def test_async_cancellation_drains_background_sandbox_execution(tmp_path, monkeypatch):
    tool = build_tool(tmp_path, sys.executable, "sha256:" + "a" * 64)
    started = Event()
    finish = Event()
    drained = Event()

    def execute(context, arguments):
        started.set()
        if not finish.wait(5):
            raise TimeoutError("test sandbox never released")
        drained.set()

    monkeypatch.setattr(tool, "_execute", execute)

    async def scenario():
        registry = AsyncToolRegistry()
        registry.register(tool.as_async_function_tool())
        context = ToolExecutionContext.create("run", "cancel")
        task = asyncio.create_task(
            registry.execute("inspect_input", {"text": "go"}, context=context)
        )
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert drained.is_set()

    asyncio.run(scenario())
