"""The local Mythic ledger, independent of screenshot retention."""

import sqlite3
from contextlib import closing
from datetime import datetime

from rngdle_scores import PNG_END, PNG_HEADER, STAMP_FORMAT
from rngdle_settings import DATA

LIFETIME_DB = DATA / "rngdle-lifetime.sqlite3"
LEGACY_DB = DATA / "rngdle-scores.sqlite3"


def record_mythics(rolls=()):
    """Record unique (UTC stamp, roll number) keys and return the lifetime count."""
    DATA.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(LIFETIME_DB, timeout=3)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS mythics (
                stamp TEXT NOT NULL,
                number INTEGER NOT NULL,
                PRIMARY KEY (stamp, number)
            ) WITHOUT ROWID
        """)
        db.executemany("INSERT OR IGNORE INTO mythics (stamp, number) VALUES (?, ?)", rolls)
        return db.execute("SELECT COUNT(*) FROM mythics").fetchone()[0]


def legacy_mythics():
    if not LEGACY_DB.is_file():
        return []
    try:
        with closing(sqlite3.connect(f"{LEGACY_DB.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            records = db.execute("SELECT stamp, number FROM rolls WHERE tier = 'Mythic'").fetchall()
    except sqlite3.Error:
        return []
    result = []
    for stamp, number in records:
        if not isinstance(stamp, str) or type(number) is not int or not 0 <= number <= 9_999_999:
            continue
        try:
            datetime.strptime(stamp, STAMP_FORMAT)
        except ValueError:
            continue
        result.append((stamp, number))
    return result


def valid_capture(path):
    """Check the header and IEND marker without decoding the screenshot."""
    try:
        with path.open("rb") as image:
            if image.read(len(PNG_HEADER)) != PNG_HEADER:
                return False
            image.seek(-len(PNG_END), 2)
            return image.read() == PNG_END
    except OSError:
        return False
