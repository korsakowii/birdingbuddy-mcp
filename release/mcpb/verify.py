"""Inspect the exact unpacked macOS Binary MCPB and audit its wheels."""

import argparse
import base64
import csv
import hashlib
import json
import re
import subprocess
from email.parser import BytesParser
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

INTERPRETER = "server/python/bin/python3.13"
PRIVACY = "https://birdingbuddy.app/web/privacy"


def verify_wheels(root):
    packages = []
    vendor = root / "server/lib"
    for directory in sorted(vendor.glob("*.dist-info")):
        metadata = BytesParser().parsebytes((directory / "METADATA").read_bytes())
        if not any(p.is_file() and p.name.lower().startswith(("license", "copying", "notice"))
                   for p in directory.rglob("*")):
            raise ValueError(f"Wheel license missing from {directory.name}")
        with (directory / "RECORD").open(newline="") as record:
            for name, digest, size in csv.reader(record):
                path = (vendor / name).resolve()
                if vendor not in path.parents or not path.is_file():
                    raise ValueError(f"Invalid wheel RECORD path: {name}")
                if not digest:
                    if path != directory / "RECORD" or size:
                        raise ValueError(f"Unsigned wheel RECORD entry: {name}")
                    continue
                data = path.read_bytes()
                encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
                if digest != f"sha256={encoded}" or size != str(len(data)):
                    raise ValueError(f"Wheel RECORD mismatch: {name}")
        packages.append({"name": metadata["Name"], "version": metadata["Version"]})
    if not packages or len({item["name"].lower() for item in packages}) != len(packages):
        raise ValueError("Missing or duplicate bundled wheels")
    return packages


def verify_abi(root, files):
    for name in files:
        if name != INTERPRETER and not name.endswith((".so", ".dylib")):
            continue
        executable = root / name
        if subprocess.check_output(["lipo", "-archs", executable], text=True).strip() != "arm64":
            raise ValueError(f"Binary is not arm64: {name}")
        commands = subprocess.check_output(["otool", "-l", executable], text=True)
        loads = re.findall(
            r"(?m)^\s*cmd LC_(?:LOAD|LOAD_WEAK|REEXPORT|LAZY_LOAD|LOAD_UPWARD)_DYLIB\n"
            r"[^\n]*\n\s*name (.+?) \(offset \d+\)$", commands
        )
        load_commands = re.findall(r"(?m)^\s*cmd LC_(?:LOAD|LOAD_WEAK|REEXPORT|LAZY_LOAD|LOAD_UPWARD)_DYLIB$", commands)
        if len(loads) != len(load_commands):
            raise ValueError(f"Unrecognized load command in {name}")
        for load in loads:
            if not load.startswith(("/usr/lib/", "/System/Library/Frameworks/")):
                raise ValueError(f"Non-system load dependency: {name}: {load}")
        build = subprocess.check_output(["vtool", "-show-build", executable], text=True)
        match = re.search(r"(?m)^\s*(?:minos|version)\s+(\d+)(?:\.\d+)*\s*$", build)
        if not match or int(match[1]) > 11:
            raise ValueError(f"Unsupported minimum macOS version: {name}")
    subprocess.run(["codesign", "--verify", "--strict", root / INTERPRETER], check=True)


def audit(packages):
    payload = {"queries": [
        {"package": {"name": p["name"], "ecosystem": "PyPI"}, "version": p["version"]}
        for p in packages
    ]}
    request = Request("https://api.osv.dev/v1/querybatch", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=30) as response:
        results = json.load(response)["results"]
    if len(results) != len(packages):
        raise ValueError("Incomplete OSV dependency results")
    issues = [f'{p["name"]} {p["version"]}: {v["id"]}' for p, result in zip(packages, results)
              for v in result.get("vulns", [])]
    if issues:
        raise ValueError("Bundled wheel vulnerabilities: " + ", ".join(issues))


def verify(bundle, root, version):
    with ZipFile(bundle) as archive:
        files = archive.namelist()
        if len(set(files)) != len(files) or archive.testzip():
            raise ValueError("Duplicate or corrupt archive entries")
        for name in files:
            path = root / name
            if path.is_symlink() or not path.is_file() or path.read_bytes() != archive.read(name):
                raise ValueError(f"Unpacked payload does not match {name}")
    manifest = json.loads((root / "manifest.json").read_text())
    arguments = ["-I", "-S", "-B", "${__dirname}/server/main.py", "${user_config.mode}"]
    expected = {"type": "binary", "entry_point": INTERPRETER,
                "mcp_config": {"command": "${__dirname}/" + INTERPRETER, "args": arguments}}
    if (manifest["version"] != version or manifest["privacy_policies"] != [PRIVACY]
            or manifest["license"] != "MIT" or manifest["server"] != expected
            or manifest["compatibility"]["platforms"] != ["darwin"]
            or manifest["user_config"]["mode"]["default"] != "demo"):
        raise ValueError("Binary manifest, default Demo, privacy or version mismatch")
    runtime_version = "server/client/birdingbuddy_public/version.txt"
    if runtime_version not in files or (root / runtime_version).read_bytes() != f"{version}\n".encode("ascii"):
        raise ValueError("Binary Client runtime version missing or mismatched")
    for license_file in ("client-records/LICENSE", "client-records/THIRD_PARTY_NOTICES.md",
                         "server/python/licenses/LICENSE.cpython.txt",
                         "server/python/licenses/LICENSE.openssl-3.txt"):
        if license_file not in files or not (root / license_file).stat().st_size:
            raise ValueError(f"Required license file is missing: {license_file}")
    verify_abi(root, files)
    packages = verify_wheels(root)
    args = [str(root / INTERPRETER), "-I", "-S", "-B", str(root / "server/main.py"), "demo"]
    return packages, args


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "root"):
        parser.add_argument(name, type=Path)
    parser.add_argument("version")
    parser.add_argument("argv", type=Path)
    parser.add_argument("--audit", action="store_true")
    options = parser.parse_args()
    result, command = verify(options.bundle, options.root.resolve(), options.version)
    if options.audit:
        audit(result)
    options.argv.write_text(json.dumps(command))
    print(json.dumps(result, sort_keys=True))
