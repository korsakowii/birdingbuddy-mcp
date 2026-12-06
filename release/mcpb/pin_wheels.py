"""Apply the Binary MCPB's sole bundled dependency security update."""

import re
import sys
from pathlib import Path

PATCHED_WHEEL = (
    "cryptography==51.0.1 "
    "--hash=sha256:bd30acaa76c9f3a0037cb2a9250558bf207b98b9fc97dc1322654986f8a789c2"
)

source, output = map(Path, sys.argv[1:])
requirements, changes = re.subn(
    r"(?m)^cryptography==50\.0\.1 \\\n(?:[ \t]+--hash=sha256:[a-f0-9]{64}(?: \\)?\n)+",
    PATCHED_WHEEL + "\n",
    source.read_text(),
)
if changes > 1 or (changes == 0 and re.search(r"(?m)^cryptography==50\.0\.1\b", requirements)):
    raise ValueError("Cannot apply the reviewed cryptography 50.0.1 wheel override")
output.write_text(requirements)
