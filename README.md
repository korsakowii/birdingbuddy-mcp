# BirdingBuddy MCP

<!-- mcp-name: io.github.korsakowii/birdingbuddy-mcp-stdio -->

[![Published PyPI version][badge-pypi]][badge-link-pypi]
[![Latest GitHub release version][badge-release]][badge-link-release]
[![Latest published stdio MCP Registry version][badge-mcp-registry]][badge-link-mcp-registry]\
[![Python requirement for the published PyPI package][badge-python]][badge-link-python]
[![Repository license][badge-license]][badge-link-license]
[![Standalone MCP CI on main][badge-ci]][badge-link-ci]\
[![Zenodo DOI for all Client releases][badge-doi]][badge-link-doi]

Plan birding outings using recent eBird evidence. Recent reports describe
where birds have been reported. They cannot predict a sighting.

This repository contains the open-source, MIT-licensed BirdingBuddy MCP Client.
It includes a stdio bridge for MCP hosts and a synthetic offline demo.
The closed-source [BirdingBuddy](https://birdingbuddy.app/) Hosted Server
provides the live tools and report generation as a separate service.

## Quick start

**Remote MCP (recommended):** add this Streamable HTTP endpoint to a
compatible MCP host. No sign-in is required for the four public tools.

```text
https://mcp.birdingbuddy.app/mcp
```

**Stdio-only hosts:** use Python 3.13 or 3.14 and a current, patched uv.
Configure the host to run:

```sh
uvx --from birdingbuddy-mcp birdingbuddy-stdio
```

Use `uvx` as the command and `--from`, `birdingbuddy-mcp`, and
`birdingbuddy-stdio` as its arguments in that order. For a repeatable
Client version, replace `birdingbuddy-mcp` with
`birdingbuddy-mcp@<version>`, choosing a version already listed on
[PyPI](https://pypi.org/project/birdingbuddy-mcp/#history). To also use
the release's dependency lock, check out its Git tag before running
`uv sync --locked --no-editable`.

The package exposes `birdingbuddy-mcp` as an alias for the live command.
The live bridge sends tool inputs to the Hosted Server under the
[BirdingBuddy privacy policy](https://birdingbuddy.app/web/privacy).

**Claude Desktop on Apple Silicon Macs:** choose a release with a
`birdingbuddy-mcp-stdio-<version>-macos-arm64-binary.mcpb` asset in the
[GitHub release list](https://github.com/korsakowii/birdingbuddy-mcp/releases).
In Claude Desktop, open **Settings → Desktop app**, select **Manage** next
to **Extensions**, then choose **Advanced settings → Install extension** and
select the file. The bundle includes its Python runtime and starts in the
offline Demo using synthetic data. Enter `live` in **Mode** to connect to the
Hosted Server. If your chosen release has no MCPB attachment, use the PyPI
stdio setup above.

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

### Client and server compatibility

The Client and Hosted Server have independent versions. The release notes
describe Client changes for each version. Remote MCP and the live stdio
bridge use the same hosted service and require internet access. The bridge
relays public tool schemas, results and card resources. Card rendering
depends on the host. The bridge uses the legacy handshake by default to give the hosted service more time to start. Set
`BIRDINGBUDDY_MCP_PROTOCOL=auto` in the local stdio process environment to try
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

## Public tools

| Tool | Purpose |
| --- | --- |
| `search_places` | Find supported birding destinations. |
| `resolve_targets` | Resolve bird names and target groups. |
| `check_species_evidence` | Check recent evidence for target birds. |
| `find_birding_opportunities` | Rank hotspots using recent evidence and planning preferences. |

Try: "Where should I go birding in East Bay today? Give me one
recommendation using reports from the last seven days." Supply an explicit trip
date as `YYYY-MM-DD`, or omit it for today's date at the destination. Ask for a
city or public landmark if no location was shared. For species evidence, try
American Coot in East Bay.

`find_birding_opportunities` accepts a request-scoped `life_list` and
`life_list_filter`: `all` (default), `new_only`, or `seen_only`.
The last two require a nonempty list. The bridge forwards the list for that
call without saving it. Consult the hosted tool schemas for supported inputs.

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

## Offline demo

To try the synthetic demo, use the same stdio configuration with
`birdingbuddy-stdio-demo` as the executable instead. It starts a local
loopback gateway and uses invented taxonomy and evidence for Lantern Marsh.
No account or API key is needed. Call `find_birding_opportunities` with:

```json
{"destination":"Lantern Marsh","requested_date":"2026-10-10","life_list":["Amber Lanternbird"],"life_list_filter":"new_only"}
```

The demo returns Moss Lanternbird as `New for you`. With `seen_only`, it
returns Amber Lanternbird instead. Without a Life List, both birds appear.
The demo uses a fixed seven-day synthetic evidence window and defaults to the
fixture date `2026-10-10` when the trip date is omitted. It validates explicit
dates and returns at most one balanced recommendation. No recommendation is
returned if the filter leaves no evidence. The demo rejects `targets` and
`require_recent_target` and does not use geographic time-zone lookup.

The package also includes the species-name and identity validation library.
See the [synthetic taxonomy guide](birdingbuddy_public/taxonomy/README.md)
for configuring `BIRDINGBUDDY_TAXONOMY_DIR` before importing it.

## Tests and limitations

After the initial dependency installation from PyPI, the demo and tests
can run without external network access:

```sh
uv run --offline --locked --no-editable python -m pytest -q
```

For live connections, shared rate and concurrency limits apply. For HTTP
429, follow any supplied wait time before retrying manually. HTTP 403 can
come from the service or an intermediary; check host error details, stderr
and network or proxy settings if startup fails.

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
