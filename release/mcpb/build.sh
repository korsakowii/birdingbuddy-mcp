#!/usr/bin/env bash
# Build and validate the same Client twice on the standard macOS arm64 runner.
set -euo pipefail
packaging="$(cd "$(dirname "$0")" && pwd)"
source_archive="$1"
out="$2"
: "${VERSION:?}" "${APPROVED_COMMIT:?}" "${SOURCE_SHA256:?}" "${SOURCE_TREE:?}"
if [[ "${RUNNER_ENVIRONMENT:-}" != github-hosted || "${RUNNER_OS:-}" != macOS ||
      "${RUNNER_ARCH:-}" != ARM64 || "$(uname -m)" != arm64 ]]; then
  echo 'Binary MCPB candidates require a GitHub-hosted macOS ARM64 runner.' >&2
  exit 1
fi
# The accepted ZIP used Apple's Python 3.9.6 and system zlib 1.2.12.
/usr/bin/python3 - <<'PYTHON'
import sys
import zlib

if sys.version_info[:3] != (3, 9, 6) or zlib.ZLIB_RUNTIME_VERSION != "1.2.12":
    raise SystemExit("ZIP toolchain differs from the reviewed Binary build")
PYTHON
[[ "$VERSION" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] || exit 1
[[ "$APPROVED_COMMIT" =~ ^[0-9a-f]{40}$ && "$SOURCE_TREE" =~ ^[0-9a-f]{40}$ ]] || exit 1
[[ "$SOURCE_SHA256" =~ ^[0-9a-f]{64}$ ]] || exit 1
work="$(mktemp -d)"
mkdir -p "$out" "$work/source" "$work/runtime" "$work/tools"
printf '%s  %s\n' "$SOURCE_SHA256" "$source_archive" | shasum -a 256 -c -
download() {
  local url="$1" hash="$2" output="$3"
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 2 --max-time 240 "$url" --output "$output"
  printf '%s  %s\n' "$hash" "$output" | shasum -a 256 -c -
}
runtime=https://github.com/astral-sh/python-build-standalone/releases/download/20261201
python_release=cpython-3.13.18%2B20261201-aarch64-apple-darwin
download "$runtime/$python_release-install_only_stripped.tar.gz" \
  268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474 "$work/runtime.tar.gz"
download "$runtime/$python_release-pgo%2Blto-full.tar.zst" \
  f0c9f1fd14eb4d934d5c7630a9003eabdcc6002ccaa82347709725ac0d7d10ed "$work/runtime-full.tar.zst"
download https://github.com/astral-sh/uv/releases/download/0.13.13/uv-aarch64-apple-darwin.tar.gz \
  9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5 "$work/uv.tar.gz"
download https://nodejs.org/dist/v24.23.0/node-v24.23.0-darwin-arm64.tar.gz \
  fceeebf57c1f4f18aa6aa92114e60e3a55fa8a31210fffac52a2886b24a957c6 "$work/node.tar.gz"
tar -xzf "$work/node.tar.gz" -C "$work/tools"
export PATH="$work/tools/node-v24.23.0-darwin-arm64/bin:$PATH"
tar -xzf "$work/uv.tar.gz" -C "$work/tools"
tar -xzf "$work/runtime.tar.gz" -C "$work/runtime"
uv="$work/tools/uv-aarch64-apple-darwin/uv"
python="$work/runtime/python/bin/python3.13"
"$python" - "$source_archive" "$work/source" <<'PY'
import json
import os
import sys
import tarfile
import tomllib
from pathlib import Path

source, destination = sys.argv[1:]
version = os.environ["VERSION"]
prefix = f"birdingbuddy-mcp-{version}"
with tarfile.open(source) as archive:
    if archive.pax_headers.get("comment") != os.environ["APPROVED_COMMIT"]:
        raise SystemExit("Canonical Git archive revision mismatch")
    if any(p.name.split("/")[0] != prefix or not (p.isfile() or p.isdir()) for p in archive):
        raise SystemExit("Unexpected path or member type in source archive")
    archive.extractall(destination, filter="data")
root = Path(destination) / prefix
project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
lock = tomllib.loads((root / "uv.lock").read_text())
local, = (item for item in lock["package"] if item["source"] == {"editable": "."})
if (project["name"], project["version"], local["version"]) != ("birdingbuddy-mcp", version, version):
    raise SystemExit("Project/lock release identity mismatch")
descriptor = json.loads((root / "server.json").read_text())
citation = (root / "CITATION.cff").read_text().splitlines()
if descriptor["version"] != version or f'version: "{version}"' not in citation:
    raise SystemExit("Citation or stdio Registry version mismatch")
if project["scripts"].get("birdingbuddy-stdio-demo") != "birdingbuddy_public.stdio:main":
    raise SystemExit("Expected the frozen offline Demo entry point")
PY
"$uv" export --locked --no-dev --no-emit-project --format requirements-txt \
  --directory "$work/source/birdingbuddy-mcp-$VERSION" --no-header --no-annotate \
  --output-file "$work/requirements.txt" >/dev/null
"$python" "$packaging/pin_wheels.py" "$work/requirements.txt" "$work/binary-requirements.txt"

asset="birdingbuddy-mcp-stdio-$VERSION-macos-arm64-binary.mcpb"
for target in first second; do
  "$uv" --no-cache pip install --python "$python" --target "$work/$target" \
    --index-url https://pypi.org/simple --require-hashes --only-binary :all: --no-deps \
    -r "$work/binary-requirements.txt"
  /usr/bin/python3 "$packaging/build_mcpb.py" "$source_archive" "$work/runtime.tar.gz" \
    "$work/runtime-full.tar.zst" "$work/$target" "$work/$target.mcpb" \
    --version "$VERSION" --source-sha256 "$SOURCE_SHA256"
done
cmp "$work/first.mcpb" "$work/second.mcpb"
cp "$work/first.mcpb" "$out/$asset"
cp "$packaging/package.json" "$packaging/package-lock.json" "$work/tools/"
# macOS temporary paths can go through /var; npm ci needs the physical tool directory.
(cd -P "$work/tools" && npm ci --ignore-scripts --no-audit --no-fund)
mcpb="$work/tools/node_modules/.bin/mcpb"
if [[ "$(node --version)" != v24.23.0 || "$("$mcpb" --version)" != 2.1.2 ]]; then
  echo 'The installed MCPB validator or Node version differs from the approved toolchain.' >&2
  exit 1
fi
{
  printf 'Runner: %s, %s, %s\n' "$RUNNER_ENVIRONMENT" "$RUNNER_OS" "$RUNNER_ARCH"
  sw_vers
  /usr/bin/python3 -c 'import sys,zlib; print("ZIP builder: Python", sys.version.split()[0], "zlib", zlib.ZLIB_RUNTIME_VERSION)'
  "$python" --version
  "$uv" --version
  node --version
  npm --version
  "$mcpb" --version
} > "$out/tools.txt"
"$mcpb" unpack "$out/$asset" "$work/unpacked"
"$mcpb" validate "$work/unpacked/manifest.json"
"$python" "$packaging/verify.py" "$out/$asset" "$work/unpacked" "$VERSION" "$work/argv.json" --audit \
  > "$out/wheels.json"
"$work/unpacked/server/python/bin/python3.13" -I -S -B - "$work/unpacked/server/lib" <<'PYTHON' > "$out/runtime.json"
import json
import re
import ssl
import sys

sys.path.append(sys.argv[1])
import cryptography
from cryptography.hazmat.backends.openssl.backend import backend

python_openssl = ssl.OPENSSL_VERSION.split()[:2]
if sys.version_info[:3] != (3, 13, 18) or python_openssl != ["OpenSSL", "3.5.10"]:
    raise SystemExit("Bundled interpreter or its OpenSSL version changed")
wheel_ssl = backend.openssl_version_text()
match = re.match(r"OpenSSL (\d+)\.(\d+)\.(\d+) ", wheel_ssl)
if not match or tuple(map(int, match.groups())) < (4, 1, 1):
    raise SystemExit("Bundled cryptography OpenSSL is older than the reviewed security floor")
print(json.dumps({"python": "3.13.18", "python_openssl": ssl.OPENSSL_VERSION,
                  "cryptography": cryptography.__version__, "cryptography_openssl": wheel_ssl}, sort_keys=True))
PYTHON
sandbox-exec -f "$packaging/loopback.sb" "$python" -I "$packaging/demo_probe.py" "$work/argv.json" \
  | tee "$out/demo.txt"
(
  cd "$out"
  shasum -a 256 "$asset" > SHA256SUMS
  "$python" - "$asset" <<'PY'
import hashlib
import json
import os
import sys
from pathlib import Path

identity = {
    "asset": sys.argv[1],
    "sha256": Path("SHA256SUMS").read_text().split()[0],
    "version": os.environ["VERSION"],
    "source_commit": os.environ["APPROVED_COMMIT"],
    "source_tree": os.environ["SOURCE_TREE"],
    "source_sha256": os.environ["SOURCE_SHA256"],
    "workflow_commit": os.environ["GITHUB_SHA"],
    "run_id": os.environ["GITHUB_RUN_ID"],
    "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    "evidence_sha256": {
        name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
        for name in ("SHA256SUMS", "demo.txt", "runtime.json", "tools.txt", "wheels.json")
    },
}
Path("candidate.json").write_text(json.dumps(identity, indent=2, sort_keys=True) + "\n")
PY
)
