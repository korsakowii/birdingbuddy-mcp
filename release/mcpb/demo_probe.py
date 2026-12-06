import asyncio
import json
import os
import sys
from pathlib import Path

command = json.loads(Path(sys.argv[1]).read_text())
env = {"HOME": os.getcwd(), "PATH": "/usr/bin:/bin"}
demo = True

async def check():
    proc = await asyncio.create_subprocess_exec(
        *command, cwd=env["HOME"], env=env, stdin=-1, stdout=-1, stderr=-1,
    )

    def send(method, params, request_id=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        proc.stdin.write(json.dumps(message).encode() + b"\n")

    async def receive(request_id):
        message = json.loads(await asyncio.wait_for(proc.stdout.readline(), 40))
        assert message["jsonrpc"] == "2.0" and message["id"] == request_id, message
        assert "error" not in message, message
        return message["result"]

    try:
        send("initialize", {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "bundle-install-smoke", "version": "1"},
        }, 1)
        init = await receive(1)
        send("notifications/initialized", {})
        send("tools/list", {}, 2)
        tools = await receive(2)
        names = {tool["name"] for tool in tools["tools"]}
        if demo:
            assert names == {"find_birding_opportunities"}, names
            send("tools/call", {
                "name": "find_birding_opportunities",
                "arguments": {"destination": "Lantern Marsh", "requested_date": "2026-10-10"},
            }, 3)
            result = await receive(3)
            assert not result.get("isError"), result
            rec, = result["structuredContent"]["data"]["recommendations"]
            assert rec["name"] == "Lantern Marsh Lookout" and rec["provenance"] == ["synthetic"], rec
            print("Synthetic demo result:", rec["name"], rec["provenance"])
        else:
            assert names == {
                "search_places", "resolve_targets", "check_species_evidence", "find_birding_opportunities"
            }, names
        proc.stdin.close()
        stdout, stderr = await asyncio.wait_for(proc.communicate(), 10)
        assert proc.returncode == 0 and not stdout and not stderr, (proc.returncode, stdout, stderr)
        print(json.dumps({"serverInfo": init["serverInfo"], "protocolVersion": init["protocolVersion"],
                          "tools": sorted(names), "stdout_jsonrpc_only": True,
                          "exit": proc.returncode, "stderr_bytes": len(stderr)}))
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()

asyncio.run(check())
