"""Expose BirdingBuddy's public Streamable HTTP tools and prompts to stdio hosts."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from email.utils import format_datetime, parsedate_to_datetime
from importlib.resources import files

import httpx2

from mcp import types
from mcp.client import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_METHOD_HEADER, MCP_NAME_HEADER, MCP_PROTOCOL_VERSION_HEADER
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, PROTOCOL_VERSION_META_KEY, methods
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, LATEST_MODERN_VERSION, MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError


PUBLIC_MCP_URL = "https://mcp.birdingbuddy.app/mcp"
PROTOCOL_ENV = "BIRDINGBUDDY_MCP_PROTOCOL"
DEFAULT_PROTOCOL = "legacy"
FORM_PROTOCOL = "2026-07-28"
REPORT_TOOL = "find_birding_opportunities"
CLIENT_VERSION = files("birdingbuddy_public").joinpath("version.txt").read_text(encoding="ascii").strip()
if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", CLIENT_VERSION):
    raise ValueError("Invalid Client runtime version")
UPSTREAM_CLIENT = types.Implementation(name="BirdingBuddy stdio", version=CLIENT_VERSION)
PLACE_INPUT = "destination"
FORM_CAPACITY = 64
FORM_TTL_SECONDS = 120
MAX_UPSTREAM_STATE_LENGTH = 4096
PUBLIC_TOOLS = frozenset({
    "search_places", "resolve_targets", "check_species_evidence", REPORT_TOOL
})
PUBLIC_PROMPTS = frozenset({
    "plan_birding_trip", "find_target_species", "prepare_hotspot_visit",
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
            # The SDK can infer METHOD_NOT_FOUND from a bare 404 or bind a
            # non-2xx error body to this request even when its ID differs.
            # Require actual protocol evidence before a legacy handshake.
            if (
                request.method == "POST"
                and response.status_code >= 400
                and response.status_code not in {403, 429}
            ):
                outgoing = json.loads(request.content)
                if outgoing.get("method") == "server/discover":
                    return await self._discovery_http_error(response, outgoing["id"])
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
                if outgoing.get("method") in {"server/discover", "initialize"}:
                    self.initialization_diagnostic = error.message
                reply = types.JSONRPCError(jsonrpc="2.0", id=outgoing["id"], error=error)
                return httpx2.Response(200, json=reply.model_dump(by_alias=True, exclude_unset=True))
        return httpx2.Response(202)

    async def _discovery_http_error(self, response, request_id):
        try:
            if response.status_code in {400, 404} and response.headers.get("content-type", "").lower().startswith(
                "application/json"
            ):
                try:
                    reply = types.JSONRPCError.model_validate_json(await response.aread(), by_name=False)
                except ValidationError:
                    pass
                else:
                    if reply.id == request_id:
                        return response
        finally:
            await response.aclose()

        status = response.status_code
        error = types.ErrorData(
            code=types.INTERNAL_ERROR,
            message=f"BirdingBuddy protocol discovery returned HTTP {status}.",
            data={"http_status": status},
        )
        self.initialization_diagnostic = error.message
        reply = types.JSONRPCError(jsonrpc="2.0", id=request_id, error=error)
        return httpx2.Response(200, json=reply.model_dump(by_alias=True, exclude_unset=True))


async def negotiate_remote(remote: ClientSession) -> None:
    """Negotiate the modern protocol, falling back only on positive legacy evidence.

    SDK 2.2 auto mode falls back for almost every MCPError. In this bridge,
    a mapped 429, 403, proxy/network failure or timeout is not legacy evidence:
    surface it once instead of making another upstream request.
    """
    requested = LATEST_MODERN_VERSION
    try:
        raw = await remote.send_discover(requested)
    except MCPError as exc:
        if exc.code == types.METHOD_NOT_FOUND:
            await remote.initialize()
            return
        if exc.code != types.UNSUPPORTED_PROTOCOL_VERSION:
            raise
        try:
            version_error = types.UnsupportedProtocolVersionErrorData.model_validate(exc.data)
        except ValidationError:
            raise exc from None
        if version_error.requested != requested:
            raise
        supported = version_error.supported
        mutual = [v for v in MODERN_PROTOCOL_VERSIONS if v in supported]
        if mutual and mutual[-1] != requested:
            raw = await remote.send_discover(mutual[-1])
        elif not mutual and any(v in HANDSHAKE_PROTOCOL_VERSIONS for v in supported):
            await remote.initialize()
            return
        else:
            raise

    try:
        result = types.DiscoverResult.model_validate(raw)
    except ValidationError:
        raise MCPError(types.INTERNAL_ERROR, "Invalid BirdingBuddy protocol discovery response.") from None
    if any(v in MODERN_PROTOCOL_VERSIONS for v in result.supported_versions):
        remote.adopt(result)
    elif any(v in HANDSHAKE_PROTOCOL_VERSIONS for v in result.supported_versions):
        await remote.initialize()
    else:
        raise MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "No compatible BirdingBuddy protocol version.")


def _reject_continuation(params):
    if params.request_state is not None or params.input_responses is not None:
        raise MCPError(
            types.INVALID_PARAMS,
            "This bridge cannot resume interactive input. Confirm the missing information before a new request.",
        )


def _terminal_result(result):
    if isinstance(result, types.InputRequiredResult):
        # Until the bridge has a verified per-host elicitation relay, never
        # auto-resume, select an option, or silently repeat the original call.
        raise MCPError(
            types.INVALID_REQUEST,
            "Interactive input is not supported by this bridge. Confirm the missing information before retrying.",
        )
    return result


@dataclass(frozen=True)
class _PlaceRound:
    upstream_state: str
    input_id: str
    arguments_digest: bytes
    host_info: types.Implementation | None
    choices: frozenset[str]
    expires_at: float


def _place_choices(form):
    """Recognize the public report's single, required standard place selector."""
    schema = form.requested_schema
    if set(schema) != {"type", "properties", "required"} or schema["required"] != ["place"]:
        return frozenset()
    properties = schema["properties"]
    if not isinstance(properties, dict) or set(properties) != {"place"}:
        return frozenset()
    place = properties["place"]
    if not isinstance(place, dict) or set(place) != {"type", "oneOf"} or place["type"] != "string":
        return frozenset()
    options = place["oneOf"]
    if not isinstance(options, list) or not 2 <= len(options) <= 5:
        return frozenset()
    choices = set()
    for option in options:
        if (
            not isinstance(option, dict) or set(option) != {"const", "title"}
            or not isinstance(option["const"], str) or not 1 <= len(option["const"]) <= 120
            or not isinstance(option["title"], str) or not 1 <= len(option["title"]) <= 120
        ):
            return frozenset()
        choices.add(option["const"])
    return frozenset(choices) if len(choices) == len(options) else frozenset()


class _PlaceFormRelay:
    """One bounded continuation store on the single stdio host connection."""

    def __init__(self, remote: ClientSession, dispatcher: JSONRPCDispatcher):
        self.remote = remote
        self.dispatcher = dispatcher
        self.pending: dict[str, _PlaceRound] = {}

    def supports(self, context) -> bool:
        capabilities = context.session.client_capabilities
        return (
            self.remote.protocol_version == context.protocol_version == FORM_PROTOCOL
            and capabilities is not None and capabilities.elicitation is not None
            and capabilities.elicitation.form is not None
        )

    async def call(self, context, params):
        now = time.monotonic()
        for token in tuple(self.pending):
            if self.pending[token].expires_at <= now:
                del self.pending[token]

        try:
            arguments = json.dumps(params.arguments, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError, RecursionError):
            raise MCPError(types.INVALID_PARAMS, "Invalid BirdingBuddy report arguments.") from None
        digest = hashlib.sha256(arguments.encode("ascii")).digest()
        host_params = context.session.client_params
        host_info = host_params.client_info if host_params is not None else None
        update = {}
        if params.request_state is not None or params.input_responses is not None:
            pending = self.pending.get(params.request_state)
            if (
                pending is None or digest != pending.arguments_digest or host_info != pending.host_info
                or set(params.input_responses or {}) != {pending.input_id}
            ):
                raise MCPError(types.INVALID_PARAMS, "Invalid or expired destination confirmation.")
            answer = params.input_responses[pending.input_id]
            if not isinstance(answer, types.ElicitResult) or (
                answer.action == "accept" and (
                    set(answer.content or {}) != {"place"} or not isinstance(answer.content["place"], str)
                    or answer.content["place"] not in pending.choices
                )
            ) or (answer.action != "accept" and answer.content):
                raise MCPError(types.INVALID_PARAMS, "Invalid destination choice.")
            # Consume before awaiting upstream. Failure or cancellation cannot
            # turn a repeated local continuation into a second report POST.
            del self.pending[params.request_state]
            response = types.ElicitResult(
                action=answer.action, content=answer.content if answer.action == "accept" else None,
            )
            update = {"request_state": pending.upstream_state, "input_responses": {PLACE_INPUT: response}}

        request = types.CallToolRequestParams(name=REPORT_TOOL, arguments=params.arguments, **update)
        payload = request.model_dump(by_alias=True, mode="json", exclude_none=True)
        payload["_meta"] = {
            PROTOCOL_VERSION_META_KEY: FORM_PROTOCOL,
            CLIENT_INFO_META_KEY: UPSTREAM_CLIENT.model_dump(by_alias=True, exclude_none=True),
            CLIENT_CAPABILITIES_META_KEY: {"elicitation": {"form": {}}},
        }
        raw = await self.dispatcher.send_raw_request("tools/call", payload, {
            "headers": {
                MCP_PROTOCOL_VERSION_HEADER: FORM_PROTOCOL,
                MCP_METHOD_HEADER: "tools/call",
                MCP_NAME_HEADER: REPORT_TOOL,
            },
            "timeout": REQUEST_TIMEOUT_SECONDS,
            "on_progress": context.session.report_progress,
        })
        try:
            result = methods.parse_server_result("tools/call", FORM_PROTOCOL, raw)
        except ValidationError:
            raise MCPError(types.INTERNAL_ERROR, "Invalid BirdingBuddy report response.") from None
        if isinstance(result, types.CallToolResult):
            if not result.is_error:
                await self.remote.validate_tool_result(REPORT_TOOL, result)
            return result
        if update or not isinstance(result, types.InputRequiredResult):
            raise MCPError(types.INTERNAL_ERROR, "Invalid BirdingBuddy report continuation.")

        requests = result.input_requests or {}
        form = requests[PLACE_INPUT].params if set(requests) == {PLACE_INPUT} else None
        state = result.request_state
        if (
            not isinstance(form, types.ElicitRequestFormParams) or form.meta or form.task
            or not 1 <= len(form.message) <= 250 or not state or len(state) > MAX_UPSTREAM_STATE_LENGTH
            or not (choices := _place_choices(form))
        ):
            raise MCPError(types.INTERNAL_ERROR, "Invalid BirdingBuddy destination form.")
        if len(self.pending) >= FORM_CAPACITY or time.monotonic() >= now + FORM_TTL_SECONDS:
            raise MCPError(types.INVALID_REQUEST, "Destination confirmation is unavailable. Confirm the place in chat.")
        token = secrets.token_urlsafe(32)
        input_id = f"destination-{secrets.token_urlsafe(18)}"
        self.pending[token] = _PlaceRound(state, input_id, digest, host_info, choices, now + FORM_TTL_SECONDS)
        return types.InputRequiredResult(
            request_state=token, input_requests={input_id: types.ElicitRequest(params=form)},
        )


def create_bridge(
    remote: ClientSession, *, startup_ok: bool = True, dispatcher: JSONRPCDispatcher | None = None,
) -> Server:
    # Each Server runs on exactly one stdio connection in run_bridge.
    place_forms = _PlaceFormRelay(remote, dispatcher) if dispatcher is not None else None

    async def list_tools(context, params):
        result = await remote.list_tools(params=types.PaginatedRequestParams(
            cursor=params.cursor if params else None,
        ))
        return result.model_copy(update={
            "tools": [tool for tool in result.tools if tool.name in PUBLIC_TOOLS],
        })

    async def call_tool(context, params):
        if params.name not in PUBLIC_TOOLS:
            raise MCPError(types.INVALID_PARAMS, "Unknown public BirdingBuddy tool")
        if place_forms is not None and params.name == REPORT_TOOL and place_forms.supports(context):
            return await place_forms.call(context, params)
        _reject_continuation(params)
        return _terminal_result(await remote.call_tool(
            params.name, params.arguments, progress_callback=context.session.report_progress,
            allow_input_required=True,
        ))

    async def list_resources(context, params):
        result = await remote.list_resources(params=types.PaginatedRequestParams(
            cursor=params.cursor if params else None,
        ))
        return result.model_copy(update={
            "resources": [item for item in result.resources if CARD_URI.fullmatch(str(item.uri))],
        })

    async def read_resource(context, params):
        uri = str(params.uri)
        if not CARD_URI.fullmatch(uri):
            raise MCPError(types.INVALID_PARAMS, "Unknown public BirdingBuddy card")
        _reject_continuation(params)
        return _terminal_result(await remote.read_resource(uri, allow_input_required=True))

    async def list_prompts(context, params):
        result = await remote.list_prompts(params=types.PaginatedRequestParams(
            cursor=params.cursor if params else None,
        ))
        return result.model_copy(update={
            "prompts": [prompt for prompt in result.prompts if prompt.name in PUBLIC_PROMPTS],
        })

    async def get_prompt(context, params):
        if params.name not in PUBLIC_PROMPTS:
            raise MCPError(types.INVALID_PARAMS, "Unknown public BirdingBuddy prompt")
        _reject_continuation(params)
        return _terminal_result(await remote.get_prompt(
            params.name, params.arguments, allow_input_required=True,
        ))

    # Derive local prompt capability from the negotiated upstream capability.
    # No extra discovery request, fabricated prompt catalog, or listChanged ad.
    capabilities = remote.server_capabilities if startup_ok else None
    supports_prompts = capabilities is not None and capabilities.prompts is not None
    return Server(
        "BirdingBuddy",
        instructions=remote.instructions if startup_ok else None,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_resources=list_resources,
        on_read_resource=read_resource,
        on_list_prompts=list_prompts if supports_prompts else None,
        on_get_prompt=get_prompt if supports_prompts else None,
    )


async def run_bridge(http_client: UpstreamHTTPClient, *, protocol: str = DEFAULT_PROTOCOL):
    if protocol not in {"auto", "legacy"}:
        raise ValueError(f"{PROTOCOL_ENV} must be auto or legacy")
    # The hosted public endpoint is stateless and never needs a session DELETE.
    transport = streamable_http_client(
        PUBLIC_MCP_URL, http_client=http_client, terminate_on_close=False,
    )
    async with transport as streams:
        dispatcher = JSONRPCDispatcher(*streams)
        async with ClientSession(
            dispatcher=dispatcher, read_timeout_seconds=REQUEST_TIMEOUT_SECONDS,
        ) as remote:
            startup_error = None
            try:
                if protocol == "legacy":
                    await remote.initialize()
                else:
                    await negotiate_remote(remote)
            except MCPError as failure:
                startup_error = failure
            except (ValidationError, RuntimeError):
                # initialize() raises on malformed results or a version outside
                # the SDK's legacy handshake set.
                startup_error = MCPError(types.INTERNAL_ERROR, "Invalid BirdingBuddy handshake response.")

            if startup_error is not None:
                diagnostic = (
                    http_client.initialization_diagnostic
                    or "The MCP handshake failed. Check your host's MCP error details."
                )
                print(f"BirdingBuddy MCP: {diagnostic}", file=sys.stderr, flush=True)

            server = create_bridge(remote, startup_ok=startup_error is None, dispatcher=dispatcher)

            if startup_error is not None:
                async def reject_request(context, call_next):
                    raise startup_error

                server.middleware.insert(0, reject_request)

            async with stdio_server() as (read_stream, write_stream):
                await server.run(read_stream, write_stream, server.create_initialization_options())


async def run():
    # Match the SDK HTTP defaults, including the longer read timeout for SSE.
    async with UpstreamHTTPClient(timeout=httpx2.Timeout(30.0, read=300.0)) as http_client:
        await run_bridge(http_client, protocol=os.environ.get(PROTOCOL_ENV, DEFAULT_PROTOCOL))


def main():
    asyncio.run(run())
