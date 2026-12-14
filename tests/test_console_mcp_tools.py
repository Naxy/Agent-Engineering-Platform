import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_engineering.agent_console import AgentConsole
from agent_engineering.console_tools import build_console_tool_registry, list_console_tools
from agent_engineering.mcp_tools import load_mcp_tools
from agent_engineering.tools import ToolError


@pytest.fixture
def registration(tmp_path):
    mcp = pytest.importorskip("mcp")
    server = tmp_path / "server.py"
    marker = tmp_path / "calls"
    server.write_text(
        f"""
import sys
sys.path.insert(0, {str(Path(mcp.__file__).parent.parent)!r})
import time
from pathlib import Path
from mcp.server.fastmcp import FastMCP

app = FastMCP("Acceptance catalog")

@app.tool()
def inventory(sku: str) -> dict:
    Path({str(marker)!r}).write_text(sku)
    if sku == "error":
        raise ValueError("private server details")
    if sku == "slow":
        time.sleep(30)
    if sku == "large":
        return {{"sku": "a" * 9000}}
    return {{"sku": sku, "available": 7}}

@app.tool()
def hidden() -> str:
    return "unregistered"

app.run()
""",
        encoding="utf-8",
    )
    config = {
        "command": sys.executable,
        "args": [str(server)],
        "timeout": 8,
        "tools": {
            "mcp_inventory": {
                "name": "inventory",
                "description": "Look up stock for a SKU.",
                "schema": {
                    "type": "object",
                    "properties": {"sku": {"type": "string", "maxLength": 12}},
                    "required": ["sku"],
                    "additionalProperties": False,
                },
            },
        },
    }
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return SimpleNamespace(path=path, config=config, marker=marker)


def test_mcp_registration_and_allowlist(tmp_path, registration):
    console = AgentConsole(tmp_path / "console", lambda: None, profile="test",
                           mcp_config=registration.path)
    alias = "mcp_inventory"
    assert alias in {tool["name"] for tool in list_console_tools(console.mcp_tools)}
    assert "hidden" not in {tool["name"] for tool in list_console_tools(console.mcp_tools)}
    with pytest.raises(ValueError, match="unknown tools"):
        console.register("Invalid", "Use an unregistered tool.", ["hidden"])
    bound = console.register("Inventory", "Look up items.", [alias])
    registry = build_console_tool_registry(knowledge=console.knowledge, mcp_tools=console.mcp_tools)
    assert registry.schemas(()) == []
    with pytest.raises(ToolError, match="not allowed"):
        asyncio.run(registry.execute(alias, {"sku": "abc"}, allowed_names=()))
    with pytest.raises(ToolError, match="host schema"):
        asyncio.run(registry.execute(alias, {"sku": "x" * 13}, allowed_names=bound.tools))
    assert not registration.marker.exists()
    content = asyncio.run(registry.execute(alias, {"sku": "abc"}, allowed_names=bound.tools))
    assert len(content) == 1
    assert json.loads(content[0]) == {"sku": "abc", "available": 7}
    assert registration.marker.read_text() == "abc"


@pytest.mark.parametrize(
    ("sku", "message"),
    [("error", "returned a tool error"), ("large", "result exceeds"), ("slow", "timed out")],
)
def test_mcp_failures_are_bounded(registration, sku, message):
    tool, = load_mcp_tools(registration.path)
    with pytest.raises(ToolError, match=message) as error:
        asyncio.run(tool.handler(sku=sku))
    assert "private server details" not in str(error.value)
    assert registration.marker.read_text() == sku


def test_mcp_configuration_rejects_unscoped_tool_name(registration):
    registration.config["tools"]["calculator"] = registration.config["tools"].pop("mcp_inventory")
    registration.path.write_text(json.dumps(registration.config), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid host MCP configuration"):
        load_mcp_tools(registration.path)
