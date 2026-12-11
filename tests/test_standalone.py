"""Exercise the installed wheel in isolated Python, with no external I/O."""

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

# Isolated Python ignores PYTHONPATH and does not import from the checkout.
# The audit hook constrains Python file reads and socket destinations in the
# subprocess. A separate OS sandbox can also constrain native extensions.
GUARD = """
import os
from pathlib import Path
import sys

prefixes = (Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())
system_files = {Path("/dev/null"), Path("/System/Library/CoreServices/SystemVersion.plist")}

def guard(event, args):
    if event == "open" and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0])).resolve()
        if ("data", "taxonomy") in zip(path.parts, path.parts[1:]):
            raise AssertionError(f"Unexpected default taxonomy read: {path}")
        # Some Python builds open the OS entropy device when starting the demo.
        read_only_flags = {os.O_RDONLY, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)}
        if path == Path("/dev/urandom") and args[2] in read_only_flags:
            return
        if path not in system_files and not any(
            path.is_relative_to(prefix) for prefix in prefixes
        ):
            raise AssertionError(f"Unexpected file access: {path}")
    if event in {"socket.connect", "socket.bind"}:
        address = args[1]
        if not (isinstance(address, tuple) and address[0] == "127.0.0.1"):
            raise AssertionError(f"Unexpected network address: {address!r}")

sys.addaudithook(guard)
"""


def test_installed_taxonomy_uses_synthetic_artifacts(tmp_path):
    code = GUARD + """
import os
from birdingbuddy_public import __file__ as package_file

os.environ["BIRDINGBUDDY_TAXONOMY_DIR"] = str(Path(package_file).with_name("taxonomy"))

from birdingbuddy._species_compatibility import (
    EQUIVALENT_CODE_GROUPS, HISTORICAL_ENGLISH_ALIASES, LIFE_LIST_ALIASES,
    PRODUCTION_REGRESSION_SAMPLES,
)
from birdingbuddy.species_aliases import common_name_for_species_code
from birdingbuddy.species_canonicalization import canonicalize_species_name
from birdingbuddy.species_identity import english_alias_for_input, expand_species_code

assert not any((
    EQUIVALENT_CODE_GROUPS, HISTORICAL_ENGLISH_ALIASES, LIFE_LIST_ALIASES,
    PRODUCTION_REGRESSION_SAMPLES,
))
assert canonicalize_species_name("琥灯翎")["canonical_common_name"] == "Amber Lanternbird"
assert canonicalize_species_name("云灯翎")["canonical_common_name"] == "Cloud Lanternbird"
assert canonicalize_species_name("灯翎鸟")["match_type"] == "ambiguous"
assert english_alias_for_input("old amber lanternbird")["species_code"] == "synamb"
assert expand_species_code("synold") == {"synold", "synamb", "synslsh", "syncld"}
assert common_name_for_species_code("synslsh") == "Amber/Cloud Lanternbird"
"""
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_stdio_calls_the_loopback_gateway(tmp_path):
    code = GUARD + """
from importlib.metadata import distribution

entry, = (
    entry for entry in distribution("birdingbuddy-mcp").entry_points
    if entry.group == "console_scripts" and entry.name == "birdingbuddy-stdio-demo"
)
entry.load()()
"""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-B", "-c", code],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "HTTP_PROXY": "http://127.0.0.2:9",
            "http_proxy": "http://127.0.0.2:9",
            "NO_PROXY": "",
            "no_proxy": "",
        },
    )

    async def scenario():
        async with Client(params, read_timeout_seconds=10) as client:
            tools = await client.list_tools()
            (tool,) = tools.tools
            assert tool.name == "find_birding_opportunities"
            assert set(tool.input_schema["properties"]) == {
                "destination", "requested_date", "life_list", "life_list_filter"
            }
            assert tool.input_schema["additionalProperties"] is False
            request = {
                "destination": "Lantern Marsh",
                "requested_date": "2026-10-10",
            }
            result = await client.call_tool("find_birding_opportunities", request)
            assert not result.is_error
            payload = result.structured_content
            for omitted in ({"destination": "Lantern Marsh"}, {"destination": "Lantern Marsh", "requested_date": None}):
                defaulted = await client.call_tool(tool.name, omitted)
                assert not defaulted.is_error
                assert defaulted.structured_content == payload
            assert payload["ok"] is True
            assert payload["data"]["goal"] == "balanced"
            assert payload["data"]["recent_days"] == 7
            (recommendation,) = payload["data"]["recommendations"]
            assert recommendation["name"] == "Lantern Marsh Lookout"
            assert recommendation["provenance"] == ["synthetic"]
            assert [bird["species_code"] for bird in recommendation["recent_species"]] == [
                "synamb", "synmos"
            ]
            assert all("life_list_status" not in bird for bird in recommendation["recent_species"])

            async def with_life_list(life_list, life_list_filter):
                filtered = await client.call_tool(
                    "find_birding_opportunities",
                    {**request, "life_list": life_list, "life_list_filter": life_list_filter},
                )
                assert not filtered.is_error
                assert filtered.structured_content["ok"] is True
                return filtered.structured_content["data"]

            all_birds = await with_life_list(["old amber lanternbird"], "all")
            (all_spot,) = all_birds["recommendations"]
            assert [(bird["species_code"], bird["life_list_status"])
                    for bird in all_spot["recent_species"]] == [
                ("synamb", "Seen before"), ("synmos", "New for you")
            ]

            new_birds = await with_life_list(["old amber lanternbird"], "new_only")
            (new_spot,) = new_birds["recommendations"]
            (new_bird,) = new_spot["recent_species"]
            assert (new_bird["species_code"], new_bird["life_list_status"]) == (
                "synmos", "New for you"
            )
            assert new_spot["explanation"]["primary_reasons"] == [
                "Synthetic record of Moss Lanternbird"
            ]

            seen_birds = await with_life_list(["synamb"], "seen_only")
            (seen_spot,) = seen_birds["recommendations"]
            (seen_bird,) = seen_spot["recent_species"]
            assert (seen_bird["species_code"], seen_bird["life_list_status"]) == (
                "synamb", "Seen before"
            )
            assert seen_spot["explanation"]["primary_reasons"] == [
                "Synthetic record of Amber Lanternbird"
            ]

            no_new_birds = await with_life_list(["琥灯翎", "synmos"], "new_only")
            assert no_new_birds["recommendations"] == []
            assert no_new_birds["unavailable_message"]
            no_seen_birds = await with_life_list(["Unrecorded Demo Bird"], "seen_only")
            assert no_seen_birds["recommendations"] == []

            missing_list = await client.call_tool(
                "find_birding_opportunities", {**request, "life_list_filter": "new_only"}
            )
            assert missing_list.structured_content["error"]["code"] == "invalid_input"

            for invalid in (
                {"requested_date": "20261010"},
                {"requested_date": "2026-02-30"},
                {"destination": " "},
                {"life_list": [" "]},
                {"life_list": ["琥" * 100] * 100},
            ):
                invalid_result = await client.call_tool(
                    "find_birding_opportunities", {**request, **invalid}
                )
                assert invalid_result.structured_content["error"]["code"] == "invalid_input"

            fresh = await client.call_tool(
                "find_birding_opportunities", {**request, "destination": " Lantern Marsh "}
            )
            assert fresh.structured_content == payload

            rejected = await client.call_tool(
                "find_birding_opportunities", {**request, "targets": ["Amber Lanternbird"]}
            )
            assert rejected.is_error
            assert rejected.structured_content["error"]["code"] == "invalid_input"
            assert rejected.structured_content["data"] is None

            request["destination"] = "Another Place"
            result = await client.call_tool("find_birding_opportunities", request)
            assert result.structured_content["error"]["code"] == "place_not_found"

    asyncio.run(scenario())


def test_grok_manifest_matches_public_remote():
    from birdingbuddy_public.live import PUBLIC_MCP_URL

    root = Path(__file__).resolve().parents[1]
    relative = Path(".cursor-plugin/plugin.json")
    manifest = json.loads((root / relative).read_text(encoding="utf-8"))
    assert set(manifest) == {"name", "version", "description", "mcpServers"}
    assert manifest["name"] == "birdingbuddy"
    # Hosted and Client may have different release versions.
    assert re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", manifest["version"])
    assert manifest["description"].strip()
    assert manifest["mcpServers"] == {"birdingbuddy": {"url": PUBLIC_MCP_URL}}
    assert f"]({relative.as_posix()})" in (root / "README.md").read_text(encoding="utf-8")
