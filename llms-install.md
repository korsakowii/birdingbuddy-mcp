# Install BirdingBuddy in Cline

Use the hosted BirdingBuddy MCP over **Streamable HTTP**. Its four public
tools require internet access and work without a BirdingBuddy sign-in, API key,
or authorization header.

## Cline CLI

1. Inspect the active settings with `cline config mcp --json`. If
   `birdingbuddy` is already configured, verify that entry before making
   changes. Preserve other MCP servers and approval settings.
2. Run the registration and readback commands in the Cline environment:

   ```sh
   cline mcp add birdingbuddy https://mcp.birdingbuddy.app/mcp --transport http --yes
   cline config mcp --json
   ```

   `--yes` skips the add-server wizard. Keep ordinary tool approvals enabled.
3. Verify the readback shows `name: birdingbuddy`,
   `transportType: streamableHttp`, and `disabled: false`. Use the returned
   `path` to confirm the saved URL is `https://mcp.birdingbuddy.app/mcp`.
   The default file is `~/.cline/data/settings/cline_mcp_settings.json`.
   If set, `CLINE_MCP_SETTINGS_PATH` selects the file instead. A workspace
   `mcp-config.json` does not register the server. In JSON, omitting the
   remote transport type can select legacy SSE.
4. Start a fresh Cline session if the current one has not picked up the new
   server. Complete the live check below.

## Cline IDE extension

Open **MCP Servers → Remote Servers**. Enter `birdingbuddy` and
`https://mcp.birdingbuddy.app/mcp`, select **Streamable HTTP**, then click
**Add Server**. Check that the entry is enabled and connected.

## Verify the installation

Confirm Cline has connected and exposes `search_places`, `resolve_targets`,
`check_species_evidence`, and `find_birding_opportunities`.

Ask Cline to use `find_birding_opportunities` once: “Where is one hotspot I
should try near Berkeley, California today? Include the recent observation
dates the tool returns.” Review the host's confirmation and approve the call
if you want to proceed. Eligible requests may register bounded background
preparation of shared hotspot evidence. Check the
actual tool result and report any dates it contains. If the tool reports
unavailable evidence or no matches, report that outcome as returned.

Registration, live tool discovery, and a real tool result must all be observed
before reporting success. If the first connection times out while the hosted
service starts, wait about a minute before reconnecting. The live service has
shared rate limits. For HTTP 429, honor any supplied retry delay.
