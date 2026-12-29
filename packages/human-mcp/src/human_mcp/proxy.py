import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import anyio
import httpx2
from anyio import to_thread
from anyio.abc import TaskGroup
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server, ServerRequestContext, stdio
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import (
    CallToolRequest,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
)

from human_mcp.config import Config
from human_mcp.release import UpdateNotice, watch_releases
from human_mcp.script import read_script
from human_mcp.tools import TOOL_NAMES, instructions
from human_mcp.version import (
    API_VERSION,
    SERVER_UPDATE_COMMAND,
    SUPPORTED_API_VERSIONS,
    VERSION,
    VERSION_PATH,
)

UPDATE_HINT = (
    f"Update the server ({SERVER_UPDATE_COMMAND}) or update the human-mcp plugin so both match."
)


def refusal(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


def with_script_content(arguments: dict[str, Any]) -> dict[str, Any]:
    """Replace each script_file with its content, which the remote server cannot read."""
    if isinstance(items := arguments.get("items"), list):
        arguments = arguments | {
            "items": [
                with_script_content(item) if isinstance(item, dict) else item for item in items
            ]
        }
    if not isinstance(path := arguments.get("script_file"), str):
        return arguments
    rest = {name: value for name, value in arguments.items() if name != "script_file"}
    return rest | {"script_content": read_script(path)}


class Remote:
    """A client to the remote server that reconnects when the connection or session is gone."""

    def __init__(self, config: Config, tasks: TaskGroup) -> None:
        self.config = config
        self.tasks = tasks
        self.client: Client | None = None
        self.stop: anyio.Event | None = None
        self.lock = anyio.Lock()

    async def connect(self) -> Client:
        async with self.lock:
            if self.client is None:
                ready = anyio.Event()
                stop = anyio.Event()
                opened: list[Client] = []
                self.tasks.start_soon(self.run, opened, ready, stop)
                try:
                    await ready.wait()
                except BaseException:
                    stop.set()
                    raise
                if not opened:
                    raise ConnectionError(f"Could not connect to {self.config.client_url}")
                self.client, self.stop = opened[0], stop
            return self.client

    async def run(self, opened: list[Client], ready: anyio.Event, stop: anyio.Event) -> None:
        # The client lives in its own task so a dropped connection cannot cancel the caller.
        with suppress(Exception):
            async with open_client(self.config) as client:
                opened.append(client)
                ready.set()
                await stop.wait()
        ready.set()

    async def close(self, failed: Client | None = None) -> None:
        if failed is not None and failed is not self.client:
            return
        stop, self.stop, self.client = self.stop, None, None
        if stop is not None:
            stop.set()

    async def request[T](self, send: Callable[[Client], Awaitable[T]]) -> T:
        # Only a failed connect is retried: once a request is sent, it may have been delivered.
        try:
            client = await self.connect()
        except ConnectionError:
            client = await self.connect()
        try:
            return await send(client)
        except Exception:
            await self.close(client)
            raise

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        return await self.request(lambda client: client.list_tools(cursor=cursor))

    async def call_tool(self, name: str, arguments: dict[str, Any] | None) -> CallToolResult:
        # A session request skips the output schema check.
        request = CallToolRequest(params=CallToolRequestParams(name=name, arguments=arguments))
        return await self.request(
            lambda client: client.session.send_request(request, CallToolResult)
        )


@asynccontextmanager
async def open_client(config: Config) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {config.token_value}"} if config.token_value else None
    async with httpx2.AsyncClient(
        headers=headers, timeout=httpx2.Timeout(30.0, read=300.0)
    ) as http:
        transport = streamable_http_client(f"{config.client_url}/mcp", http_client=http)
        async with Client(transport) as client:
            yield client


@asynccontextmanager
async def remote_client(config: Config) -> AsyncIterator[Remote]:
    async with anyio.create_task_group() as tasks:
        remote = Remote(config, tasks)
        await remote.connect()
        try:
            yield remote
        finally:
            await remote.close()


async def check_server_version(config: Config) -> str | None:
    """Return a warning to print, or None. Raise SystemExit if the API is unsupported."""
    headers = {"Authorization": f"Bearer {config.token_value}"} if config.token_value else None
    async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(10.0)) as http:
        try:
            response = await http.get(f"{config.client_url}{VERSION_PATH}")
        except httpx2.HTTPError as error:
            return (
                f"human-mcp {VERSION} could not reach {config.client_url}: {error!r}. Continuing."
            )
    prefix = f"human-mcp {VERSION} could not read the server version at {config.client_url}"
    if response.status_code == 404:
        return f"{prefix}. The server may be older. Continuing."
    if response.status_code == 401:
        return f"{prefix}: the token was rejected. Run human-mcp connect to set it. Continuing."
    if response.status_code != 200:
        return f"{prefix}: the server answered {response.status_code}. Continuing."
    try:
        info = response.json()
    except ValueError:
        info = None
    if not isinstance(info, dict) or not isinstance(info.get("api_version"), int):
        return f"{prefix}: the answer was not version info. Continuing."
    server_api, server_version = info["api_version"], info.get("version")
    if server_api not in SUPPORTED_API_VERSIONS:
        raise SystemExit(
            f"human-mcp {VERSION} (API {API_VERSION}) cannot talk to the server at"
            f" {config.client_url}: it runs {server_version} (API {server_api})."
            f" {UPDATE_HINT}"
        )
    if server_version != VERSION:
        return f"human-mcp {VERSION} is talking to a server on {server_version}. {UPDATE_HINT}"
    return None


def with_update(result: CallToolResult, notice: str | None) -> CallToolResult:
    if notice is None or result.structured_content is None:
        return result
    structured = result.structured_content | {"update": notice}
    text = TextContent(type="text", text=json.dumps(structured, indent=2))
    return result.model_copy(update={"structured_content": structured, "content": [text]})


def proxy_server(remote: Remote, wakes: bool, update_notice: UpdateNotice = lambda: None) -> Server:
    async def list_tools(
        _: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        listed = await remote.list_tools(cursor=params.cursor if params else None)
        listed.tools = [tool for tool in listed.tools if tool.name in TOOL_NAMES]
        for tool in listed.tools:
            # An older server does not declare the notice, so the client would refuse it.
            if tool.name == "list_human_capabilities" and tool.output_schema:
                tool.output_schema["properties"].setdefault("update", {"type": "string"})
        return listed

    async def call_tool(_: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        if params.name not in TOOL_NAMES:
            return refusal(f"Unknown tool: {params.name}")
        arguments = params.arguments
        if params.name == "request_human" and arguments:
            try:
                arguments = await to_thread.run_sync(with_script_content, arguments)
            except ToolError as error:
                return refusal(str(error))
        result = await remote.call_tool(params.name, arguments)
        if params.name == "list_human_capabilities":
            return with_update(result, update_notice())
        return result

    return Server(
        "human",
        instructions=instructions(wakes),
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def run_proxy(config: Config) -> None:
    async def serve() -> None:
        if warning := await check_server_version(config):
            print(warning, file=sys.stderr)
        update_notice = watch_releases()
        async with remote_client(config) as remote, stdio.stdio_server() as (read, write):
            server = proxy_server(remote, config.wakes, update_notice)
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)
