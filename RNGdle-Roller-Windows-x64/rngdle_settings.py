"""Paths and preferences shared by the app and roller."""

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
BROWSER_COUNTS = range(1, 7 if WINDOWS else 3)
DEFAULT_BROWSER_COUNT = 4 if WINDOWS else 2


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


def browser_count():
    count = read_settings().get("browser_count")
    return count if type(count) is int and count in BROWSER_COUNTS else DEFAULT_BROWSER_COUNT


def gpu_acceleration_enabled():
    return WINDOWS and read_settings().get("gpu_acceleration", True) is True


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
