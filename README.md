# BirdingBuddy MCP

<!-- mcp-name: io.github.korsakowii/birdingbuddy-mcp-stdio -->

[![Published PyPI version][badge-pypi]][badge-link-pypi]
[![Latest GitHub release version][badge-release]][badge-link-release]
[![Latest published stdio MCP Registry version][badge-mcp-registry]][badge-link-mcp-registry]\
[![Python requirement for the published PyPI package][badge-python]][badge-link-python]
[![Repository license][badge-license]][badge-link-license]
[![Standalone MCP CI on main][badge-ci]][badge-link-ci]\
[![Zenodo DOI for all Client releases][badge-doi]][badge-link-doi]

**Ask BirdingBuddy. Discover your next birding adventure.**

Wondering which wetland to explore this weekend, where to look for your next
life bird, or whether a favorite species has been reported nearby?
BirdingBuddy connects your AI assistant to recent eBird observations to help
you discover hotspots, check target species, and plan outings. Recent reports
are evidence of past observations, not a guarantee of future sightings.

This repository contains the open-source, MIT-licensed BirdingBuddy MCP Client:
a local stdio bridge to the hosted birding service and a reproducible offline
demo. For live birding without local installation, use Remote MCP directly.

[Try it live](#try-it-live-in-claude-desktop) · [Try the offline demo](#offline-demo) ·
[Explore BirdingBuddy](https://birdingbuddy.app/) · [Get started](#quick-start) ·
[Releases](https://github.com/korsakowii/birdingbuddy-mcp/releases/latest)

## Quick start

| Choose your connection | Best for |
| --- | --- |
| [Remote MCP](#remote-mcp-recommended) | Live birding in a compatible AI assistant, without local installation |
| [Claude Desktop extension](#claude-desktop-on-apple-silicon) | Local installation on Apple Silicon Macs |
| [PyPI / stdio](#stdio-compatible-hosts) | Local MCP integrations and developer-controlled hosts |
| [Source checkout](#development) | Development, testing and reproducibility |

### Remote MCP (recommended)

Add this Streamable HTTP endpoint to a compatible MCP host. No sign-in is
required for the four public tools.

```text
https://mcp.birdingbuddy.app/mcp
```

For Cline CLI or the Cline IDE extension, follow the
[Cline installation and verification steps](llms-install.md).
For Grok Build, the included [native plugin manifest](.cursor-plugin/plugin.json)
uses the same hosted endpoint. To test it locally, follow the
[official plugin import instructions](https://docs.grok.com/build/agents-window/plugins).
Marketplace availability is separate from local compatibility.

Then [try a live request](#try-a-live-request).

### Claude Desktop on Apple Silicon

1. Choose a release with a `birdingbuddy-mcp-stdio-<version>-macos-arm64-binary.mcpb`
   attachment in the [GitHub release list](https://github.com/korsakowii/birdingbuddy-mcp/releases).
2. In Claude Desktop, open **Settings → Desktop app**, select **Manage** next
   to **Extensions**, then choose **Advanced settings → Install extension**
   and select the file.
3. Follow the [Live mode steps](#try-it-live-in-claude-desktop) below, or keep
   the default mode to [try the offline demo](#offline-demo).

#### Try it live in Claude Desktop

Already installed the extension? Start your next real birding adventure:

1. Open **Settings → Desktop app → Extensions → Manage**.
2. Select the installed **BirdingBuddy for Apple Silicon** extension and open
   its configuration.
3. In **Mode**, replace `demo` with `live` and save. The extension reconnects
   using the hosted service.
4. Start a fresh Claude conversation and [try a live request](#try-a-live-request).
   Check that Claude uses the BirdingBuddy extension.

To return to synthetic offline data, change **Mode** back to `demo`, save,
and start a fresh conversation. Live mode requires internet access and sends
request inputs to the hosted service under the
[BirdingBuddy privacy policy](https://birdingbuddy.app/web/privacy).

| Mode | Data | Network |
| --- | --- | --- |
| `demo` (default) | Synthetic fixture data | Offline |
| `live` | Recent birding evidence from the hosted service | Internet required |

The bundle includes its Python runtime. If your selected release has no MCPB
attachment, use the PyPI stdio setup below. Live mode connects to the hosted birding engine.

### Stdio-compatible hosts

Use Python 3.13 or 3.14 and a current, patched uv. Configure your MCP host
to launch the live bridge:

```sh
uvx --from birdingbuddy-mcp birdingbuddy-stdio
```

For hosts that accept an `mcpServers` JSON configuration:

```json
{
  "mcpServers": {
    "birdingbuddy": {
      "command": "uvx",
      "args": ["--from", "birdingbuddy-mcp", "birdingbuddy-stdio"]
    }
  }
}
```

The package also exposes `birdingbuddy-mcp` as an alias for the live command.
See [Development](#development) for version pinning and locked installations.

### Try a live request

> Where should I go birding in the East Bay today?

Use Remote MCP or a local Client in Live mode. A successful response can
provide ranked hotspots and recent evidence; it may instead report no matches
or unavailable evidence. Card rendering depends on your host.
Live connections send tool inputs to the hosted service under the
[BirdingBuddy privacy policy](https://birdingbuddy.app/web/privacy).

## What you can do

| Adventure | Example request |
| --- | --- |
| Explore somewhere new | Where can I go birding in East Bay? |
| Look for a favorite bird | Is there recent evidence of American Coot in East Bay? |
| Plan your next outing | Which hotspot should I visit this weekend? |

Supply a trip date as `YYYY-MM-DD`, or omit it for today's date at the
destination. If no location is shared, provide a city or public landmark.

## Offline demo

Try the same local integration with invented taxonomy and evidence for Lantern
Marsh. No account or API key is needed. For the Desktop extension, select
`demo`. For a stdio host, use `birdingbuddy-stdio-demo` as the executable:

```sh
uvx --from birdingbuddy-mcp birdingbuddy-stdio-demo
```

In your assistant, try:

> Let’s explore Lantern Marsh.

The demo can suggest Lantern Marsh Lookout, with fictional reports of Amber
Lanternbird and Moss Lanternbird. It uses a fixed fixture date when you omit
the trip date. Life List filters may leave no matching evidence. The demo
rejects `targets` and `require_recent_target` and does not use geographic
time-zone lookup.

## Public tools

| Tool | Purpose |
| --- | --- |
| `search_places` | Find supported birding destinations. |
| `resolve_targets` | Resolve bird names and target groups. |
| `check_species_evidence` | Check recent evidence for target birds. |
| `find_birding_opportunities` | Rank hotspots using recent evidence and planning preferences. |

These tools are available through Remote MCP and the live stdio bridge.
Consult the hosted tool schemas for supported inputs.

### Personalization

`find_birding_opportunities` accepts a request-scoped `life_list` and
`life_list_filter`: `all` (default), `new_only`, or `seen_only`.
The last two require a nonempty list. The bridge forwards the list for that
call without saving it.

### Require a recent report of a target bird

On the hosted service, set `require_recent_target` to `true` with
`goal: "closest"` and one entry in `targets` that resolves to a single
unambiguous species. The default is `false`. The service keeps only public
hotspots with a report of that species at the same hotspot in the requested
recent window, then ranks the remaining spots by Closest. Strict mode does
not support New/Seen or a maximum one-way driving time. If complete coverage
yields no matches, the result is empty. If coverage is incomplete or
unavailable, the service reports that it cannot verify the result.

### Time-zone source credit

When the hosted report uses a coordinate lookup to determine the
destination's time zone, its result includes a report-level
`timezone_boundary_notice` crediting Timezone Boundary Builder and
OpenStreetMap contributors under ODbL 1.0. The credit can appear with an
explicit trip date or an empty result. The stdio bridge relays the optional
notice and card resources. Whether a host displays them depends on the host.

## Compatibility and troubleshooting

The Client and Hosted Server have independent versions. The release notes
describe Client changes for each version. Remote MCP and the live stdio
bridge use the same hosted service and require internet access. The bridge
relays public tool schemas, results and card resources. Card rendering
depends on the host. The bridge uses the legacy handshake by default to give
the hosted service more time to start. Set `BIRDINGBUDDY_MCP_PROTOCOL=auto` in the local stdio process environment to try
modern MCP. The SDK gives modern discovery 10 seconds. The first auto
connection to an idle hosted service can time out because the service may
take about a minute to start. If that happens, wait about a minute and
reconnect manually, or keep the legacy default. Auto mode uses the legacy
handshake only after the upstream explicitly reports that discovery is
unsupported or advertises a compatible legacy version.

The bridge can relay three planning templates: plan a birding trip, find a
target species, and prepare a hotspot visit. Prompt discovery and rendering
require the hosted service to advertise prompts and allow anonymous prompt
access. Native prompt menus depend on the host.

With auto negotiation and a modern host that declares standard MCP Form
support, the bridge can relay a destination selection when the hosted
service offers one. A confirmed selection resumes the original request once.
With a legacy connection or a host that does not support forms, clarify
ambiguous places in conversation. Platform-specific forms and Tasks are
outside this bridge's supported feature set.

For live connections, shared rate and concurrency limits apply. For HTTP
429, follow any supplied wait time before retrying manually. HTTP 403 can
come from the service or an intermediary; check host error details, stderr
and network or proxy settings if startup fails.

## Development

For a repeatable Client version, replace `birdingbuddy-mcp` with
`birdingbuddy-mcp@<version>` in the uvx command, choosing a version listed on
[PyPI](https://pypi.org/project/birdingbuddy-mcp/#history). To also use
the release's dependency lock, check out its Git tag before running
`uv sync --locked --no-editable`.

To install from a source checkout:

```sh
git clone https://github.com/korsakowii/birdingbuddy-mcp.git
cd birdingbuddy-mcp
uv sync --locked --no-editable
```

Use the absolute path to the installed command in your host configuration.
For example, on macOS or Linux:

```json
{
  "mcpServers": {
    "birdingbuddy": {
      "command": "/absolute/path/to/birdingbuddy-mcp/.venv/bin/birdingbuddy-stdio"
    }
  }
}
```

After the initial dependency installation from PyPI, the demo and tests
can run without external network access:

```sh
uv run --offline --locked --no-editable python -m pytest -q
```

The package also includes the species-name and identity validation library.
See the [synthetic taxonomy guide](birdingbuddy_public/taxonomy/README.md)
for configuring `BIRDINGBUDDY_TAXONOMY_DIR` before importing it.

## License, citation and support

The source is [MIT licensed](LICENSE). Live eBird data is not covered by
that license; see [third-party notices](THIRD_PARTY_NOTICES.md).
Use [CITATION.cff](CITATION.cff) to cite the software. See the
[release history](https://github.com/korsakowii/birdingbuddy-mcp/releases)
for version-specific changes.
See [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md) for feedback
and vulnerability reporting.

[badge-pypi]: https://img.shields.io/pypi/v/birdingbuddy-mcp?style=flat&label=PyPI&labelColor=414C45&color=D3E9E1
[badge-release]: https://img.shields.io/github/v/release/korsakowii/birdingbuddy-mcp?style=flat&label=Release&labelColor=414C45&color=D6E6F8
[badge-license]: https://img.shields.io/github/license/korsakowii/birdingbuddy-mcp?style=flat&label=License&labelColor=414C45&color=E1EDD2
[badge-python]: https://img.shields.io/badge/dynamic/json?style=flat&label=Python&labelColor=414C45&color=F4DCD3&url=https%3A%2F%2Fpypi.org%2Fpypi%2Fbirdingbuddy-mcp%2Fjson&query=%24.info.requires_python
[badge-doi]: https://img.shields.io/badge/dynamic/json?style=flat&label=DOI&labelColor=414C45&color=ECDCE3&url=https%3A%2F%2Fapi.datacite.org%2Fdois%2F10.5281%2Fzenodo.24888497&query=%24.data.attributes.doi
[badge-ci]: https://img.shields.io/github/actions/workflow/status/korsakowii/birdingbuddy-mcp/pull-requests.yml?style=flat&label=CI&labelColor=414C45&color=E1E7E2&branch=main
[badge-mcp-registry]: https://img.shields.io/badge/dynamic/json?style=flat&label=MCP+Registry&labelColor=414C45&color=E4DAF2&url=https%3A%2F%2Fregistry.modelcontextprotocol.io%2Fv0.1%2Fservers%2Fio.github.korsakowii%252Fbirdingbuddy-mcp-stdio%2Fversions%2Flatest&query=%24.server.version&prefix=v

[badge-link-pypi]: https://pypi.org/project/birdingbuddy-mcp/
[badge-link-release]: https://github.com/korsakowii/birdingbuddy-mcp/releases/latest
[badge-link-license]: https://github.com/korsakowii/birdingbuddy-mcp/blob/main/LICENSE
[badge-link-python]: https://pypi.org/pypi/birdingbuddy-mcp/json
[badge-link-doi]: https://doi.org/10.5281/zenodo.24888497
[badge-link-ci]: https://github.com/korsakowii/birdingbuddy-mcp/actions/workflows/pull-requests.yml?query=branch%3Amain
[badge-link-mcp-registry]: https://registry.modelcontextprotocol.io/v0.1/servers/io.github.korsakowii%2Fbirdingbuddy-mcp-stdio/versions/latest
