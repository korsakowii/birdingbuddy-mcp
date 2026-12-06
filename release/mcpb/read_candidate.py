"""Verify the immutable GitHub Actions candidate archive before publishing it."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from zipfile import ZipFile

REPORTS = {"SHA256SUMS", "demo.txt", "runtime.json", "tools.txt", "wheels.json"}


def verify(archive, archive_digest, identity):
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != archive_digest:
            raise ValueError("GitHub Actions archive digest mismatch")
    with ZipFile(archive) as candidate:
        names = candidate.namelist()
        expected = REPORTS | {"candidate.json", identity["asset"]}
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("Unexpected or duplicate GitHub Actions archive members")
        receipt = json.loads(candidate.read("candidate.json"))
        if {key: receipt.get(key) for key in identity} != identity:
            raise ValueError("Candidate run, attempt, source or workflow identity mismatch")
        evidence = receipt.get("evidence_sha256", {})
        if set(evidence) != REPORTS:
            raise ValueError("Incomplete candidate evidence")
        for report in REPORTS:
            if hashlib.sha256(candidate.read(report)).hexdigest() != evidence[report]:
                raise ValueError(f"Candidate evidence digest mismatch: {report}")
        package = candidate.read(identity["asset"])
    if hashlib.sha256(package).hexdigest() != identity["sha256"]:
        raise ValueError("MCPB digest does not match the reviewed selector")
    return package


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    version = os.environ["VERSION"]
    asset = f"birdingbuddy-mcp-stdio-{version}-macos-arm64-binary.mcpb"
    identity = {
        "asset": asset,
        "version": version,
        "sha256": os.environ["CANDIDATE_SHA256"],
        "source_commit": os.environ["APPROVED_COMMIT"],
        "source_tree": os.environ["SOURCE_TREE"],
        "source_sha256": os.environ["SOURCE_SHA256"],
        "workflow_commit": os.environ["CANDIDATE_WORKFLOW_SHA"],
        "run_id": os.environ["CANDIDATE_RUN"],
        "run_attempt": os.environ["CANDIDATE_ATTEMPT"],
    }
    package = verify(args.archive, os.environ["CANDIDATE_ARCHIVE_SHA256"], identity)
    args.output.mkdir()
    (args.output / asset).write_bytes(package)


if __name__ == "__main__":
    main()
