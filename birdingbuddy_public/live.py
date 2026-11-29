"""Expose BirdingBuddy's public Streamable HTTP tools to stdio hosts."""

import asyncio
import json
import re
import sys
from contextlib import AsyncExitStack
from email.utils import format_datetime, parsedate_to_datetime

import httpx2

from mcp import types
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError


PUBLIC_MCP_URL = "https://birdingbuddy.onrender.com/mcp"
PUBLIC_TOOLS = frozenset({
    "search_places", "resolve_targets", "check_species_evidence", "find_birding_opportunities"
})
CARD_URI = re.compile(r"ui://birdingbuddy/hotspot-cards-(?:[0-9a-f]{16}|v1)\.html")
# Allow time for both the hosted report queue (80s) and tool execution (70s).
REQUEST_TIMEOUT_SECONDS = 165


def valid_retry_after(value: str) -> str | None:
    if re.fullmatch(r"[0-9]{1,10}", value):
        return value
    if len(value) != 29 or not value.endswith(" GMT"):
        return None
    try:
        date = parsedate_to_datetime(value)
        if format_datetime(date, usegmt=True) == value:
            return value
    except (ValueError, OverflowError):
        pass
    return None


class UpstreamHTTPClient(httpx2.AsyncClient):
    """Convert HTTP failures the SDK cannot relay into request-scoped MCP errors."""

    initialization_diagnostic: str | None = None

    async def send(self, request, *args, **kwargs):
        try:
            response = await super().send(request, *args, **kwargs)
        except httpx2.ProxyError as exc:
            denied = re.match(r"^(403 Forbidden|407 Proxy Authentication Required)\b", str(exc))
            detail = "denied" if denied else "could not establish"
            error = types.ErrorData(
                code=types.INTERNAL_ERROR,
                message=f"The client network or proxy {detail} the BirdingBuddy connection. "
                "Check with your network administrator.",
                data={"transport_error": "proxy"},
            )
        except httpx2.TimeoutException:
            error = types.ErrorData(
                code=types.INTERNAL_ERROR,
                message="The BirdingBuddy connection timed out. Check connectivity and retry manually.",
                data={"transport_error": "timeout"},
            )
        except httpx2.RequestError:
            error = types.ErrorData(
                code=types.INTERNAL_ERROR,
                message="Could not connect to BirdingBuddy. Check your network, DNS and TLS settings.",
                data={"transport_error": "connection"},
            )
        else:
            if request.method != "POST" or response.status_code not in (403, 429):
                return response
            status = response.status_code
            data = {"http_status": status}
            if status == 403:
                message = "The BirdingBuddy endpoint or an intermediary returned HTTP 403 Forbidden."
            else:
                message = "The BirdingBuddy endpoint returned HTTP 429 Too Many Requests."
                retry_after = valid_retry_after(response.headers.get("Retry-After", ""))
                if retry_after is None:
                    message += " Wait before retrying manually."
                else:
                    data["retry_after"] = retry_after
                    if retry_after.isdigit():
                        message += f" Wait at least {retry_after} seconds before retrying manually."
                    else:
                        message += f" Retry manually at or after {retry_after}."
            await response.aclose()
            error = types.ErrorData(code=types.INTERNAL_ERROR, message=message, data=data)

        # The SDK writes a JSON-RPC object on each POST. Notifications have no ID
        # and must not receive an error reply or tear down other in-flight calls.
        if request.method == "POST":
            outgoing = json.loads(request.content)
            if "id" in outgoing:
                if outgoing.get("method") == "initialize":
                    self.initialization_diagnostic = error.message
                reply = types.JSONRPCError(jsonrpc="2.0", id=outgoing["id"], error=error)
                return httpx2.Response(200, json=reply.model_dump(by_alias=True, exclude_unset=True))
        return httpx2.Response(202)


def create_bridge(remote: Client, *, startup_ok: bool = True) -> Server:
    async def list_tools(context, params):
        result = await remote.list_tools(cursor=params.cursor if params else None)
        return result.model_copy(update={
            "tools": [tool for tool in result.tools if tool.name in PUBLIC_TOOLS],
        })

    async def call_tool(context, params):
        if params.name not in PUBLIC_TOOLS:
            raise MCPError(types.INVALID_PARAMS, "Unknown public BirdingBuddy tool")
        return await remote.session.call_tool(
            params.name, params.arguments, progress_callback=context.session.report_progress,
        )

    async def list_resources(context, params):
        result = await remote.list_resources(cursor=params.cursor if params else None)
        return result.model_copy(update={
            "resources": [item for item in result.resources if CARD_URI.fullmatch(str(item.uri))],
        })

    async def read_resource(context, params):
        uri = str(params.uri)
        if not CARD_URI.fullmatch(uri):
            raise MCPError(types.INVALID_PARAMS, "Unknown public BirdingBuddy card")
        return await remote.session.read_resource(uri)

    return Server(
        "BirdingBuddy",
        instructions=remote.instructions if startup_ok else None,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_read_resource=read_resource,
    )


async def run_bridge(http_client: UpstreamHTTPClient):
    # The hosted public endpoint is stateless and never needs a session DELETE.
    transport = streamable_http_client(
        PUBLIC_MCP_URL, http_client=http_client, terminate_on_close=False,
    )
    remote = Client(transport, mode="legacy", read_timeout_seconds=REQUEST_TIMEOUT_SECONDS)
    async with AsyncExitStack() as stack:
        startup_error = None
        try:
            await stack.enter_async_context(remote)
        except* MCPError as failures:
            # Client.__aenter__ unwinds nested SDK task groups on a rejected handshake.
            failure = failures
            while isinstance(failure, BaseExceptionGroup) and len(failure.exceptions) == 1:
                failure = failure.exceptions[0]
            if not isinstance(failure, MCPError):
                raise
            startup_error = failure
            diagnostic = (
                http_client.initialization_diagnostic
                or "The MCP handshake failed. Check your host's MCP error details."
            )
            print(f"BirdingBuddy MCP: {diagnostic}", file=sys.stderr, flush=True)

        server = create_bridge(remote, startup_ok=startup_error is None)

        if startup_error is not None:
            async def reject_request(context, call_next):
                raise startup_error

            server.middleware.insert(0, reject_request)

        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())


async def run():
    # Match the SDK HTTP defaults, including the longer read timeout for SSE.
    async with UpstreamHTTPClient(timeout=httpx2.Timeout(30.0, read=300.0)) as http_client:
        await run_bridge(http_client)


def main():
    asyncio.run(run())
