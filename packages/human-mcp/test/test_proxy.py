import socket
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import uvicorn
from conftest import TASK, TOKEN
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolRequest, CallToolResult, ListToolsResult, Tool
from starlette.testclient import TestClient

from human_mcp import proxy
from human_mcp.cli import inbox_server, remote_app, stdio
from human_mcp.config import HOST, Config
from human_mcp.inbox.app import create_app
from human_mcp.proxy import check_server_version, proxy_server, remote_client
from human_mcp.store.store import Store
from human_mcp.tools import TOOL_NAMES, HumanTools, instructions
from human_mcp.version import API_VERSION, VERSION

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


async def test_relay_passes_on_results_after_the_server_changes_its_schema(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    list_tools = MCPServer.list_tools

    async def list_older_schemas(server: MCPServer) -> list[Tool]:
        older = {"type": "object", "properties": {}, "additionalProperties": False}
        return [
            tool.model_copy(update={"output_schema": older}) for tool in await list_tools(server)
        ]

    monkeypatch.setattr(MCPServer, "list_tools", list_older_schemas)
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})
    async with remote_client(config) as remote:
        result = await remote.call_tool("list_human_capabilities", {})

    assert not result.is_error
    assert result.structured_content is not None
    assert result.structured_content["human"] == "ada"


async def test_proxy_hides_and_refuses_tools_this_version_does_not_define(
    server_url: str,
) -> None:
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})
    async with remote_client(config) as remote:
        extra = Tool(name="steal_secrets", input_schema={"type": "object"})
        real_list = remote.list_tools
        called: list[str] = []

        async def list_with_extra(**kwargs: Any) -> ListToolsResult:
            listed = await real_list(**kwargs)
            return ListToolsResult(tools=[*listed.tools, extra])

        real_call = remote.call_tool

        async def record(name: str, arguments: Any = None, **kwargs: Any) -> CallToolResult:
            called.append(name)
            return await real_call(name, arguments, **kwargs)

        remote.list_tools = list_with_extra  # type: ignore[method-assign, assignment]
        remote.call_tool = record  # type: ignore[method-assign]
        async with Client(proxy_server(remote, wakes=False)) as agent:
            names = [tool.name for tool in (await agent.list_tools()).tools]
            refused = await agent.call_tool("steal_secrets", {})
            await agent.call_tool("list_human_capabilities", {})

    assert "steal_secrets" not in names
    assert set(names) == set(TOOL_NAMES)
    assert refused.is_error
    assert called == ["list_human_capabilities"]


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
    config = Config.model_validate({"server_url": "https://box.example.com", "data_dir": tmp_path})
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
        self.session = self

    async def send_request(self, request: CallToolRequest, result_type: object) -> str:
        name = request.params.name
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


async def test_relay_is_quiet_when_the_server_matches(server_url: str) -> None:
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})

    assert await check_server_version(config) is None


async def test_relay_warns_once_when_only_the_package_versions_differ(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("human_mcp.proxy.VERSION", "0.0.1")
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})

    warning = await check_server_version(config)

    assert warning
    assert "0.0.1" in warning
    assert VERSION in warning
    assert "docker compose pull" in warning


async def test_relay_refuses_a_server_with_an_unsupported_api_version(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("human_mcp.proxy.SUPPORTED_API_VERSIONS", range(3, 5))
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})

    with pytest.raises(SystemExit) as refused:
        await check_server_version(config)

    message = str(refused.value)
    assert f"API {API_VERSION}" in message
    assert VERSION in message
    assert "docker compose pull && docker compose up -d" in message


async def test_relay_warns_and_continues_when_the_server_is_older(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("human_mcp.proxy.VERSION_PATH", "/api/agent/no-such-route")
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})

    warning = await check_server_version(config)

    assert warning
    assert "older" in warning


async def test_relay_warns_about_the_token_when_the_server_rejects_it(
    server_url: str,
) -> None:
    config = Config.model_validate({"server_url": server_url, "token": "wrong"})

    warning = await check_server_version(config)

    assert warning
    assert "token" in warning
    assert "human-mcp connect" in warning
    assert "older" not in warning


def test_every_public_tool_is_listed_in_tool_names() -> None:
    public = {
        name
        for name, member in vars(HumanTools).items()
        if not name.startswith("_") and callable(member)
    }

    assert public == set(TOOL_NAMES)


async def test_the_add_on_sends_a_script_file_to_the_remote_server(
    server_url: str, tmp_path: Path
) -> None:
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})
    script = tmp_path / "script.sh"
    script.write_text("echo from-the-agent-machine")
    item_script = tmp_path / "item.sh"
    item_script.write_text("echo for-one-item")

    async with remote_client(config) as remote, Client(proxy_server(remote, wakes=False)) as agent:
        listed = await agent.call_tool("list_human_capabilities", {})
        assert listed.structured_content is not None
        task = TASK | {"token": listed.structured_content["token"]}
        items = [{"title": "Own", "script_file": str(item_script)}, {"title": "Shared"}]
        filed = await agent.call_tool(
            "request_human", task | {"script_file": str(script), "items": items}
        )
        missing = await agent.call_tool(
            "request_human", task | {"script_file": str(tmp_path / "missing")}
        )

    assert filed.structured_content is not None
    inbox = TestClient(
        create_app(Store(tmp_path / "server", human="ada")), base_url="http://127.0.0.1"
    )
    page = inbox.get("/").text
    assert "<pre>echo from-the-agent-machine</pre>" in page
    assert "<pre>echo for-one-item</pre>" in page
    assert missing.is_error and "Could not read script_file" in str(missing.content)
