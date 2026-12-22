"""No route may disappear or start needing a login without the baseline file changing in the same PR."""
import subprocess
import sys
from pathlib import Path


def test_routes_match_the_auth_baseline():
    script = Path(__file__).resolve().parents[1] / "scripts" / "deploy" / "route_auth_report.py"
    done = subprocess.run([sys.executable, "-W", "ignore", str(script), "check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
