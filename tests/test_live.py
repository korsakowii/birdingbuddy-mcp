"""Verify the live bridge's forwarding contract against a synthetic MCP server."""

import asyncio
import json
import socket
from secrets import token_bytes
import sys
import time
import tomllib
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from threading import Thread

import httpx2
import pytest
import uvicorn
from mcp import types
from mcp.client import Client, ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.lowlevel import Server
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.shared.exceptions import MCPError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from birdingbuddy_public import live
from birdingbuddy_public.live import (
    PUBLIC_MCP_URL, UpstreamHTTPClient, create_bridge, negotiate_remote, run_bridge,
)


def test_exported_endpoint_and_release_metadata_agree():
    root = Path(__file__).resolve().parents[1]
    endpoint = "https://mcp.birdingbuddy.app/mcp"
    descriptor = json.loads((root / "server.json").read_text(encoding="utf-8"))
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert PUBLIC_MCP_URL == endpoint
    assert "remotes" not in descriptor
    assert descriptor["name"] == "io.github.korsakowii/birdingbuddy-mcp-stdio"
    assert f"<!-- mcp-name: {descriptor['name']} -->" in readme
    assert f"\n{endpoint}\n" in readme
    assert "onrender.com/mcp" not in readme

    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    assert project["name"] == "birdingbuddy-mcp"
    assert descriptor["packages"] == [{
        "registryType": "pypi",
        "identifier": project["name"],
        "version": project["version"],
        "runtimeHint": "uvx",
        "transport": {"type": "stdio"},
    }]
    assert project["scripts"][project["name"]] == project["scripts"]["birdingbuddy-stdio"]
    (locked_project,) = (
        package for package in lock["package"] if package.get("source") == {"editable": "."}
    )
    assert locked_project["name"] == project["name"]
    assert locked_project["version"] == project["version"] == descriptor["version"]
    citation = (root / "CITATION.cff").read_text(encoding="utf-8").splitlines()
    assert f'version: "{project["version"]}"' in citation
    assert version(project["name"]) == project["version"]
    assert live.UPSTREAM_CLIENT.version == project["version"]
    assert (root / "birdingbuddy_public/version.txt").read_bytes() == f"{project['version']}\n".encode("ascii")

    # GitHub releases must not start a separate PyPI upload without approval.
    assert not (root / ".github" / "workflows" / "publish.yml").exists()


@pytest.mark.parametrize("mode", ["legacy", "auto"])
def test_public_mcp_bridge_forwards_discovery_and_request_scoped_results(mode):
    names = {
        "search_places", "resolve_targets", "check_species_evidence", "find_birding_opportunities"
    }
    card_uri = "ui://birdingbuddy/hotspot-cards-0123456789abcdef.html"
    internal_uri = "ui://example/private.html"
    schema = {"type": "object", "properties": {"life_list": {"type": "array"}}}
    opportunity_schema = {"type": "object", "properties": {
        **schema["properties"], "require_recent_target": {"type": "boolean", "default": False},
    }}
    notice = {
        "source_id": "timezone_boundary_builder",
        "source_name": "Timezone Boundary Builder",
        "source_url": "https://github.com/evansiroky/timezone-boundary-builder",
        "contributors": "© OpenStreetMap contributors",
        "license_name": "ODbL 1.0",
        "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
    }
    public_tools = [
        types.Tool(
            name=name,
            input_schema=opportunity_schema if name == "find_birding_opportunities" else schema,
            output_schema={"type": "object"},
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
        if params.arguments.get("require_recent_target"):
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Synthetic covered-empty result")],
                structured_content={"ok": True, "data": {
                    "recommendations": [], "timezone_boundary_notice": notice,
                }},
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
        async with (
            Client(upstream, mode=mode) as remote,
            Client(create_bridge(remote.session), mode=mode) as bridge,
        ):
            expected_protocol = "2026-07-28" if mode == "auto" else "2025-11-25"
            assert remote.protocol_version == bridge.protocol_version == expected_protocol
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

            assert "timezone_boundary_notice" not in fresh.structured_content["data"]

            strict_request = {
                "destination": "Test Marsh", "goal": "closest", "targets": ["Test Bird"],
                "require_recent_target": True,
            }
            strict = await bridge.call_tool(tool, strict_request)
            assert strict.structured_content == {"ok": True, "data": {
                "recommendations": [], "timezone_boundary_notice": notice,
            }}
            assert strict.content == [
                types.TextContent(type="text", text="Synthetic covered-empty result"),
            ]

            missing = await bridge.call_tool(tool, {"destination": "Missing"})
            assert missing.is_error and missing.structured_content["error"]["code"] == "place_not_found"
            with pytest.raises(MCPError, match="Busy") as error:
                await bridge.call_tool(tool, {"destination": "Busy"})
            assert (error.value.code, error.value.data) == (-32000, {"retry_after": 60})

            with pytest.raises(MCPError, match="Unknown public BirdingBuddy tool"):
                await bridge.call_tool("private_tool", {})
            assert requests == [
                (tool, request), (tool, fresh_request), (tool, strict_request),
                (tool, {"destination": "Missing"}),
                (tool, {"destination": "Busy"}),
            ]

    asyncio.run(scenario())


class _NegotiationFixture:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.result = None

    async def send_discover(self, version):
        self.calls.append(("discover", version))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def initialize(self):
        self.calls.append(("initialize", None))

    def adopt(self, result):
        self.result = result
        self.calls.append(("adopt", None))


@pytest.mark.parametrize("versions, outcome", [
    (["2026-07-28"], "adopt"),
    (["2025-11-25"], "initialize"),
    (["2025-11-25", "2026-07-28"], "adopt"),
])
def test_modern_negotiation_uses_positive_version_evidence(versions, outcome):
    remote = _NegotiationFixture({"supportedVersions": versions, "capabilities": {}})
    asyncio.run(negotiate_remote(remote))
    assert remote.calls == [("discover", "2026-07-28"), (outcome, None)]


@pytest.mark.parametrize("error", [
    MCPError(types.METHOD_NOT_FOUND, "Legacy method not found"),
    MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "Legacy only", {
        "supported": ["2025-11-25"], "requested": "2026-07-28",
    }),
])
def test_negotiation_falls_back_for_explicit_legacy_errors(error):
    remote = _NegotiationFixture(error)
    asyncio.run(negotiate_remote(remote))
    assert remote.calls == [("discover", "2026-07-28"), ("initialize", None)]


@pytest.mark.parametrize("error", [
    MCPError(types.INTERNAL_ERROR, "Rate limited", {"http_status": 429, "retry_after": "60"}),
    MCPError(types.INTERNAL_ERROR, "Forbidden", {"http_status": 403}),
    MCPError(types.INTERNAL_ERROR, "Network", {"transport_error": "connection"}),
    MCPError(-32001, "Request timed out"),
    MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "Unknown version", {
        "supported": ["2099-01-01"], "requested": "2026-07-28",
    }),
    MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "Wrong discovery version", {
        "supported": ["2025-11-25"], "requested": "2099-01-01",
    }),
    MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "Malformed support data", {}),
])
def test_negotiation_does_not_retry_operational_or_incompatible_errors(error):
    remote = _NegotiationFixture(error)
    with pytest.raises(MCPError) as result:
        asyncio.run(negotiate_remote(remote))
    assert result.value is error
    assert remote.calls == [("discover", "2026-07-28")]


@pytest.mark.parametrize("response", [
    {},
    {"supportedVersions": ["2099-01-01"], "capabilities": {}},
])
def test_invalid_or_incompatible_discovery_does_not_downgrade(response):
    remote = _NegotiationFixture(response)
    with pytest.raises(MCPError):
        asyncio.run(negotiate_remote(remote))
    assert remote.calls == [("discover", "2026-07-28")]


@pytest.mark.parametrize("upstream_mode", ["legacy", "auto"])
@pytest.mark.parametrize("host_mode", ["legacy", "auto"])
def test_prompt_relay_preserves_public_catalog_arguments_and_pagination(upstream_mode, host_mode):
    public = types.Prompt(
        name="find_target_species", title="Find a target species",
        description="Plan a synthetic target search",
        arguments=[types.PromptArgument(name="target", required=True)],
    )
    private = types.Prompt(name="private_prompt")
    prompt_result = types.GetPromptResult(
        description="Fixture only",
        messages=[types.PromptMessage(
            role="user", content=types.TextContent(type="text", text="Synthetic workflow"),
        )],
    )
    requests = []

    async def list_prompts(context, params):
        cursor = params.cursor if params else None
        requests.append(("list", cursor))
        if cursor is None:
            return types.ListPromptsResult(prompts=[private], next_cursor="page-two")
        assert cursor == "page-two"
        return types.ListPromptsResult(prompts=[public])

    async def get_prompt(context, params):
        requests.append(("get", params.name, params.arguments))
        if params.arguments != {"target": "Fixture Bird"}:
            raise MCPError(types.INVALID_PARAMS, "Missing or invalid target")
        return prompt_result

    upstream = Server("Synthetic prompts", on_list_prompts=list_prompts, on_get_prompt=get_prompt)

    async def scenario():
        async with Client(upstream, mode=upstream_mode) as remote:
            local = create_bridge(remote.session)
            async with Client(local, mode=host_mode) as bridge:
                assert bridge.server_capabilities.prompts is not None
                assert not bridge.server_capabilities.prompts.list_changed
                first = await bridge.list_prompts()
                assert first.prompts == [] and first.next_cursor == "page-two"
                second = await bridge.list_prompts(cursor=first.next_cursor)
                assert second.prompts == [public] and second.next_cursor is None
                rendered = await bridge.get_prompt(public.name, {"target": "Fixture Bird"})
                assert rendered.description == prompt_result.description
                assert rendered.messages == prompt_result.messages
                with pytest.raises(MCPError, match="Unknown public BirdingBuddy prompt"):
                    await bridge.get_prompt(private.name, {})
                with pytest.raises(MCPError, match="Missing or invalid target"):
                    await bridge.get_prompt(public.name, {})

    asyncio.run(scenario())
    assert requests == [
        ("list", None), ("list", "page-two"),
        ("get", "find_target_species", {"target": "Fixture Bird"}),
        ("get", "find_target_species", {}),
    ]


@pytest.mark.parametrize("host_mode", ["legacy", "auto"])
def test_prompt_capability_is_not_invented_when_upstream_has_none(host_mode):
    async def scenario():
        async with Client(Server("No prompts")) as remote:
            async with Client(create_bridge(remote.session), mode=host_mode) as bridge:
                assert bridge.server_capabilities.prompts is None
                with pytest.raises(MCPError) as result:
                    await bridge.list_prompts()
                assert result.value.code == types.METHOD_NOT_FOUND

    asyncio.run(scenario())


def test_bridge_rejects_unverified_continuation_before_upstream():
    calls = []

    async def call_tool(context, params):
        calls.append(params)
        return types.CallToolResult(content=[])

    async def scenario():
        async with Client(Server("Fixture", on_call_tool=call_tool)) as remote:
            async with Client(create_bridge(remote.session)) as bridge:
                with pytest.raises(MCPError, match="cannot resume interactive input"):
                    await bridge.session.call_tool(
                        "find_birding_opportunities", {"destination": "Fixture"},
                        request_state="not-authorized-by-upstream",
                    )

    asyncio.run(scenario())
    assert calls == []


def test_bridge_keeps_concurrent_interactive_results_terminal():
    calls = []
    hosts_asked = []
    both_started = asyncio.Event()

    async def call_tool(context, params):
        assert context.session.client_capabilities.elicitation is None
        destination = params.arguments["destination"]
        calls.append(destination)
        if len(calls) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=5)
        if destination == "Conversational fallback":
            return types.CallToolResult(
                content=[], is_error=True, structured_content={"error": {"code": "ambiguous_place"}},
            )
        return types.InputRequiredResult(request_state="upstream-only-state")

    async def elicit(context, params):
        hosts_asked.append(params)
        return types.ElicitResult(action="cancel")

    async def scenario():
        upstream = Server("Interactive fixture", on_call_tool=call_tool)
        async with Client(upstream, mode="2026-07-28") as remote:
            bridge = create_bridge(remote.session)
            async with Client(bridge, mode="2026-07-28", elicitation_callback=elicit) as host:
                tool = "find_birding_opportunities"
                fallback, interim = await asyncio.gather(
                    host.call_tool(tool, {"destination": "Conversational fallback"}),
                    host.call_tool(tool, {"destination": "Unexpected interim"}),
                    return_exceptions=True,
                )
                assert fallback.structured_content == {"error": {"code": "ambiguous_place"}}
                assert isinstance(interim, MCPError)
                assert interim.code == types.INVALID_REQUEST
                assert "upstream-only-state" not in str(interim)

    asyncio.run(scenario())
    assert sorted(calls) == ["Conversational fallback", "Unexpected interim"]
    assert hosts_asked == []


@pytest.mark.parametrize(
    "upstream_era", ["modern", "legacy", "legacy-version", "legacy-no-prompts", "legacy-forced"],
)
@pytest.mark.parametrize("host_mode", ["legacy", "auto"])
def test_negotiation_and_prompts_cross_stdio_boundary(tmp_path, upstream_era, host_mode):
    wire_log = tmp_path / "requests.jsonl"
    stderr = tmp_path / "stderr"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve()), str(wire_log), "success", upstream_era],
    )

    async def scenario(errlog):
        async with stdio_client(parameters, errlog=errlog) as streams:
            async with Client(_use_streams(streams), mode=host_mode, read_timeout_seconds=5) as host:
                assert host.protocol_version == ("2026-07-28" if host_mode == "auto" else "2025-11-25")
                if upstream_era == "legacy-no-prompts":
                    assert host.server_capabilities.prompts is None
                    with pytest.raises(MCPError) as error:
                        await host.list_prompts()
                    assert error.value.code == types.METHOD_NOT_FOUND
                else:
                    assert host.server_capabilities.prompts is not None
                    result = await host.list_prompts()
                    assert [prompt.name for prompt in result.prompts] == ["find_target_species"]
                    prompt = await host.get_prompt("find_target_species", {"target": "Fixture Bird"})
                    assert prompt.messages == [
                        types.PromptMessage(role="user", content=types.TextContent(type="text", text="Fixture only")),
                    ]
                assert (await host.list_resources()).resources == []

    with stderr.open("w") as errlog:
        asyncio.run(scenario(errlog))
    methods = wire_log.read_text().splitlines()
    assert methods.count("server/discover") == (0 if upstream_era == "legacy-forced" else 1)
    assert methods.count("initialize") == (0 if upstream_era == "modern" else 1)
    if upstream_era == "legacy-no-prompts":
        assert "prompts/list" not in methods and "prompts/get" not in methods
    else:
        assert methods.count("prompts/list") == methods.count("prompts/get") == 1
    assert "tools/call" not in methods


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

DISCOVERY_FAILURES = [
    ("bare-404", "discovery returned HTTP 404", {"http_status": 404}),
    ("mismatched-400", "discovery returned HTTP 400", {"http_status": 400}),
    ("mismatched-404", "discovery returned HTTP 404", {"http_status": 404}),
    ("permission-401", "discovery returned HTTP 401", {"http_status": 401}),
    ("gateway-503", "discovery returned HTTP 503", {"http_status": 503}),
]


@pytest.mark.parametrize(
    "phase, failure, message, data",
    [(phase, *case) for phase in ("server/discover", "initialize", "tools/list") for case in PROBE_FAILURES]
    + [("server/discover", *case) for case in DISCOVERY_FAILURES]
    + [("tools/call", *case) for case in PROBE_FAILURES if case[0] in {"limited", "timeout"}],
)
def test_transport_diagnostics_cross_the_stdio_boundary(tmp_path, phase, failure, message, data):
    wire_log = tmp_path / "requests.jsonl"
    stderr = tmp_path / "stderr"
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve()), str(wire_log), phase, failure],
    )

    async def scenario(errlog):
        async with stdio_client(parameters, errlog=errlog) as streams:
            if phase in {"server/discover", "initialize"}:
                async with ClientSession(*streams, read_timeout_seconds=5) as session:
                    with pytest.raises(MCPError, match=message) as result:
                        await session.initialize()
            else:
                host = Client(_use_streams(streams), mode="legacy", read_timeout_seconds=5)
                async with host:
                    # Run a successful request alongside the upstream failure.
                    request = (
                        host.call_tool("search_places", {}) if phase == "tools/call" else host.list_tools()
                    )
                    failed, resources = await asyncio.gather(
                        request, host.list_resources(), return_exceptions=True,
                    )
                    assert isinstance(failed, MCPError)
                    assert resources.resources == []
                    result = pytest.ExceptionInfo.from_exception(failed)
                    result.match(message)
                    if phase == "tools/list":
                        with pytest.raises(MCPError, match="Upstream MCP error") as upstream:
                            await host.call_tool("search_places", {})
                        assert upstream.value.data == {"original": True}
            assert result.value.data == data

    with stderr.open("w") as errlog:
        asyncio.run(scenario(errlog))
    output = stderr.read_text()
    assert "fixture-private" not in output
    if phase in {"server/discover", "initialize"}:
        assert len(output.splitlines()) == 1
        assert output.startswith("BirdingBuddy MCP: ")
    else:
        assert not output
    methods = wire_log.read_text().splitlines()
    assert methods.count(phase) == 1
    if phase == "server/discover":
        assert "initialize" not in methods
    else:
        assert methods.count("server/discover") == 1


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
            if failure == "bare-404":
                return httpx2.Response(404, text="fixture-private")
            if failure in {"mismatched-400", "mismatched-404", "permission-401", "gateway-503"}:
                return httpx2.Response(int(failure[-3:]), json={
                    "jsonrpc": "2.0",
                    "id": "other-request" if failure.startswith("mismatched-") else message["id"],
                    "error": {"code": types.METHOD_NOT_FOUND, "message": "fixture-private"},
                })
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
        modern = phase == "success" and failure == "modern"
        capabilities = {"tools": {}, "resources": {}}
        if phase == "success" and failure != "legacy-no-prompts":
            capabilities["prompts"] = {}
        if modern:
            assert request.headers.get("Mcp-Protocol-Version") == "2026-07-28"
        if method == "server/discover":
            if modern:
                reply["result"] = {"supportedVersions": ["2026-07-28"], "capabilities": capabilities}
            elif failure == "legacy-version":
                reply["error"] = {
                    "code": types.UNSUPPORTED_PROTOCOL_VERSION,
                    "message": "Legacy only",
                    "data": {"supported": ["2025-11-25"], "requested": "2026-07-28"},
                }
                return httpx2.Response(400, json=reply)
            else:
                reply["error"] = {"code": types.METHOD_NOT_FOUND, "message": "Method not found"}
                return httpx2.Response(404, json=reply)
        elif method == "initialize":
            reply["result"] = {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": "Fixture", "version": "1"},
                "capabilities": capabilities,
            }
        elif method == "resources/list":
            reply["result"] = {"resources": []}
        elif phase == "success" and method == "prompts/list":
            reply["result"] = {"prompts": [{"name": "private_prompt"}, {"name": "find_target_species"}]}
        elif phase == "success" and method == "prompts/get":
            assert message["params"]["name"] == "find_target_species"
            assert message["params"]["arguments"] == {"target": "Fixture Bird"}
            reply["result"] = {"messages": [{"role": "user", "content": {"type": "text", "text": "Fixture only"}}]}
        else:
            assert method == "tools/call"
            reply["error"] = {"code": -32602, "message": "Upstream MCP error", "data": {"original": True}}
            return httpx2.Response(400, json=reply)
        if modern and "result" in reply:
            reply["result"]["resultType"] = "complete"
            if method in {"server/discover", "resources/list", "prompts/list"}:
                reply["result"].update(ttlMs=0, cacheScope="private")
        return httpx2.Response(200, json=reply)

    async with UpstreamHTTPClient(transport=httpx2.MockTransport(handle)) as http_client:
        await run_bridge(http_client, protocol="legacy" if failure == "legacy-forced" else "auto")


def test_cold_start_default_legacy_and_auto_deadline_use_real_loopback_http(tmp_path):
    methods = {"auto": [], "default": []}
    cold_delay = 10.5  # Both upstream paths take longer than SDK discovery's actual deadline.

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            mode = self.path.lstrip("/")
            method = request["method"]
            methods[mode].append(method)
            if "id" not in request:
                self.send_response(202)
                self.end_headers()
                return
            if method in {"server/discover", "initialize"}:
                time.sleep(cold_delay)
            if method == "server/discover":
                result = {
                    "resultType": "complete", "supportedVersions": ["2026-07-28"],
                    "capabilities": {}, "ttlMs": 0, "cacheScope": "private",
                }
            elif method == "initialize":
                result = {
                    "protocolVersion": "2025-11-25",
                    "serverInfo": {"name": "Cold fixture", "version": "1"},
                    "capabilities": {"resources": {}, "prompts": {}},
                }
            elif method == "prompts/get":
                result = {"messages": [{"role": "user", "content": {"type": "text", "text": "Cold fixture"}}]}
            else:
                raise AssertionError(method)
            payload = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                if method != "server/discover":
                    raise

        def do_GET(self):
            self.send_response(405)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    async def connect(port, mode):
        env = {"NO_PROXY": "127.0.0.1"}
        if mode == "auto":
            env[live.PROTOCOL_ENV] = mode
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(Path(__file__).resolve()), "loopback", f"http://127.0.0.1:{port}/{mode}"],
            env=env,
        )
        with (tmp_path / f"{mode}.stderr").open("w") as errlog:
            async with stdio_client(params, errlog=errlog) as streams:
                async with ClientSession(*streams, read_timeout_seconds=20) as host:
                    if mode == "auto":
                        with pytest.raises(MCPError) as result:
                            await host.initialize()
                        assert result.value.code == -32001
                    else:
                        initialized = await host.initialize()
                        assert initialized.capabilities.prompts is not None
                        prompt = await host.get_prompt("prepare_hotspot_visit")
                        assert prompt.messages[0].content.text == "Cold fixture"

    async def scenario(port):
        async with asyncio.TaskGroup() as tasks:
            for mode in methods:
                tasks.create_task(connect(port, mode))

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            asyncio.run(scenario(server.server_port))
        finally:
            server.shutdown()
            worker.join()

    assert methods["auto"] == ["server/discover"]
    assert methods["default"] == ["initialize", "notifications/initialized", "prompts/get"]
    assert (tmp_path / "auto.stderr").read_text().count("BirdingBuddy MCP: ") == 1
    assert not (tmp_path / "default.stderr").read_text()


def test_standard_place_form_round_trip_crosses_http_and_stdio(tmp_path):
    calls = []
    http_failures = []
    generated = []
    principal = ["synthetic-principal"]
    slow_resume_aborted = asyncio.Event()
    upstream_state = "fixture-server-state"
    schema = {
        "type": "object",
        "properties": {"place": {"type": "string", "oneOf": [
            {"const": "1", "title": "North Marsh"}, {"const": "2", "title": "South Marsh"},
        ]}},
        "required": ["place"],
    }
    arguments = {
        "destination": "Marsh", "targets": ["Fixture Bird"], "goal": "balanced", "requested_date": "2026-12-10",
    }

    async def list_tools(context, params):
        return types.ListToolsResult(tools=[types.Tool(
            name=live.REPORT_TOOL, input_schema={"type": "object"}, output_schema={"type": "object"},
        )])

    async def call_tool(context, params):
        destination = params.arguments["destination"]
        assert params.arguments == {**arguments, "destination": destination}
        caps = context.session.client_capabilities
        capabilities = caps.model_dump(by_alias=True, exclude_none=True) if caps else {}
        reply = (params.input_responses or {}).get("destination")
        calls.append((destination, capabilities, params.request_state, reply.action if reply else None))
        if not capabilities:
            return types.CallToolResult(
                is_error=True, content=[], structured_content={"error": {"code": "ambiguous_place"}},
            )
        assert capabilities == {"elicitation": {"form": {}}}
        if destination == "Timeout":
            await asyncio.sleep(2)
            return types.CallToolResult(content=[], is_error=True)
        if params.request_state is None:
            if destination == "Wrong form":
                elicitation = types.ElicitRequestURLParams(
                    mode="url", message="Fixture that must not be forwarded",
                    url="https://example.invalid", elicitation_id="wrong-mode",
                )
            else:
                elicitation = types.ElicitRequestFormParams(message="Choose a birding area", requested_schema=schema)
            return types.InputRequiredResult(
                request_state=upstream_state, input_requests={"destination": types.ElicitRequest(params=elicitation)},
            )
        assert params.request_state == upstream_state  # Unsealed by the upstream SDK, never by the bridge.
        if destination == "Slow resume":
            try:
                await asyncio.sleep(20)
            except asyncio.CancelledError:
                slow_resume_aborted.set()
                raise
        if reply.action != "accept":
            assert reply.content is None
            return types.CallToolResult(content=[], is_error=True)
        selected = "North Marsh" if reply.content == {"place": "1"} else "South Marsh"
        generated.append((params.arguments, selected))
        await context.session.report_progress(1, message="Building report")
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=selected)],
            structured_content={"destination": selected, "requested_date": params.arguments["requested_date"]},
        )

    upstream = Server("Synthetic upstream", on_call_tool=call_tool, on_list_tools=list_tools)
    upstream.middleware.append(RequestStateBoundary(
        RequestStateSecurity(keys=[token_bytes(32)], ttl=300,
                             bind_principal=lambda ctx: principal[0]),
        default_audience="Synthetic upstream",
    ))

    async def elicit(context, params):
        assert params.requested_schema == schema
        return types.ElicitResult(action="accept", content={"place": "2"})

    @asynccontextmanager
    async def host_client(port, tmp_name, *, host_mode="2026-07-28", upstream_mode="auto", form=True, ttl=None):
        args = [str(Path(__file__).resolve()), "loopback", f"http://127.0.0.1:{port}/mcp"]
        if ttl is not None:
            args.append(str(ttl))
        params = StdioServerParameters(
            command=sys.executable, args=args, env={live.PROTOCOL_ENV: upstream_mode, "NO_PROXY": "127.0.0.1"},
        )
        with (tmp_path / f"{tmp_name}.stderr").open("w") as errlog:
            async with stdio_client(params, errlog=errlog) as streams:
                async with Client(
                    _use_streams(streams), mode=host_mode, elicitation_callback=elicit if form else None,
                    read_timeout_seconds=20,
                ) as host:
                    await host.list_tools()
                    yield host

    async def ask(host, destination="Marsh"):
        result = await host.session.call_tool(
            live.REPORT_TOOL, {**arguments, "destination": destination}, allow_input_required=True,
        )
        assert isinstance(result, types.InputRequiredResult)
        assert result.request_state != upstream_state and not result.request_state.startswith("v1.")
        return result

    async def resume(
        host, form, *, place="2", action="accept", args=arguments, input_ids=None, content=None, timeout=None,
    ):
        input_ids = list(form.input_requests) if input_ids is None else input_ids
        if content is None and action == "accept":
            content = {"place": place}
        return await host.session.call_tool(
            live.REPORT_TOOL, args, request_state=form.request_state, read_timeout_seconds=timeout,
            input_responses={key: types.ElicitResult(action=action, content=content) for key in input_ids},
        )

    async def exercise(port):
        async with host_client(port, "form") as host:
            progress = []

            async def receive_progress(value, total, message):
                progress.append(message)

            report = await host.call_tool(live.REPORT_TOOL, arguments, progress_callback=receive_progress)
            assert report.structured_content == {
                "destination": "South Marsh", "requested_date": arguments["requested_date"],
            }
            assert progress == ["Building report"]

            first, second = await asyncio.gather(ask(host), ask(host))
            assert first.request_state != second.request_state
            count = len(calls)
            with pytest.raises(MCPError, match="Invalid or expired"):
                await resume(host, first, input_ids=list(second.input_requests))
            with pytest.raises(MCPError, match="Invalid or expired"):
                await resume(host, first, args={**arguments, "goal": "changed"})
            with pytest.raises(MCPError, match="Invalid destination choice"):
                await resume(host, first, content={"place": "2", "latitude": 0})
            with pytest.raises(MCPError, match="Invalid destination choice"):
                await resume(host, first, place="3")
            assert len(calls) == count
            completed = await asyncio.gather(resume(host, first, place="1"), resume(host, second, place="2"))
            assert [result.structured_content["destination"] for result in completed] == ["North Marsh", "South Marsh"]
            with pytest.raises(MCPError, match="Invalid or expired"):
                await resume(host, first)

            isolated = await ask(host)
            async with host_client(port, "separate-host") as separate:
                with pytest.raises(MCPError, match="Invalid or expired"):
                    await resume(separate, isolated)
            assert (await resume(host, isolated, action="decline")).is_error

            for action in ("decline", "cancel"):
                cancelled = await ask(host)
                assert (await resume(host, cancelled, action=action)).is_error
                with pytest.raises(MCPError, match="Invalid or expired"):
                    await resume(host, cancelled)

            principal_form = await ask(host)
            principal[0] = "different-synthetic-principal"
            with pytest.raises(MCPError, match="Invalid or expired requestState"):
                await resume(host, principal_form)
            principal[0] = "synthetic-principal"
            with pytest.raises(MCPError, match="Invalid or expired destination confirmation"):
                await resume(host, principal_form)

            with pytest.raises(MCPError, match="Invalid BirdingBuddy destination form"):
                await ask(host, "Wrong form")
            with pytest.raises(MCPError, match="timed out"):
                await host.session.call_tool(
                    live.REPORT_TOOL, {**arguments, "destination": "Timeout"}, read_timeout_seconds=0.5,
                )
            slow = await ask(host, "Slow resume")
            slow_args = {**arguments, "destination": "Slow resume"}
            with pytest.raises(MCPError, match="timed out"):
                await resume(host, slow, args=slow_args, timeout=0.5)
            await asyncio.wait_for(slow_resume_aborted.wait(), timeout=4)
            with pytest.raises(MCPError, match="Invalid or expired"):
                await resume(host, slow, args=slow_args)

            for status in (403, 429):
                destination = str(status)
                failed = await ask(host, destination)
                with pytest.raises(MCPError, match=f"HTTP {status}") as error:
                    await resume(host, failed, args={**arguments, "destination": destination})
                assert error.value.data["http_status"] == status
                if status == 429:
                    assert error.value.data["retry_after"] == "60"
                with pytest.raises(MCPError, match="Invalid or expired"):
                    await resume(host, failed, args={**arguments, "destination": destination})

        for case in ({"form": False}, {"host_mode": "legacy"}, {"upstream_mode": "legacy"}):
            async with host_client(port, next(iter(case)), **case) as host:
                report = await host.call_tool(live.REPORT_TOOL, arguments)
                assert report.is_error and report.structured_content["error"]["code"] == "ambiguous_place"

        async with host_client(port, "expiry", ttl=1.5) as host:
            expired = await ask(host)
            await asyncio.sleep(1.6)
            with pytest.raises(MCPError, match="Invalid or expired"):
                await resume(host, expired)

    async def scenario():
        with socket.create_server(("127.0.0.1", 0)) as listener:
            app = upstream.streamable_http_app(stateless_http=True)

            async def fail_continuation(request, call_next):
                if request.method == "POST":
                    body = await request.json()
                    params = body.get("params", {})
                    destination = (params.get("arguments") or {}).get("destination")
                    if params.get("requestState") and destination in {"403", "429"}:
                        http_failures.append(destination)
                        return Response(status_code=int(destination), headers={"Retry-After": "60"})
                return await call_next(request)

            app.add_middleware(BaseHTTPMiddleware, dispatch=fail_continuation)
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, ws="none"))
            port = listener.getsockname()[1]
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.01)
                await exercise(port)
            finally:
                server.should_exit = True
                await task

    asyncio.run(scenario())
    assert [selected for _, selected in generated].count("South Marsh") == 2
    assert [selected for _, selected in generated].count("North Marsh") == 1
    assert all(args == arguments for args, _ in generated)
    assert [action for _, _, state, action in calls if state is not None] == [
        "accept", "accept", "accept", "decline", "decline", "cancel", "accept",
    ]
    assert [destination for destination, _, _, _ in calls].count("Timeout") == 1
    assert sum(capabilities == {} for _, capabilities, _, _ in calls) == 3
    assert http_failures == ["403", "429"]


if __name__ == "__main__":
    if sys.argv[1] == "loopback":
        live.PUBLIC_MCP_URL = sys.argv[2]
        if len(sys.argv) > 3:
            live.FORM_TTL_SECONDS = float(sys.argv[3])
        asyncio.run(live.run())
    else:
        asyncio.run(_serve_transport_fixture(Path(sys.argv[1]), *sys.argv[2:]))
