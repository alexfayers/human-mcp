import socket
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx2
import pytest
import uvicorn
from conftest import TOKEN
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from human_mcp import proxy
from human_mcp.cli import inbox_server, remote_app, stdio
from human_mcp.config import HOST, Config
from human_mcp.proxy import proxy_server, remote_client
from human_mcp.tools import instructions

pytestmark = pytest.mark.anyio


async def test_stdio_forwards_the_tools_to_the_remote_server_without_a_local_inbox(
    server_url: str, tmp_path: Path
) -> None:
    config = Config.model_validate(
        {"server_url": server_url, "token": TOKEN, "wakes": True, "data_dir": tmp_path / "local"}
    )
    async with remote_client(config) as remote, Client(proxy_server(remote, config.wakes)) as agent:
        tools = await agent.list_tools()
        capabilities = await agent.call_tool("list_human_capabilities", {})
        steering = agent.instructions

    assert "request_human" in [tool.name for tool in tools.tools]
    assert not capabilities.is_error
    assert steering == instructions(wakes=True)
    assert not (tmp_path / "local").exists()


async def test_remote_client_sends_the_token_with_the_mcp_timeouts(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[httpx2.AsyncClient] = []

    def record(url: str, *, http_client: httpx2.AsyncClient) -> object:
        sent.append(http_client)
        return streamable_http_client(url, http_client=http_client)

    monkeypatch.setattr("human_mcp.proxy.streamable_http_client", record)
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})
    async with remote_client(config):
        pass

    assert sent[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert sent[0].timeout == httpx2.Timeout(30.0, read=300.0)


def test_stdio_with_a_server_url_proxies_instead_of_starting_the_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxied: list[Config] = []
    monkeypatch.setattr(proxy, "run_proxy", proxied.append)
    config = Config.model_validate({"server_url": "http://box.example.com", "data_dir": tmp_path})
    stdio(config)
    assert proxied == [config]


def start_server(config: Config) -> tuple[uvicorn.Server, threading.Thread]:
    server = inbox_server(config, lambda: config, app_factory=remote_app)
    running = threading.Thread(target=server.run)
    running.start()
    while not server.started:
        time.sleep(0.01)
    return server, running


async def test_the_relay_reconnects_after_the_remote_server_restarts(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port: int = probe.getsockname()[1]
    server_config = Config.model_validate(
        {"port": port, "token": TOKEN, "data_dir": tmp_path / "server", "human": "ada"}
    )
    config = Config.model_validate({"server_url": f"http://{HOST}:{port}", "token": TOKEN})
    server, running = start_server(server_config)
    try:
        async with (
            remote_client(config) as remote,
            Client(proxy_server(remote, config.wakes)) as agent,
        ):
            assert not (await agent.call_tool("list_human_capabilities", {})).is_error
            server.should_exit = True
            running.join(timeout=5)
            with pytest.raises(Exception):  # noqa: B017, PT011
                await agent.call_tool("list_human_capabilities", {})
            server, running = start_server(server_config)
            assert not (await agent.call_tool("list_human_capabilities", {})).is_error
            assert "request_human" in [tool.name for tool in (await agent.list_tools()).tools]
    finally:
        server.should_exit = True
        running.join(timeout=5)


class FakeClient:
    def __init__(self, calls: list[str], fail: bool = False) -> None:
        self.calls, self.fail = calls, fail

    async def call_tool(self, name: str, arguments: object) -> str:
        self.calls.append(name)
        await anyio.sleep(0.01)
        if self.fail:
            raise RuntimeError("response lost")
        return name


def fake_open_client(
    monkeypatch: pytest.MonkeyPatch, calls: list[str], opens: list[int], fail: bool = False
) -> None:
    @asynccontextmanager
    async def opener(config: Config) -> AsyncIterator[FakeClient]:
        opens.append(1)
        await anyio.sleep(0.01)
        yield FakeClient(calls, fail and len(opens) == 1)

    monkeypatch.setattr("human_mcp.proxy.open_client", opener)


async def test_a_lost_response_is_not_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    opens: list[int] = []
    fake_open_client(monkeypatch, calls, opens, fail=True)
    config = Config.model_validate({"server_url": f"http://{HOST}:1", "token": TOKEN})
    async with remote_client(config) as remote:
        with pytest.raises(RuntimeError):
            await remote.call_tool("request_human", {})
        assert calls == ["request_human"]
        result: object = await remote.call_tool("request_human", {})
        assert result == "request_human"
    assert len(opens) == 2


async def test_concurrent_calls_share_one_client_across_a_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    opens: list[int] = []
    fake_open_client(monkeypatch, calls, opens, fail=True)
    config = Config.model_validate({"server_url": f"http://{HOST}:1", "token": TOKEN})
    async with remote_client(config) as remote:
        results: list[object] = []

        async def call() -> None:
            try:
                results.append(await remote.call_tool("a", {}))
            except RuntimeError as error:
                results.append(error)

        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(call)
        assert all(isinstance(r, RuntimeError) for r in results)
        results.clear()
        async with anyio.create_task_group() as group:
            for _ in range(3):
                group.start_soon(call)
        assert results == ["a"] * 3
    assert len(opens) == 2
