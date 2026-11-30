"""Verify the live bridge's forwarding contract against a synthetic MCP server."""

import asyncio
import json
import sys
import tomllib
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import httpx2
import pytest
from mcp import types
from mcp.client import Client, ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError

from birdingbuddy_public.live import PUBLIC_MCP_URL, UpstreamHTTPClient, create_bridge, run_bridge


def test_exported_endpoint_and_release_metadata_agree():
    root = Path(__file__).resolve().parents[1]
    endpoint = "https://mcp.birdingbuddy.app/mcp"
    descriptor = json.loads((root / "server.json").read_text(encoding="utf-8"))
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert PUBLIC_MCP_URL == endpoint
    assert descriptor["remotes"] == [{"type": "streamable-http", "url": endpoint}]
    assert f"\n{endpoint}\n" in readme
    assert "onrender.com/mcp" not in readme

    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    assert project["name"] == "birdingbuddy-mcp"
    (locked_project,) = (
        package for package in lock["package"] if package.get("source") == {"editable": "."}
    )
    assert locked_project["name"] == project["name"]
    assert locked_project["version"] == project["version"] == descriptor["version"]
    citation = (root / "CITATION.cff").read_text(encoding="utf-8").splitlines()
    assert f'version: "{project["version"]}"' in citation
    assert version(project["name"]) == project["version"]

    # GitHub releases must not start a separate PyPI upload without approval.
    assert not (root / ".github" / "workflows" / "publish.yml").exists()


def test_public_mcp_bridge_forwards_discovery_and_request_scoped_results():
    names = {
        "search_places", "resolve_targets", "check_species_evidence", "find_birding_opportunities"
    }
    card_uri = "ui://birdingbuddy/hotspot-cards-0123456789abcdef.html"
    internal_uri = "ui://example/private.html"
    schema = {"type": "object", "properties": {"life_list": {"type": "array"}}}
    public_tools = [
        types.Tool(
            name=name, input_schema=schema, output_schema={"type": "object"},
            annotations=types.ToolAnnotations(read_only_hint=True),
            _meta={"securitySchemes": [{"type": "noauth"}], "ui": {"resourceUri": card_uri}},
        )
        for name in sorted(names)
    ]
    card = types.Resource(uri=card_uri, name="Test card", mime_type="text/html;profile=mcp-app")
    card_result = types.ReadResourceResult(contents=[
        types.TextResourceContents(uri=card_uri, mime_type=card.mime_type, text="<p>Test</p>"),
    ])
    requests = []

    async def list_tools(context, params):
        return types.ListToolsResult(tools=[
            *public_tools, types.Tool(name="private_tool", input_schema=schema),
        ])

    async def call_tool(context, params):
        requests.append((params.name, params.arguments))
        if params.arguments.get("destination") == "Busy":
            raise MCPError(-32000, "Busy", {"retry_after": 60})
        if params.arguments.get("destination") == "Missing":
            return types.CallToolResult(
                is_error=True, content=[],
                structured_content={"ok": False, "error": {"code": "place_not_found"}},
            )
        await context.session.report_progress(1, message="Finding birds")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text="Synthetic observation")],
            structured_content={"ok": True, "data": {
                "source": "synthetic", "matched": params.arguments.get("life_list", []),
            }},
            _meta={"test": "forwarded"},
        )

    async def list_resources(context, params):
        return types.ListResourcesResult(resources=[
            card, types.Resource(uri=internal_uri, name="Private"),
        ])

    async def read_resource(context, params):
        assert str(params.uri) == card_uri
        return card_result

    upstream = Server(
        "Public MCP fixture", instructions="Only use the Life List supplied for this request.",
        on_list_tools=list_tools, on_call_tool=call_tool, on_list_resources=list_resources,
        on_read_resource=read_resource,
    )

    async def scenario():
        async with Client(upstream) as remote, Client(create_bridge(remote)) as bridge:
            assert bridge.instructions == remote.instructions
            assert (await bridge.list_tools()).tools == public_tools
            assert (await bridge.list_resources()).resources == [card]
            assert (await bridge.read_resource(card_uri)).contents == card_result.contents
            with pytest.raises(MCPError, match="Unknown public BirdingBuddy card"):
                await bridge.read_resource(internal_uri)

            request = {
                "destination": "Test Marsh", "goal": "balanced", "requested_date": "2026-11-28",
                "recent_days": 7, "life_list_filter": "new_only", "life_list": ["Test Bird"],
            }
            progress = []

            async def collect_progress(value, total, message):
                progress.append((value, total, message))

            tool = "find_birding_opportunities"
            filtered = await bridge.call_tool(tool, request, progress_callback=collect_progress)
            assert filtered.content == [types.TextContent(type="text", text="Synthetic observation")]
            assert filtered.structured_content == {
                "ok": True, "data": {"source": "synthetic", "matched": ["Test Bird"]},
            }
            assert filtered.meta and filtered.meta["test"] == "forwarded"
            assert progress == [(1, None, "Finding birds")]

            fresh_request = {**request, "life_list_filter": "all"}
            del fresh_request["life_list"]
            fresh = await bridge.call_tool(tool, fresh_request)
            assert fresh.structured_content["data"]["matched"] == []

            missing = await bridge.call_tool(tool, {"destination": "Missing"})
            assert missing.is_error and missing.structured_content["error"]["code"] == "place_not_found"
            with pytest.raises(MCPError, match="Busy") as error:
                await bridge.call_tool(tool, {"destination": "Busy"})
            assert (error.value.code, error.value.data) == (-32000, {"retry_after": 60})

            with pytest.raises(MCPError, match="Unknown public BirdingBuddy tool"):
                await bridge.call_tool("private_tool", {})
            assert requests == [
                (tool, request), (tool, fresh_request), (tool, {"destination": "Missing"}),
                (tool, {"destination": "Busy"}),
            ]

    asyncio.run(scenario())


PROBE_FAILURES = [
    ("limited", "HTTP 429.*Wait at least 60 seconds", {"http_status": 429, "retry_after": "60"}),
    ("limited-no-hint", "HTTP 429.*Wait before", {"http_status": 429}),
    ("limited-bad-hint", "HTTP 429.*Wait before", {"http_status": 429}),
    ("limited-date", "HTTP 429.*at or after Sun, 06 Nov 1994",
     {"http_status": 429, "retry_after": "Sun, 06 Nov 1994 08:49:37 GMT"}),
    ("proxy", "client network or proxy denied", {"transport_error": "proxy"}),
    ("forbidden", "endpoint or an intermediary returned HTTP 403", {"http_status": 403}),
    ("connect", "Check your network, DNS and TLS", {"transport_error": "connection"}),
    ("timeout", "connection timed out", {"transport_error": "timeout"}),
]


@pytest.mark.parametrize("failure, message, data", PROBE_FAILURES)
@pytest.mark.parametrize("phase", ["initialize", "tools/list"])
def test_transport_diagnostics_cross_the_stdio_boundary(tmp_path, phase, failure, message, data):
    wire_log = tmp_path / "requests.jsonl"
    stderr = tmp_path / "stderr"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve()), str(wire_log), phase, failure],
    )

    async def scenario(errlog):
        async with stdio_client(parameters, errlog=errlog) as streams:
            if phase == "initialize":
                async with ClientSession(*streams, read_timeout_seconds=5) as session:
                    with pytest.raises(MCPError, match=message) as result:
                        await session.initialize()
            else:
                host = Client(_use_streams(streams), mode="legacy", read_timeout_seconds=5)
                async with host:
                    # Run a successful request alongside the upstream failure.
                    failed, resources = await asyncio.gather(
                        host.list_tools(), host.list_resources(), return_exceptions=True,
                    )
                    assert isinstance(failed, MCPError)
                    assert resources.resources == []
                    result = pytest.ExceptionInfo.from_exception(failed)
                    result.match(message)
                    with pytest.raises(MCPError, match="Upstream MCP error") as upstream:
                        await host.call_tool("search_places", {})
                    assert upstream.value.data == {"original": True}
            assert result.value.data == data

    with stderr.open("w") as errlog:
        asyncio.run(scenario(errlog))
    output = stderr.read_text()
    assert "fixture-private" not in output
    if phase == "initialize":
        assert len(output.splitlines()) == 1
        assert output.startswith("BirdingBuddy MCP: ")
    else:
        assert not output
    assert wire_log.read_text().splitlines().count(phase) == 1


@asynccontextmanager
async def _use_streams(streams):
    yield streams


async def _serve_transport_fixture(log_path, phase, failure):
    async def handle(request):
        if request.method == "GET":
            return httpx2.Response(405)
        message = json.loads(request.content)
        method = message["method"]
        with log_path.open("a") as log:
            print(method, file=log)
        if method == phase:
            if failure == "proxy":
                raise httpx2.ProxyError("403 Forbidden (fixture-private)")
            if failure == "connect":
                raise httpx2.ConnectError("fixture-private")
            if failure == "timeout":
                raise httpx2.ConnectTimeout("fixture-private")
            if failure == "forbidden":
                return httpx2.Response(403, text="fixture-private")
            hints = {
                "limited": "60",
                "limited-bad-hint": "fixture-private",
                "limited-date": "Sun, 06 Nov 1994 08:49:37 GMT",
            }
            headers = {"Retry-After": hints[failure]} if failure in hints else {}
            return httpx2.Response(429, headers=headers, text="fixture-private")

        if "id" not in message:
            return httpx2.Response(202)

        reply = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            reply["result"] = {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": "Fixture", "version": "1"},
                "capabilities": {"tools": {}, "resources": {}},
            }
        elif method == "resources/list":
            reply["result"] = {"resources": []}
        else:
            assert method == "tools/call"
            reply["error"] = {"code": -32602, "message": "Upstream MCP error", "data": {"original": True}}
            return httpx2.Response(400, json=reply)
        return httpx2.Response(200, json=reply)

    async with UpstreamHTTPClient(transport=httpx2.MockTransport(handle)) as http_client:
        await run_bridge(http_client)


if __name__ == "__main__":
    asyncio.run(_serve_transport_fixture(Path(sys.argv[1]), *sys.argv[2:]))
