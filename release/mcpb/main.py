"""Launch an unchanged Client entry point from the bundled Python environment."""

import sys
from pathlib import Path

if sys.argv[1:] not in (["demo"], ["live"]):
    raise SystemExit("Choose demo or live in the extension's Mode setting.")

server_dir = Path(__file__).resolve().parent
sys.path.extend([str(server_dir / "client"), str(server_dir / "lib")])

if sys.argv[1] == "demo":
    from birdingbuddy_public.stdio import main
else:
    from birdingbuddy_public.live import main

main()
