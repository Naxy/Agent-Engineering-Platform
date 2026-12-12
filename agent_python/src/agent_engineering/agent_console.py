"""Local, single-operator Agent registry and durable run console."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from agent_engineering.async_agent import AsyncAgent
from agent_engineering.async_dispatcher import AsyncRunDispatcher
from agent_engineering.async_tools import AsyncToolRegistry
from agent_engineering.checkpoint import RunStatus, SQLiteFencedCheckpointStore
from agent_engineering.console_tools import build_console_tool_registry, list_console_tools
from agent_engineering.models import Message
from agent_engineering.provider import LLMProvider, OpenAICompatibleChatClient
from agent_engineering.queue import RunQueueConflict, SQLiteRunQueue
from agent_engineering.worker import AsyncAgentWorker, SQLiteWorkerLeaseStore

_ID = re.compile(r"[a-f0-9]{32}")
_AGENT_ROUTE = re.compile(r"/api/agents/([a-f0-9]{32})/runs(?:/([a-f0-9]{32}))?")
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Definition:
    id: str
    name: str
    instructions: str
    tools: tuple[str, ...] = ()


class _AsyncProvider:
    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider

    async def complete(self, messages, tools=()) -> Message:
        return await asyncio.to_thread(self.provider.complete, messages, tools)


class AgentConsole:
    """Persist immutable definitions and delegate run state to the runtime stores."""

    def __init__(
        self, directory: Path, provider: Callable[[], LLMProvider], *, profile: str,
    ) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.provider = provider
        with closing(self._connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS definitions ("
                "id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, instructions TEXT NOT NULL, "
                "tools_json TEXT NOT NULL DEFAULT '[]')"
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(definitions)")}
            if "tools_json" not in columns:
                db.execute("ALTER TABLE definitions ADD COLUMN tools_json TEXT NOT NULL DEFAULT '[]'")
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, profile TEXT)")
            db.execute("INSERT OR IGNORE INTO settings VALUES (1, ?)", (profile,))
            if db.execute("SELECT profile FROM settings WHERE id = 1").fetchone() != (profile,):
                raise ValueError("This registry belongs to a different provider configuration.")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.directory / "registry.sqlite", timeout=5)

    def list_agents(self) -> list[Definition]:
        with closing(self._connect()) as db:
            return [
                Definition(row[0], row[1], row[2], tuple(json.loads(row[3])))
                for row in db.execute(
                    "SELECT id, name, instructions, tools_json FROM definitions ORDER BY name"
                )
            ]

    def register(
        self, name: str, instructions: str, tools: tuple[str, ...] | list[str] = (),
    ) -> Definition:
        if not isinstance(tools, (tuple, list)) or any(
            not isinstance(item, str) for item in tools
        ):
            raise ValueError("tools must be a list of tool names")
        tool_names = tuple(tools)
        if len(set(tool_names)) != len(tool_names):
            raise ValueError("tool names must be unique")
        unknown = set(tool_names) - build_console_tool_registry().names
        if unknown:
            raise ValueError(f"unknown tools: {', '.join(sorted(unknown))}")
        definition = Definition(
            uuid4().hex, _value(name, 80), _value(instructions, 4000), tool_names,
        )
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO definitions (id, name, instructions, tools_json) "
                "VALUES (?, ?, ?, ?)",
                (definition.id, definition.name, definition.instructions,
                 json.dumps(definition.tools)),
            )
        return definition

    def _database(self, agent_id: str) -> Path:
        with closing(self._connect()) as db:
            if not _ID.fullmatch(agent_id) or db.execute(
                "SELECT 1 FROM definitions WHERE id = ?", (agent_id,)
            ).fetchone() is None:
                raise KeyError(agent_id)
        return self.directory / f"{agent_id}.sqlite"

    def submit(self, agent_id: str, prompt: str, run_id: str) -> dict:
        if not _ID.fullmatch(run_id):
            raise ValueError("run_id must be 32 lowercase hexadecimal characters")
        queue = SQLiteRunQueue(self._database(agent_id))
        task = queue.submit(run_id, _value(prompt, 8000))
        return {"id": task.run_id, "status": task.status.value}

    def status(self, agent_id: str, run_id: str) -> dict:
        database = self._database(agent_id)
        task = SQLiteRunQueue(database).load(run_id)
        if task is None:
            raise KeyError(run_id)
        checkpoint = SQLiteFencedCheckpointStore(database).load(run_id)
        return {
            "id": run_id,
            "status": task.status.value,
            "attempts": task.attempts,
            "output": (
                checkpoint.output
                if checkpoint and checkpoint.status == RunStatus.COMPLETED else None
            ),
        }

    def run_worker(self, stop: threading.Event) -> None:
        asyncio.run(self._dispatch(stop))

    async def _dispatch(self, stop: threading.Event) -> None:
        dispatchers: dict[str, AsyncRunDispatcher] = {}
        owner = uuid4().hex
        while not stop.is_set():
            try:
                for definition in self.list_agents():
                    if stop.is_set():
                        return
                    if definition.id not in dispatchers:
                        database = self._database(definition.id)
                        agent = AsyncAgent(
                            provider=_AsyncProvider(self.provider()),
                            tools=build_console_tool_registry(),
                            system_prompt=definition.instructions,
                            allowed_tools=definition.tools,
                            checkpoint_store=SQLiteFencedCheckpointStore(database),
                        )
                        dispatchers[definition.id] = AsyncRunDispatcher(
                            queue=SQLiteRunQueue(database), agent=agent,
                            worker=AsyncAgentWorker(
                                agent, SQLiteWorkerLeaseStore(database), owner_id=owner,
                            ),
                            owner_id=owner,
                        )
                    await dispatchers[definition.id].run_once()
            except sqlite3.Error:
                _LOG.exception("Registry worker could not access SQLite")
            await asyncio.sleep(0.25)


def _value(value: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"expected non-empty text up to {limit} characters")
    return value.strip()


class ConsoleServer(ThreadingHTTPServer):
    def __init__(self, port: int, console: AgentConsole) -> None:
        super().__init__(("127.0.0.1", port), ConsoleHandler)
        self.console = console
        self.token = secrets.token_hex(32)


class ConsoleHandler(BaseHTTPRequestHandler):
    server: ConsoleServer

    def setup(self) -> None:
        self.request.settimeout(10)
        super().setup()

    def _send(self, status: int, body: bytes, media_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            f"script-src 'nonce-{self.server.token}'; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: object) -> None:
        self._send(status, json.dumps(data).encode("utf-8"), "application/json")

    def _valid_host(self) -> bool:
        host = self.headers.get("Host")
        port = self.server.server_port
        if host == f"127.0.0.1:{port}" or (port == 80 and host == "127.0.0.1"):
            return True
        self._json(403, {"error": "Use the loopback URL shown at startup."})
        return False

    def do_GET(self) -> None:
        if not self._valid_host():
            return
        if self.path == "/":
            page = files("agent_engineering").joinpath("agent_console.html").read_text("utf-8")
            self._send(200, page.replace("__CONSOLE_TOKEN__", self.server.token).encode("utf-8"),
                       "text/html; charset=utf-8")
            return
        self._api()

    def do_POST(self) -> None:
        if not self._valid_host():
            return
        token = self.headers.get("X-Console-Token", "").encode("utf-8")
        if not secrets.compare_digest(token, self.server.token.encode()):
            self._json(403, {"error": "Open or refresh the local console."})
            return
        self._api()

    def _body(
        self, keys: set[str], *, optional: set[str] | None = None,
        list_fields: set[str] | None = None,
    ) -> dict:
        if self.headers.get_content_type() != "application/json":
            raise ValueError("expected application/json")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 64 * 1024:
            raise ValueError("invalid request size")
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        optional = optional or set()
        list_fields = list_fields or set()
        if not isinstance(body, dict) or not keys <= body.keys() or body.keys() - keys - optional:
            raise ValueError("invalid request fields")
        for key, value in body.items():
            if key in list_fields:
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    raise ValueError(f"{key} must be a list of strings")
            elif not isinstance(value, str):
                raise ValueError(f"{key} must be a string")
        return body

    def _api(self) -> None:
        console = self.server.console
        route = _AGENT_ROUTE.fullmatch(self.path)
        try:
            if self.path == "/api/tools" and self.command == "GET":
                self._json(200, list_console_tools())
            elif self.path == "/api/agents" and self.command == "GET":
                self._json(200, [asdict(item) for item in console.list_agents()])
            elif self.path == "/api/agents" and self.command == "POST":
                body = self._body(
                    {"name", "instructions"}, optional={"tools"}, list_fields={"tools"},
                )
                body.setdefault("tools", [])
                self._json(201, asdict(console.register(**body)))
            elif route and self.command == "POST" and route[2] is None:
                self._json(202, console.submit(route[1], **self._body({"prompt", "run_id"})))
            elif route and self.command == "GET" and route[2] is not None:
                self._json(200, console.status(route[1], route[2]))
            else:
                self._json(404, {"error": "Not found."})
        except KeyError:
            self._json(404, {"error": "Agent or run not found."})
        except sqlite3.IntegrityError:
            self._json(409, {"error": "An Agent already uses that name."})
        except RunQueueConflict:
            self._json(409, {"error": "The run ID already belongs to different input."})
        except sqlite3.Error:
            self._json(503, {"error": "The local database is unavailable."})
        except (ValueError, TimeoutError) as exc:
            self._json(400, {"error": str(exc)})


class DemoProvider:
    def complete(self, messages, tools=()) -> Message:
        return Message(role="assistant", content=f"Demo response: {messages[-1].content}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8085)
    provider = parser.add_mutually_exclusive_group(required=True)
    provider.add_argument("--demo", action="store_true")
    provider.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    if args.demo:
        console = AgentConsole(args.data, DemoProvider, profile="demo")
    else:
        load_dotenv(args.env_file)
        configured = OpenAICompatibleChatClient()
        identity = json.dumps(["chat", configured.base_url, configured.model]).encode()
        profile = hashlib.sha256(identity).hexdigest()
        console = AgentConsole(args.data, OpenAICompatibleChatClient, profile=profile)
    stop = threading.Event()
    with ConsoleServer(args.port, console) as server:
        worker = threading.Thread(target=console.run_worker, args=(stop,))
        worker.start()
        print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            worker.join()


if __name__ == "__main__":
    main()
