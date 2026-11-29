# Third-party notices

## Software and data

BirdingBuddy source in this slice is distributed under the MIT license. The
demo place, recommendation, and bundled taxonomy JSON fixtures are fictional.
The fixture README explains the source label used to exercise the supplemental
alias reader.

The shared source also contains hand-written language and taxonomic rules.
These include broad bird terms, the spelling and punctuation variant for
Long-tailed Jaeger, and four supported group queries built from standard bird
family names. The family names can be cross-checked in the
[IOC World Bird List family index](https://www.worldbirdnames.org/new/classification/family-index-2/).

The export ships empty production compatibility tables. Historical Life List
aliases, provider species-code equivalences, real production regression rows,
and eBird and Wikidata taxonomy files stay outside the export. The MIT license
covers the software. Live observations returned by the hosted service are
external data and are outside the software license. Data obtained from the eBird API remains
subject to the Cornell Lab's [API terms](https://www.birds.cornell.edu/home/ebird-api-terms-of-use/)
and [Data Access Terms](https://www.birds.cornell.edu/home/ebird-data-access-terms-of-use/).

## Dependencies

The wheel does not bundle third-party libraries. The lock records the exact
Python dependencies and PyPI artifact hashes. Each dependency retains its
upstream license and any notices shipped with its distribution. For example,
typing-extensions is PSF-2.0 and cryptography offers Apache-2.0 or
BSD-3-Clause. These are installed as
separate packages.

| Direct dependency | Use | Upstream license |
| --- | --- | --- |
| [MCP Python SDK](https://pypi.org/project/mcp/) | MCP stdio and Streamable HTTP transports | MIT |
| [HTTPX2](https://pypi.org/project/httpx2/) | HTTP diagnostics for the MCP bridge | BSD-3-Clause |
| [setuptools](https://pypi.org/project/setuptools/) | Wheel build | MIT |
| [pytest](https://pypi.org/project/pytest/) | Test runner | MIT |

The optional GitHub workflow uses [checkout](https://github.com/actions/checkout)
and [setup-python](https://github.com/actions/setup-python) under MIT, and
[uv](https://github.com/astral-sh/uv) under MIT or Apache-2.0. Source and wheel
licenses do not grant rights to product marks or externally obtained datasets.
