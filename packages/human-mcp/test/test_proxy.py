from pathlib import Path

import httpx2
import pytest
from conftest import TOKEN
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from human_mcp import proxy
from human_mcp.cli import stdio
from human_mcp.config import Config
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
