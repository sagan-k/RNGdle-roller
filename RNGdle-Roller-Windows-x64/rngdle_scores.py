"""Read score and rarity from RNGdle screenshots."""

import json
import re
import struct
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from functools import lru_cache
from itertools import groupby

from PySide6.QtGui import QImage, QImageReader

from rngdle_settings import APP_FOLDER, TIERS

LEADERBOARD_SIZE = 100
STAMP_FORMAT = "%Y%m%dT%H%M%S.%fZ"
RARITY_TEXT = re.compile(r"^(?:Top|Bottom)\s+[<≤]?\s*\d{1,3}(?:\.\d+)?\s*%$", re.I)
SCORE_TEXT = re.compile(r"(?:0|[1-9]\d{0,2}(?:,\d{3})*)EP")
PERCENT_TEXT = re.compile(r"(?:100|\d{1,2})(?:\.\d{1,6})?%")
PNG_FIELD = "RNGdle Roll"
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"
METADATA_KEY = PNG_FIELD.encode("ascii") + b"\0"


@dataclass(frozen=True)
class RollResult:
    tier: str
    number: int
    rarity: str
    score: int
    stamp: str

    @property
    def time(self):
        return datetime.strptime(self.stamp, STAMP_FORMAT).replace(tzinfo=timezone.utc).astimezone()

    @property
    def capture_name(self):
        return f"{self.stamp}-{self.tier.lower()}-{self.number}.png"


def embed_score(image, result):
    """Insert metadata without decoding or recompressing the browser's PNG."""
    if len(image) < 45 or not image.startswith(PNG_HEADER):
        raise OSError("The browser did not return a readable PNG.")
    payload = METADATA_KEY + json.dumps(
        asdict(result), separators=(",", ":")
    ).encode("ascii")
    content = b"tEXt" + payload
    chunk = struct.pack(">I", len(payload)) + content + struct.pack(">I", zlib.crc32(content))
    # PNG signature, IHDR length/type, 13-byte IHDR data, and IHDR checksum.
    return image[:33] + chunk + image[33:]


def read_png_score(path):
    """Read the score chunk written by current versions without inflating the image."""
    try:
        with path.open("rb") as file:
            header = file.read(41)
            if len(header) != 41 or not header.startswith(PNG_HEADER) or header[37:41] != b"tEXt":
                return None
            length = int.from_bytes(header[33:37], "big")
            if not len(METADATA_KEY) < length <= 4096:
                return None
            chunk = file.read(length + 4)
            if len(chunk) != length + 4 or not chunk.startswith(METADATA_KEY):
                return None
            if zlib.crc32(b"tEXt" + chunk[:-4]) != int.from_bytes(chunk[-4:], "big"):
                return None
            file.seek(-len(PNG_END), 2)
            if file.read(len(PNG_END)) == PNG_END:
                return chunk[len(METADATA_KEY):-4]
    except OSError:
        pass
    return None


def parse_capture_score(text, capture):
    if text:
        try:
            result = RollResult(**json.loads(text))
            if (result.tier == capture.tier and result.number == capture.number
                    and result.stamp == capture.stamp and type(result.score) is int
                    and result.score >= 0 and RARITY_TEXT.fullmatch(result.rarity)):
                return result
        except (ValueError, TypeError, AttributeError):
            pass
    return None


def screenshot_score(capture):
    result = parse_capture_score(read_png_score(capture.path), capture)
    if result is not None:
        return result
    reader = QImageReader(str(capture.path), b"png")
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 16_000_000:
        return None
    image = reader.read()
    result = parse_capture_score(image.text(PNG_FIELD), capture)
    if result is not None:
        return result
    if image.width() != 1280 or image.height() != 900:
        return None
    legacy = read_legacy_score(image, capture.tier, capture.number)
    if legacy is None:
        return None
    score, rarity = legacy
    return RollResult(capture.tier, capture.number, rarity, score, capture.stamp)


@lru_cache(maxsize=1)
def glyph_templates():
    return json.loads((APP_FOLDER / "rngdle-glyphs.json").read_text(encoding="utf-8"))


def glyphs(mask):
    """Split a single line of text at empty columns and trim each glyph."""
    columns = zip(*mask)
    for marked, group in groupby(enumerate(columns), key=lambda column: any(column[1])):
        if not marked:
            continue
        run = list(group)
        start, end = run[0][0], run[-1][0] + 1
        rows = [row[start:end] for row in mask]
        ink = [index for index, row in enumerate(rows) if any(row)]
        yield start, end, tuple("".join("1" if bit else "0" for bit in row)
                                for row in rows[ink[0]:ink[-1] + 1])


@lru_cache(maxsize=4096)
def glyph_match(glyph, kind):
    """Return a letter only when its closest template is sufficiently distinct."""
    width, height = len(glyph[0]), len(glyph)
    distances = []
    for char, samples in glyph_templates()[kind].items():
        nearest = 1.0
        for sample in samples:
            sw, sh = len(sample[0]), len(sample)
            if abs(width - sw) > 2 or abs(height - sh) > 2:
                continue
            resized = (sample[y * sh // height][x * sw // width]
                       for y in range(height) for x in range(width))
            distance = sum(a != b for a, b in zip("".join(glyph), resized)) / (width * height)
            nearest = min(nearest, distance)
        distances.append((nearest, char))
    distances.sort()
    best, char = distances[0]
    if best <= 0.24 and distances[1][0] - best >= 0.025:
        return char
    return "?"


def legacy_rarity(pixels, baseline, tier):
    # The percentile sits 46 pixels above the score, to the right of the bullet.
    for mask_level in (50, 65, 35, 25, 80, 95, 105):
        mask = [[max(pixel) - min(pixel) > mask_level for pixel in row[94:218]]
                for row in pixels[baseline - 46:baseline - 35]]
        letters = list(glyphs(mask))
        # The widest gap separates the percentile word from its numeric value.
        if len(letters) < 3:
            continue
        index = max(range(1, len(letters)), key=lambda i: letters[i][0] - letters[i - 1][1])
        if letters[index][0] - letters[index - 1][1] < 2:
            continue
        value = "".join(glyph_match(shape, "rarity") for _, _, shape in letters[index:])
        if PERCENT_TEXT.fullmatch(value):
            percent = float(value[:-1])
            if (tier == "Mythic" and percent > 1) or (tier == "Anomaly" and not 1 <= percent <= 5):
                continue
            prefix = "Top" if TIERS.index(tier) >= TIERS.index("Uncommon") else "Bottom"
            return f"{prefix} {value}"
    return ""


def read_legacy_score(image, tier, number):
    """Read the score pill in the original 1280×900 roller screenshot layout."""
    if image.isNull():
        return None
    # This crop covers the centered score and the rarity line above it. Its
    # coordinates stay fixed in the original roller's desktop capture viewport.
    crop = image.copy(550, 186, 218, 142).convertToFormat(QImage.Format.Format_RGB888)
    buffer = bytes(crop.constBits())
    rows = [buffer[y * crop.bytesPerLine():y * crop.bytesPerLine() + crop.width() * 3]
            for y in range(crop.height())]
    pixels = [list(zip(row[0::3], row[1::3], row[2::3])) for row in rows]
    dark = max(pixels[0][-1]) < 130
    # Short rolls leave more space above the score. Reject the lifetime EP
    # line below the pill even if it happens to match the score format.
    expected = {4: 270, 5: 258, 6: 250, 7: 250}.get(len(str(number)))
    for mask_level in ((180, 210, 155) if dark else (90, 110, 140)):
        mask = [[max(pixel) > mask_level if dark else min(pixel) < mask_level
                 for pixel in row[:180]] for row in pixels]
        rows_with_text = (8 <= sum(row) <= 135 for row in mask[43:])
        for marked, group in groupby(enumerate(rows_with_text, start=43), key=lambda row: row[1]):
            band = list(group)
            if not marked or not 9 <= len(band) <= 13:
                continue
            baseline = band[0][0]
            if baseline < 46 or baseline > 111:
                continue
            if expected is not None and abs(baseline + 186 - expected) > 7:
                continue
            letters = list(glyphs(mask[baseline:baseline + 13]))
            if not 3 <= len(letters) <= 16:
                continue
            # The pill is horizontally centered, unlike the badge scores below.
            if abs(letters[0][0] + letters[-1][1] - 180) > 6:
                continue
            value = "".join(glyph_match(shape, "score") for _, _, shape in letters)
            if SCORE_TEXT.fullmatch(value):
                return int(value[:-2].replace(",", "")), legacy_rarity(pixels, baseline, tier)
    return None
