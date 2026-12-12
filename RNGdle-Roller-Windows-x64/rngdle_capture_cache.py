"""Rebuildable JSON index for screenshot scores and rarity."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from rngdle_scores import RARITY_TEXT, RollResult
from rngdle_settings import DATA

INDEX = DATA / "rngdle-capture-index.json"
VERSION = 1


class CaptureCache:
    def __init__(self):
        self.entries = {}
        try:
            data = json.loads(INDEX.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version") == VERSION:
                images = data.get("images")
                if isinstance(images, dict):
                    self.entries = images
        except (OSError, ValueError):
            pass
        self.dirty = False

    def get(self, capture, fingerprint):
        row = self.entries.get(capture.path.name)
        if not isinstance(row, list) or len(row) != 5 or row[:3] != list(fingerprint):
            raise KeyError(capture.path)
        score, rarity = row[3:]
        if score is None and rarity is None:
            return None
        if (type(score) is not int or score < 0 or not isinstance(rarity, str)
                or (rarity and not RARITY_TEXT.fullmatch(rarity))):
            raise KeyError(capture.path)
        return RollResult(capture.tier, capture.number, rarity, score, capture.stamp)

    def put(self, capture, fingerprint, result):
        score = result.score if result is not None else None
        rarity = result.rarity if result is not None else None
        self.entries[capture.path.name] = [*fingerprint, score, rarity]
        self.dirty = True

    def retain(self, paths):
        filenames = {path.name for path in paths}
        if self.entries.keys() - filenames:
            self.entries = {name: value for name, value in self.entries.items() if name in filenames}
            self.dirty = True

    def flush(self):
        if not self.dirty:
            return
        DATA.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=DATA, prefix=".rngdle-index-", delete=False
        ) as temporary:
            path = Path(temporary.name)
            try:
                json.dump({"version": VERSION, "images": self.entries}, temporary, separators=(",", ":"))
                temporary.close()
                path.replace(INDEX)
            finally:
                path.unlink(missing_ok=True)
        self.dirty = False
