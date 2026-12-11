"""Build a macOS arm64 Binary MCPB from frozen source and a locked wheel target."""

import argparse
import csv
import hashlib
import io
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

RUNTIME_DIGEST = "268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474"
LICENSES_DIGEST = "f0c9f1fd14eb4d934d5c7630a9003eabdcc6002ccaa82347709725ac0d7d10ed"
INTERPRETER = "server/python/bin/python3.13"
STDLIB = ("python", "lib", "python3.13")
STDLIB_EXCLUSIONS = {
    "config-3.13-darwin", "ensurepip", "idlelib", "site-packages", "tkinter", "turtle.py", "turtledemo",
}
CLIENT_PACKAGES = {"birdingbuddy", "birdingbuddy_public"}
CLIENT_RECORDS = {"CITATION.cff", "LICENSE", "README.md", "THIRD_PARTY_NOTICES.md", "uv.lock"}
OVERLAY = Path(__file__).resolve().parent


def check_digest(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Unexpected SHA-256 for {path.name}")


def members(path):
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(f"Unsafe source member {name}")
            yield name.parts, archive.extractfile(member).read()


def source_entries(source, version):
    runtime_version_seen = False
    for parts, payload in members(source):
        if len(parts) < 2 or parts[0] != f"birdingbuddy-mcp-{version}":
            continue
        relative = "/".join(parts[1:])
        if relative == "birdingbuddy_public/version.txt":
            if runtime_version_seen or payload != f"{version}\n".encode("ascii"):
                raise ValueError("Client runtime version mismatch or duplicate")
            runtime_version_seen = True
        if parts[1] in CLIENT_PACKAGES:
            yield "server/client/" + relative, payload
        elif relative in CLIENT_RECORDS:
            yield "client-records/" + relative, payload
    if not runtime_version_seen:
        raise ValueError("Missing Client runtime version")


def runtime_entries(runtime, full):
    for parts, payload in members(runtime):
        is_stdlib = (
            parts[:3] == STDLIB
            and len(parts) > 3
            and parts[3] not in STDLIB_EXCLUSIONS
            and not parts[-1].startswith("_tkinter.")
            and "__pycache__" not in parts
            and not parts[-1].endswith((".pyc", ".pyo"))
        )
        if is_stdlib or parts == ("python", "bin", "python3.13"):
            yield "server/" + "/".join(parts), payload
    archive_names = subprocess.check_output(["/usr/bin/tar", "-tf", str(full)], text=True)
    for name in archive_names.splitlines():
        parts = PurePosixPath(name).parts
        if len(parts) == 3 and parts[:2] == ("python", "licenses") and parts[2].startswith("LICENSE."):
            payload = subprocess.check_output(["/usr/bin/tar", "-xOf", str(full), name])
            yield "server/python/licenses/" + parts[2], payload


def vendor_entries(vendor):
    for path in vendor.rglob("*"):
        relative = path.relative_to(vendor)
        if path.is_symlink():
            raise ValueError(f"Unexpected wheel symlink {relative}")
        if not path.is_file() or relative.parts[0] in {".lock", "bin", "share"}:
            continue
        if "__pycache__" in relative.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        payload = path.read_bytes()
        if path.name == "RECORD" and path.parent.suffix == ".dist-info":
            rows = csv.reader(io.StringIO(payload.decode()))
            output = io.StringIO()
            csv.writer(output, lineterminator="\n").writerows(
                row for row in rows if not row[0].startswith(("bin/", "share/"))
            )
            payload = output.getvalue().encode()
        yield "server/lib/" + relative.as_posix(), payload


def build(source, runtime, full, vendor, destination, version, source_sha256):
    check_digest(source, source_sha256)
    check_digest(runtime, RUNTIME_DIGEST)
    check_digest(full, LICENSES_DIGEST)
    files = {
        "manifest.json": (OVERLAY / "manifest.json").read_bytes().replace(b"@CLIENT_VERSION@", version.encode("ascii")),
        "server/main.py": (OVERLAY / "main.py").read_bytes(),
    }
    for entries in (source_entries(source, version), runtime_entries(runtime, full), vendor_entries(vendor)):
        for name, data in entries:
            if name in files:
                raise ValueError(f"Duplicate bundle member {name}")
            files[name] = data
    if INTERPRETER not in files or not any(name.startswith("server/lib/mcp/") for name in files):
        raise ValueError("Bundle requires the bundled interpreter and locked MCP wheels")
    with ZipFile(destination, mode="x") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name == INTERPRETER else 0o100644) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED, compresslevel=6)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "runtime", "full", "vendor", "destination"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--source-sha256", required=True)
    build(**vars(parser.parse_args()))
