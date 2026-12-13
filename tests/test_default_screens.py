"""Every shipped screen must be one the engine can paint, with the shipped kit."""
import json
from pathlib import Path

import pytest

from app.routes.screens import validate

SCREENS = Path(__file__).resolve().parents[1] / "app" / "screens"
NAMES = sorted(p.stem for p in SCREENS.glob("*.json") if p.stem != "colors")


@pytest.mark.parametrize("name", NAMES)
def test_shipped_screen_is_paintable(name):
    kit = json.loads((SCREENS / "kit.json").read_text(encoding="utf-8"))
    screen = json.loads((SCREENS / f"{name}.json").read_text(encoding="utf-8"))
    validate(screen, name, kit["components"])
    if name == "kit":
        for key, component in kit["components"].items():
            validate({"schema": 1, "screen": key, "root": component}, key, kit["components"])
