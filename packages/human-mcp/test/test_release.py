import threading
from typing import Any

import anyio
import pytest
from conftest import TOKEN
from mcp import Client
from mcp.types import ListToolsResult

from human_mcp import release
from human_mcp.config import Config
from human_mcp.proxy import proxy_server, remote_client
from human_mcp.version import VERSION

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("latest", [VERSION, "0.0.9", "junk"])
def test_no_notice_without_a_newer_release(latest: str) -> None:
    assert release.notice_for(latest) is None


async def test_the_server_tells_an_agent_about_a_release_on_pypi(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setattr(release, "fetch_json", lambda url: {"info": {"version": "0.10.0"}})
    url = request.getfixturevalue("server_url")
    config = Config.model_validate({"server_url": url, "token": TOKEN})

    async with remote_client(config) as remote:
        with anyio.fail_after(5):
            while True:
                listed = await remote.call_tool("list_human_capabilities", {})
                assert listed.structured_content is not None
                if notice := listed.structured_content["update"]:
                    break
                await anyio.sleep(0.01)

    assert "0.10.0" in notice


def test_asking_for_the_notice_does_not_wait_for_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answered = threading.Event()

    def slow(url: str) -> object:
        answered.wait()
        raise OSError

    monkeypatch.setattr(release, "fetch_json", slow)
    notice = release.watch_releases()

    assert notice() is None
    answered.set()


async def test_the_relay_tells_an_agent_about_a_newer_release(server_url: str) -> None:
    """Even through a server too old to declare the notice in its tool's output."""
    config = Config.model_validate({"server_url": server_url, "token": TOKEN})
    async with remote_client(config) as remote:
        real_list = remote.list_tools

        async def list_as_old_server(**kwargs: Any) -> ListToolsResult:
            listed = (await real_list(**kwargs)).model_copy(deep=True)
            for tool in listed.tools:
                if tool.output_schema:
                    tool.output_schema.get("properties", {}).pop("update", None)
            return listed

        remote.list_tools = list_as_old_server  # type: ignore[method-assign, assignment]
        server = proxy_server(remote, wakes=False, update_notice=lambda: "newer release")
        async with Client(server) as agent:
            await agent.list_tools()
            listed = await agent.call_tool("list_human_capabilities", {})

    assert listed.structured_content is not None
    assert listed.structured_content["update"] == "newer release"
