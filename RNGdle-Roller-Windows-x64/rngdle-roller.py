#!/home/sagank/Documents/Codex/2026-12-11/insta/work/playwright-venv/bin/python
"""Roll RNGdle in fresh private Chromium sessions and save selected tiers."""

import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from threading import Event

from playwright.sync_api import Error, Page, expect, sync_playwright

sys.dont_write_bytecode = True
from rngdle_settings import SCREENSHOTS, TIERS, WINDOWS, screenshot_tiers

SITE = "https://www.rngdle.com/"
TIER_TEXT = re.compile(r"^(?:" + "|".join(TIERS) + r")$", re.I)
GUEST_RESULT_KEY = "rngdle_guest_roll_data"


def roll(page: Page) -> tuple[str, int]:
    open_rngdle(page)
    page.get_by_role("button", name="Generate a new number", exact=True).click(
        timeout=30_000
    )
    # The guest roll is saved before the reveal starts. Reloading the same private
    # page restores that saved result with the full number and tier already shown.
    page.wait_for_function(
        "(key) => localStorage.getItem(key) !== null", arg=GUEST_RESULT_KEY, timeout=10_000
    )
    open_rngdle(page, reload=True)
    return read_result(page)


def open_rngdle(page: Page, *, reload: bool = False) -> None:
    options = {"wait_until": "domcontentloaded", "timeout": 30_000}
    response = page.reload(**options) if reload else page.goto(SITE, **options)
    if response is None or not response.ok:
        status = response.status if response else "no response"
        raise RuntimeError(f"RNGdle could not load ({status}).")


def read_result(page: Page) -> tuple[str, int]:
    # The overall roll tier is in the row with the percentile and bullet.
    tier = (
        page.locator("main div")
        .filter(has=page.locator("span.text-outline-strong", has_text=re.compile(r"^•$")))
        .locator(":scope > span.type-label")
        .filter(has_text=TIER_TEXT)
    )
    expect(tier).to_be_visible(timeout=45_000)

    digits = page.locator("main div.font-roll.tabular-nums")
    expect(digits).to_have_text(re.compile(r"^\s*\d{1,7}\s*$"), timeout=5_000)
    number = int("".join(digits.inner_text().split()))
    return tier.inner_text().strip().title(), number


def notify(tier: str, number: int) -> None:
    message = f"{number:,}. Screenshot saved to {SCREENSHOTS.name}. Still rolling."
    try:
        subprocess.run(
            ["notify-send", "--app-name=RNGdle Roller", f"RNGdle rolled {tier}!", message],
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Desktop notification unavailable ({error}). {message}", file=sys.stderr)


def save_result(page: Page, tier: str, number: int) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    path = SCREENSHOTS / f"{stamp}-{tier.lower()}-{number}.png"
    path.write_bytes(page.screenshot(animations="disabled", timeout=15_000))
    print(f"Saved {path}", flush=True)
    return path


def main(stop: Event | None = None, on_capture=None) -> None:
    if not WINDOWS:
        os.environ.setdefault(
            "PLAYWRIGHT_BROWSERS_PATH", str(Path(__file__).resolve().parents[1] / "work/browsers")
        )
    stop = stop or Event()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="msedge" if WINDOWS else "chromium", headless=True
        )
        retry_delay = 2
        try:
            for attempt in count(1):
                if stop.is_set():
                    break
                print(f"Rolling… (attempt {attempt:,})", flush=True)
                context = browser.new_context(
                    locale="en-US", viewport={"width": 1280, "height": 900}
                )
                try:
                    page = context.new_page()
                    try:
                        tier, number = roll(page)
                    except (Error, RuntimeError, AssertionError) as error:
                        if not browser.is_connected():
                            raise
                        print(f"Roll failed. Retrying in {retry_delay}s. {error}", file=sys.stderr)
                    else:
                        retry_delay = 2
                        print(f"Roll {attempt:,} — {number:,} ({tier})", flush=True)
                        if tier in screenshot_tiers():
                            save_result(page, tier, number)
                            if on_capture:
                                on_capture(tier, number)
                            else:
                                notify(tier, number)
                finally:
                    if browser.is_connected():
                        context.close()
                if stop.wait(retry_delay):
                    break
                retry_delay = min(retry_delay * 2, 60)
        finally:
            if browser.is_connected():
                browser.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nRNGdle roller stopped.")
    except (Error, RuntimeError, AssertionError, OSError) as error:
        sys.exit(f"RNGdle roller stopped: {error}")
