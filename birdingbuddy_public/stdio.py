"""Expose synthetic birding opportunities over MCP stdio."""

import os
from pathlib import Path
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations

_TOOL_NAME = "find_birding_opportunities"
_TOOL_INPUTS = {"destination", "requested_date", "life_list", "life_list_filter"}


class DemoServer(MCPServer):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema = {**tool.input_schema, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments, context=None):
        # The SDK argument model may otherwise ignore undeclared fields.
        if name == _TOOL_NAME and arguments.keys() - _TOOL_INPUTS:
            message = (
                "The demo accepts destination, requested_date, life_list, and life_list_filter."
            )
            return CallToolResult(
                is_error=True,
                content=[TextContent(type="text", text=message)],
                structured_content={
                    "ok": False,
                    "data": None,
                    "error": {"code": "invalid_input", "message": message},
                },
            )
        return await super().call_tool(name, arguments, context)


def main():
    os.environ["BIRDINGBUDDY_TAXONOMY_DIR"] = str(Path(__file__).with_name("taxonomy"))
    # The alias tables read taxonomy at import time.
    from .fake_gateway import fake_gateway, fetch_demo_opportunities

    with fake_gateway() as (port, token):
        def find_demo_opportunities(
            destination: str,
            requested_date: str,
            life_list: list[str] | None = None,
            life_list_filter: Literal["all", "new_only", "seen_only"] = "all",
        ) -> dict[str, Any]:
            return fetch_demo_opportunities(
                port, token, destination, requested_date, life_list, life_list_filter
            )

        server = DemoServer("BirdingBuddy synthetic demo")
        server.tool(
            name=_TOOL_NAME,
            description=(
                "Find synthetic recommendations for Lantern Marsh from a fixed 7-day evidence "
                "window. Supply species names or codes in life_list for this request. "
                "Use all, new_only, or seen_only as life_list_filter."
            ),
            annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        )(find_demo_opportunities)

        server.run()


if __name__ == "__main__":
    main()
