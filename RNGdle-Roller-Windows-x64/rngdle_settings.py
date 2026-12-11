"""Paths and screenshot preferences shared by the app and roller."""

import json
import os
import tempfile
from pathlib import Path

APP_FOLDER = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
DATA = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RNGdle Roller"
    if WINDOWS else APP_FOLDER
)
SCREENSHOTS = DATA / "rngdle-screenshots"
SETTINGS = DATA / "rngdle-parameters.json"
TIERS = ("Trash", "Common", "Uncommon", "Rare", "Epic", "Anomaly", "Mythic")
DEFAULT_TIERS = frozenset({"Anomaly", "Mythic"})


def screenshot_tiers():
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        selected = settings.get("screenshot_tiers") if isinstance(settings, dict) else None
        if isinstance(selected, list) and all(isinstance(value, str) for value in selected):
            return frozenset(tier for tier in TIERS if tier in selected)
    except (OSError, ValueError):
        pass
    return DEFAULT_TIERS


def save_screenshot_tiers(selected):
    DATA.mkdir(parents=True, exist_ok=True)
    selected = set(selected)
    tiers = [tier for tier in TIERS if tier in selected]
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=DATA, prefix=".rngdle-", delete=False
    ) as temporary:
        path = Path(temporary.name)
        try:
            json.dump({"screenshot_tiers": tiers}, temporary)
            temporary.close()
            path.replace(SETTINGS)
        finally:
            path.unlink(missing_ok=True)
