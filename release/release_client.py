"""Validate Client release inputs and read public PyPI distribution metadata."""

import argparse
import hashlib
import json
import os
import re
import tomllib
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

PROJECT = "birdingbuddy-mcp"
REGISTRY_NAME = "io.github.korsakowii/birdingbuddy-mcp-stdio"
REPO = "https://github.com/korsakowii/birdingbuddy-mcp"
SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
SCHEMA_SHA256 = "3fba09590c99f61735d234822279f4223fab9e300c0a81e81c91ab62a4114de0"


def expected_files(version: str) -> dict[str, str]:
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version):
        raise ValueError("Release version must be a final X.Y.Z version")
    files = {
        f"birdingbuddy_mcp-{version}-py3-none-any.whl": os.environ["WHEEL_SHA256"],
        f"birdingbuddy_mcp-{version}.tar.gz": os.environ["SDIST_SHA256"],
    }
    if any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in files.values()):
        raise ValueError("Expected lowercase SHA-256 digests")
    return files


def verify_install_examples(readme: str, notes: str, version: str) -> None:
    """Keep evergreen instructions separate from version-specific install examples."""
    quick_start = re.search(r"^## Quick start[ \t]*\n(.*?)(?=^## |\Z)", readme, re.MULTILINE | re.DOTALL)
    default = rf"^uvx --from {PROJECT} birdingbuddy-stdio$"
    if quick_start is None or not re.search(default, quick_start[1], re.MULTILINE):
        raise ValueError("README Quick start must include the unpinned Client install command")
    client_pin = rf"""\b{PROJECT}(?:@|==)(v?\d[^\s`'"<>)]*)"""
    versioned_url = rf"(?:https://pypi\.org/project/{PROJECT}/|{re.escape(REPO)}/releases/(?:tag|download)/v?)\d"
    if re.search(client_pin, quick_start[1]) or re.search(versioned_url, quick_start[1]):
        raise ValueError("README Quick start must use version-neutral Client install examples and links")
    for pin in re.findall(rf"""\buvx[ \t]+--from(?:=|[ \t]+)["']?{client_pin}""", notes):
        if pin.removeprefix("v").rstrip(".") != version:
            raise ValueError(f"Release notes install example pins {pin}; Client version is {version}")


def verify_cline_install_doc(readme: str, guide: Path) -> None:
    if (
        "](llms-install.md)" not in readme
        or not guide.is_file()
        or not guide.read_text(encoding="utf-8").strip()
    ):
        raise ValueError("Client source must include the linked, nonempty Cline installation guide")


def verify_source(version: str) -> None:
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    lock = tomllib.loads(Path("uv.lock").read_text())
    locked, = (entry for entry in lock["package"] if entry["source"] == {"editable": "."})
    descriptor = json.loads(Path("server.json").read_bytes())
    citation = Path("CITATION.cff").read_text().splitlines()
    readme = Path("README.md").read_text()
    dates = [line.removeprefix("date-released: ") for line in citation if line.startswith("date-released: ")]
    if (
        [project["name"], locked["name"]] != [PROJECT, PROJECT]
        or [project["version"], locked["version"], descriptor["version"]] != [version] * 3
        or not Path("birdingbuddy_public/version.txt").is_file()
        or Path("birdingbuddy_public/version.txt").read_bytes() != f"{version}\n".encode("ascii")
        or f'version: "{version}"' not in citation
        or len(dates) != 1
        or date.fromisoformat(dates[0]).isoformat() != dates[0]
        or project["scripts"].get("birdingbuddy-stdio") != "birdingbuddy_public.live:main"
        or project["scripts"].get(PROJECT) != project["scripts"]["birdingbuddy-stdio"]
        or f"<!-- mcp-name: {REGISTRY_NAME} -->" not in readme
    ):
        raise ValueError("Client metadata, release date or installed console entry disagrees")
    if (
        descriptor.get("$schema") != SCHEMA
        or descriptor["name"] != REGISTRY_NAME
        or descriptor.get("repository") != {"source": "github", "url": REPO, "id": "1477029166"}
        or "remotes" in descriptor
        or descriptor["packages"] != [{
            "registryType": "pypi", "identifier": PROJECT, "version": version,
            "runtimeHint": "uvx", "transport": {"type": "stdio"},
        }]
    ):
        raise ValueError("Registry descriptor must cover exactly the matching Client stdio package")
    notes = Path(f"release/v{project['version']}.md").read_text()
    verify_install_examples(readme, notes, project["version"])
    verify_cline_install_doc(readme, Path("llms-install.md"))
    validate_schema(descriptor)


def validate_schema(descriptor: dict) -> None:
    import jsonschema

    with urlopen(SCHEMA, timeout=30) as response:
        raw_schema = response.read()
    if hashlib.sha256(raw_schema).hexdigest() != SCHEMA_SHA256:
        raise ValueError("Registry schema digest changed")
    schema = json.loads(raw_schema)
    jsonschema.validators.validator_for(schema)(schema).validate(descriptor)


def with_mcpb(descriptor: dict, version: str, digest: str) -> dict:
    from release_assets import asset_names

    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Expected approved MCPB SHA-256")
    if descriptor["version"] != version or len(descriptor["packages"]) != 1:
        raise ValueError("Expected the frozen single-package stdio descriptor")
    _, name = asset_names(version)
    package = {
        "registryType": "mcpb",
        "identifier": f"{REPO}/releases/download/v{version}/{name}",
        "fileSha256": digest,
        "transport": {"type": "stdio"},
    }
    return {**descriptor, "packages": [*descriptor["packages"], package]}


def read_pypi(version: str, expected: dict[str, str]) -> set[str]:
    try:
        with urlopen(f"https://pypi.org/pypi/{PROJECT}/{version}/json", timeout=30) as response:
            release = json.load(response)
    except HTTPError as failure:
        if failure.code == 404:
            return set()
        raise

    info = release["info"]
    if (
        info["name"] != PROJECT
        or info["version"] != version
        or f"mcp-name: {REGISTRY_NAME}" not in info["description"]
        or not release["urls"]
    ):
        raise ValueError("PyPI identity, version or ownership marker does not match")

    present = set()
    for asset in release["urls"]:
        filename = asset["filename"]
        url = urlsplit(asset["url"])
        if (
            filename in present
            or filename not in expected
            or asset["digests"]["sha256"] != expected[filename]
            or asset["yanked"]
            or url.scheme != "https"
            or url.netloc != "files.pythonhosted.org"
        ):
            raise ValueError(f"Conflicting public PyPI file: {filename}")
        with urlopen(asset["url"], timeout=30) as response:
            digest = hashlib.file_digest(response, "sha256").hexdigest()
        if digest != expected[filename]:
            raise ValueError(f"PyPI download digest mismatch: {filename}")
        present.add(filename)
    return present


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("source", "plan-pypi", "verify-pypi", "registry-mcpb"))
    parser.add_argument("version")
    parser.add_argument("--descriptor", type=Path)
    args = parser.parse_args()
    expected = expected_files(args.version)
    if args.mode == "source":
        verify_source(args.version)
    elif args.mode == "registry-mcpb":
        from release_assets import approval

        if args.descriptor is None:
            parser.error("--descriptor is required for registry-mcpb")
        descriptor = json.loads(args.descriptor.read_text())
        combined = with_mcpb(descriptor, args.version, approval(os.environ["MCPB_APPROVAL"])[-1])
        validate_schema(combined)
        args.descriptor.write_text(json.dumps(combined, indent=2) + "\n")
    else:
        present = read_pypi(args.version, expected)
        missing = set(expected) - present
        if args.mode == "verify-pypi" and missing:
            raise SystemExit("Public PyPI is missing: " + ", ".join(sorted(missing)))
        if args.mode == "plan-pypi":
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
                for label, name in zip(("wheel", "sdist"), expected, strict=True):
                    output.write(f"missing_{label}={str(name in missing).lower()}\n")
        print(f"Verified {len(present)} of {len(expected)} public PyPI distribution files")


if __name__ == "__main__":
    main()
