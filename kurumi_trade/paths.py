"""Filesystem locations used across the project."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY_DIR = ROOT / "api_keys"    # secrets, never committed
DATA_DIR = ROOT / "data"       # persistent local state: caches, saved layout
ASSETS_DIR = ROOT / "assets"   # static files shipped with the code

# Live sessions; per-session dirs inside. A fixed per-user path (not $TMPDIR, which differs
# between Terminal, IDEs and other launchers) so every process finds the running session.
RUN_DIR = Path("/tmp") / f"kurumi-trade-{os.getuid()}"
CONTROL_SOCK = RUN_DIR / "control.sock"              # the running main session listens here


def session_dir():
    """Temp dir of the main session this process belongs to (set for widget processes)."""
    d = os.getenv("TT_SESSION_DIR")
    return Path(d) if d else None
