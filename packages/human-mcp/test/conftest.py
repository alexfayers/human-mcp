import os
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult, Implementation, TextContent
from starlette.testclient import TestClient

from human_mcp import release
from human_mcp.cli import command_notifier, inbox_server, remote_app
from human_mcp.config import HOST, Config
from human_mcp.inbox.app import create_app
from human_mcp.store.store import Store
from human_mcp.tools import HumanTools, create_server

INBOX_URL = Config().inbox_url
TOKEN = "s3cret"
PNG = b"\x89PNG\r\n\x1a\n"
SCREENSHOT = ("files", ("graph.png", PNG, "image/png"))
TASK = {
    "title": "Read the error rate",
    "steps": "Open the dashboard and read the error rate",
    "needed": "The error rate",
    "capability": "Read dashboards for shop",
}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


class Agent:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def call(self, tool: str, **arguments: Any) -> CallToolResult:
        return await self.client.call_tool(tool, arguments)

    async def __call__(self, tool: str, **arguments: Any) -> dict[str, Any]:
        result = await self.call(tool, **arguments)
        assert not result.is_error, result.content
        content: dict[str, Any] | None = result.structured_content
        assert content is not None
        return content

    async def refused(self, tool: str, **arguments: Any) -> str:
        result = await self.call(tool, **arguments)
        assert result.is_error
        [error] = result.content
        assert isinstance(error, TextContent)
        return error.text

    async def token(self) -> str:
        return str((await self("list_human_capabilities"))["token"])

    async def request(self, **options: Any) -> str:
        receipt = await self("request_human", **TASK | {"token": await self.token()} | options)
        return str(receipt["id"])


@asynccontextmanager
async def connect(tools: HumanTools, wakes: bool = False) -> AsyncIterator[Agent]:
    server = create_server(tools, wakes)
    client_info = Implementation(name="claude-code", version="1")
    async with Client(server, client_info=client_info) as client:
        yield Agent(client)


@asynccontextmanager
async def notified(store: Store, *command: str) -> AsyncIterator[tuple[Agent, list[list[str]]]]:
    commands: list[list[str]] = []
    notify = command_notifier(lambda: Config(notify_command=list(command)), run=commands.append)
    async with connect(HumanTools(store, Config())) as agent:
        yield agent, commands
    if alert := store.take_alert(0):
        notify(alert)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [name for name in os.environ if name.startswith("HUMAN_MCP_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Store:
    return Store(tmp_path, human="ada", clock=clock, sleep=clock.sleep)


@pytest.fixture
def tools(store: Store) -> HumanTools:
    return HumanTools(store, Config())


@pytest.fixture
async def agent(tools: HumanTools) -> AsyncIterator[Agent]:
    async with connect(tools) as agent:
        yield agent


@pytest.fixture(autouse=True)
def offline_release_check(monkeypatch: pytest.MonkeyPatch) -> None:
    def offline(url: str) -> Any:
        raise OSError("tests do not look for releases")

    monkeypatch.setattr(release, "fetch_json", offline)


@pytest.fixture
def client(store: Store) -> TestClient:
    return TestClient(create_app(store), base_url="http://127.0.0.1")


@pytest.fixture
def container(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HUMAN_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("HUMAN_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HUMAN_MCP_TOKEN", raising=False)
    return tmp_path


@pytest.fixture
def server_url(tmp_path: Path) -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
    config = Config.model_validate(
        {"port": port, "token": TOKEN, "data_dir": tmp_path / "server", "human": "ada"}
    )
    server = inbox_server(config, lambda: config, app_factory=remote_app)
    running = threading.Thread(target=server.run)
    running.start()
    while not server.started:
        time.sleep(0.01)
    yield f"http://{HOST}:{port}"
    server.should_exit = True
    running.join(timeout=5)
