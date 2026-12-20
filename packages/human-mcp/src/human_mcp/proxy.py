from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server, ServerRequestContext, stdio
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
)

from human_mcp.config import Config
from human_mcp.tools import instructions


@asynccontextmanager
async def remote_client(config: Config) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {config.token_value}"} if config.token_value else None
    async with httpx2.AsyncClient(
        headers=headers, timeout=httpx2.Timeout(30.0, read=300.0)
    ) as http:
        transport = streamable_http_client(f"{config.client_url}/mcp", http_client=http)
        async with Client(transport) as client:
            yield client


def proxy_server(remote: Client, wakes: bool) -> Server:
    async def list_tools(
        _: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return await remote.list_tools(cursor=params.cursor if params else None)

    async def call_tool(_: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        return await remote.call_tool(params.name, params.arguments)

    return Server(
        "human",
        instructions=instructions(wakes),
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


def run_proxy(config: Config) -> None:
    async def serve() -> None:
        async with remote_client(config) as remote, stdio.stdio_server() as (read, write):
            server = proxy_server(remote, config.wakes)
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)
