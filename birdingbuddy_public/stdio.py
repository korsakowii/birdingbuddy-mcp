"""Expose synthetic birding opportunities over MCP stdio."""

import os
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

_TOOL_NAME = "find_birding_opportunities"
_FIXTURE_DATE = "2026-10-10"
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
            requested_date: Annotated[
                str | None, Field(description="Optional YYYY-MM-DD; the demo defaults to its fixed fixture date.")
            ] = None,
            life_list: Annotated[
                list[str] | None,
                Field(
                    description="Birds already seen, only from a user-supplied list. Otherwise omit."
                ),
            ] = None,
            life_list_filter: Annotated[
                Literal["all", "new_only", "seen_only"],
                Field(description="Use new_only or seen_only only with a nonempty supplied Life List."),
            ] = "all",
        ) -> dict[str, Any]:
            return fetch_demo_opportunities(
                port, token, destination,
                _FIXTURE_DATE if requested_date is None else requested_date,
                life_list, life_list_filter,
            )

        server = DemoServer(
            "BirdingBuddy synthetic demo",
            instructions=(
                "Use only the synthetic destination Lantern Marsh. "
                "Omit Life List unless the user supplies one."
            ),
        )
        server.tool(
            name=_TOOL_NAME,
            description=(
                "Find a synthetic recommendation for Lantern Marsh using a fixed seven-day evidence window. "
                f"The default trip date is {_FIXTURE_DATE}. Omit Life List unless supplied by the user."
            ),
            annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        )(find_demo_opportunities)

        server.run()


if __name__ == "__main__":
    main()
