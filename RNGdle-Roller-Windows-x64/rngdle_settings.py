"""Paths and screenshot preferences shared by the app and roller."""

import json
import os
import tempfile
from pathlib import Path

APP_FOLDER = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"
DEFAULT_DATA = (
    Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RNGdle Roller"
    if WINDOWS else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    / "rngdle-roller"
)
DATA = Path(os.environ.get("RNGDLE_DATA_DIR") or DEFAULT_DATA).expanduser().resolve()
SCREENSHOTS = DATA / "rngdle-screenshots"
SETTINGS = DATA / "rngdle-parameters.json"
TIERS = ("Trash", "Common", "Uncommon", "Rare", "Epic", "Anomaly", "Mythic")
DEFAULT_TIERS = frozenset({"Anomaly", "Mythic"})


def read_settings():
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        if isinstance(settings, dict):
            return settings
    except (OSError, ValueError):
        pass
    return {}


def screenshot_tiers():
    selected = read_settings().get("screenshot_tiers")
    if isinstance(selected, list) and all(isinstance(value, str) for value in selected):
        return frozenset(tier for tier in TIERS if tier in selected)
    return DEFAULT_TIERS


def save_screenshot_tiers(selected):
    selected = set(selected)
    save_settings(screenshot_tiers=[tier for tier in TIERS if tier in selected])


def save_settings(**changes):
    DATA.mkdir(parents=True, exist_ok=True)
    settings = read_settings()
    settings.update(changes)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=DATA, prefix=".rngdle-", delete=False
    ) as temporary:
        path = Path(temporary.name)
        try:
            json.dump(settings, temporary)
            temporary.close()
            path.replace(SETTINGS)
        finally:
            path.unlink(missing_ok=True)
