"""Normalize setuptools' tar and gzip metadata while preserving sdist files."""

import argparse
import gzip
import tarfile
from pathlib import Path, PurePosixPath


def normalize(source: Path, destination: Path, epoch: int) -> None:
    with tarfile.open(source, "r:gz") as archive:
        members = sorted(archive.getmembers(), key=lambda member: member.name)
        names = set()
        for member in members:
            path = PurePosixPath(member.name)
            if (
                path.is_absolute()
                or ".." in path.parts
                or member.name in names
                or not (member.isfile() or member.isdir())
            ):
                raise ValueError(f"Unexpected tar member: {member.name}")
            names.add(member.name)

        with destination.open("xb") as raw:
            with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=epoch) as packed:
                with tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as output:
                    for member in members:
                        normalized = tarfile.TarInfo(member.name)
                        normalized.type = member.type
                        normalized.mode = member.mode
                        normalized.size = member.size
                        normalized.mtime = epoch
                        if member.isfile():
                            with archive.extractfile(member) as payload:
                                output.addfile(normalized, payload)
                        else:
                            output.addfile(normalized)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--epoch", type=int, required=True)
    args = parser.parse_args()
    normalize(args.source, args.destination, args.epoch)
