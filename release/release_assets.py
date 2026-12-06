"""Plan or verify Client GitHub Release assets without mutating existing files."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.request import urlopen

REPOSITORY = "korsakowii/birdingbuddy-mcp"


def asset_names(version):
    return f"birdingbuddy-mcp-{version}.tar.gz", f"birdingbuddy-mcp-stdio-{version}-macos-arm64-binary.mcpb"


def download_digest(url):
    with urlopen(url, timeout=60) as response:
        return hashlib.file_digest(response, "sha256").hexdigest()


def plan(release, version, notes, source_digest, mcpb_digest=None, *, download=download_digest):
    tag = f"v{version}"
    if (release["tag_name"] != tag or release["name"] != f"BirdingBuddy MCP Client {tag}"
            or release["draft"] or release["prerelease"]
            or release["body"].removesuffix("\n") != notes.removesuffix("\n")):
        raise ValueError("Existing GitHub Release identity or notes conflict")
    source, mcpb = asset_names(version)
    if not re.fullmatch(r"[0-9a-f]{64}", source_digest):
        raise ValueError("Expected approved source archive SHA-256")
    expected = {source: source_digest}
    if mcpb_digest:
        expected[mcpb] = mcpb_digest
    seen = set()
    for asset in release["assets"]:
        name = asset["name"]
        if name in seen or name not in expected:
            raise ValueError(f"Unexpected, duplicate, or unapproved release asset: {name}")
        url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"
        if asset["state"] != "uploaded" or asset["digest"] != "sha256:" + expected[name]:
            raise ValueError(f"Conflicting release asset metadata: {name}")
        if asset["browser_download_url"] != url or download(url) != expected[name]:
            raise ValueError(f"Anonymous release download mismatch: {name}")
        seen.add(name)
    return set(expected) - seen


def approval(value):
    match = re.fullmatch(r"([1-9][0-9]*):([1-9][0-9]*):([1-9][0-9]*):([0-9a-f]{64})", value)
    if not match:
        raise ValueError("Expected candidate approval as run-id:attempt:artifact-id:sha256")
    return match.groups()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("release", type=Path)
    parser.add_argument("notes", type=Path)
    parser.add_argument("source_sha256")
    parser.add_argument("--approval")
    parser.add_argument("--require", action="append", choices=("source", "mcpb"), default=[])
    args = parser.parse_args()
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", args.version):
        raise ValueError("Expected a final release version")
    mcpb_digest = approval(args.approval)[-1] if args.approval else None
    if "mcpb" in args.require and mcpb_digest is None:
        parser.error("--require mcpb needs an approved candidate selector")
    missing = plan(json.loads(args.release.read_text()), args.version, args.notes.read_text(),
                   args.source_sha256, mcpb_digest)
    source, mcpb = asset_names(args.version)
    for label in args.require:
        if {"source": source, "mcpb": mcpb}[label] in missing:
            raise SystemExit(f"Public GitHub asset missing: {label}")
    print(json.dumps({"missing_source": source in missing, "missing_mcpb": mcpb in missing}))


if __name__ == "__main__":
    main()
