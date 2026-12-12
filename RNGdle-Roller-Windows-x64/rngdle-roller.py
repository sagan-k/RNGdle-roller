#!/usr/bin/env python3
"""Roll RNGdle in private Chromium contexts and save selected tiers."""

import asyncio
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

from playwright.async_api import Browser, BrowserContext, Error, Page, async_playwright

sys.dont_write_bytecode = True
from rngdle_asset_cache import AssetCache
from rngdle_lifetime import record_mythics
from rngdle_scores import RARITY_TEXT, STAMP_FORMAT, RollResult, embed_score
from rngdle_settings import SCREENSHOTS, TIERS, WINDOWS, screenshot_tiers

ORIGIN = "https://www.rngdle.com"
SITE = f"{ORIGIN}/"
TIER_TEXT = re.compile(r"^(?:" + "|".join(TIERS) + r")$", re.I)
GUEST_RESULT_KEY = "rngdle_guest_roll_data"


WARM_PAGES = 3
CAPTURE_SLOTS = 2
GENERATE_LABEL = "Generate a new number"

RESULT_READER = r"""([key, tiers, rarities, visible]) => {
    let roll;
    try {
        roll = JSON.parse(localStorage.getItem(key));
    } catch {
        return false;
    }
    if (!Number.isInteger(roll?.number) || roll.number < 0 || roll.number > 9999999) return false;
    if (visible) {
        const digits = document.querySelector('main div.font-roll.tabular-nums');
        const number = digits?.textContent.replace(/\s/g, '') ?? '';
        if (!/^\d{1,7}$/.test(number) || roll.number !== Number(number)) return false;
    }
    const tierPattern = new RegExp(tiers, 'i');
    const rarityPattern = new RegExp(rarities, 'i');
    for (const label of document.querySelectorAll('main span.type-label')) {
        const bullet = label.nextElementSibling;
        const rarity = bullet?.nextElementSibling;
        const tierText = label.textContent.trim();
        const rarityText = rarity?.textContent.trim().replace(/\s+/g, ' ') ?? '';
        if (tierPattern.test(tierText) && bullet?.matches('span.text-outline-strong')
            && bullet.textContent.trim() === '•' && rarity?.matches('span.type-ui')
            && rarityPattern.test(rarityText) && (!visible ||
                (label.getClientRects().length && getComputedStyle(label).visibility === 'visible'))) {
            return { tier: tierText, number: roll.number, rarity: rarityText, score: roll.totalScore };
        }
    }
    return false;
}"""

EARLY_RESULT = """
([key, tiers, rarities, timeout]) => new Promise(resolve => {
    const read = ({reader});
    const finish = result => {
        observer.disconnect();
        clearTimeout(timer);
        resolve(result || null);
    };
    const check = () => {
        const result = read([key, tiers, rarities, false]);
        if (result) finish(result);
    };
    const observer = new MutationObserver(check);
    observer.observe(document.documentElement, { childList: true, subtree: true, characterData: true });
    const timer = setTimeout(() => finish(read([key, tiers, rarities, false])), timeout);
    check();
})
""".replace("{reader}", RESULT_READER)


async def roll(page: Page, *, try_early: bool = True) -> tuple[RollResult, bool]:
    button = page.get_by_role("button", name=GENERATE_LABEL, exact=True)
    # A ready native button accepts keyboard activation without waiting for stable pointer geometry.
    if await button.evaluate(
        """element => element instanceof HTMLButtonElement && !element.disabled
            && !element.matches(':disabled') && !element.closest('[inert], [aria-disabled=true]')
            && element.getClientRects().length > 0 && getComputedStyle(element).visibility === 'visible'""",
        timeout=30_000,
    ):
        await button.press("Enter", timeout=30_000)
    else:
        await button.click(timeout=30_000)
    if try_early:
        # Observe the result as soon as the site renders it, without waiting
        # for a reveal frame or transferring an intermediate JS handle.
        early = await page.evaluate(EARLY_RESULT, [GUEST_RESULT_KEY, TIER_TEXT.pattern, RARITY_TEXT.pattern, 1_500])
        if early is not None:
            return result_from_data(early), False
    await page.wait_for_function(
        "(key) => localStorage.getItem(key) !== null", arg=GUEST_RESULT_KEY, timeout=10_000
    )
    await open_rngdle(page, reload=True)
    return await read_revealed_result(page), True


async def open_rngdle(page: Page, *, reload: bool = False) -> None:
    # The restored result has its own readiness check once the response commits.
    if reload:
        response = await page.reload(wait_until="commit", timeout=30_000)
    else:
        response = await page.goto(SITE, wait_until="domcontentloaded", timeout=30_000)
    if response is None or not response.ok:
        status = response.status if response else "no response"
        raise RuntimeError(f"RNGdle could not load ({status}).")


def result_from_data(result) -> RollResult:
    if type(result.get("score")) is not int or result["score"] < 0:
        raise RuntimeError("RNGdle did not return a valid EP score for this roll.")
    return RollResult(result["tier"].title(), result["number"], result["rarity"], result["score"],
                      datetime.now(timezone.utc).strftime(STAMP_FORMAT))


async def read_revealed_result(page: Page) -> RollResult:
    handle = await page.wait_for_function(
        RESULT_READER, arg=[GUEST_RESULT_KEY, TIER_TEXT.pattern, RARITY_TEXT.pattern, True], timeout=45_000
    )
    return result_from_data(await handle.json_value())


def notify(result: RollResult) -> None:
    message = f"{result.number:,} · {result.score:,} EP. Screenshot saved to {SCREENSHOTS.name}."
    try:
        subprocess.run(
            ["notify-send", "--app-name=RNGdle Roller", f"RNGdle rolled {result.tier}!", message],
            check=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Desktop notification unavailable ({error}). {message}", file=sys.stderr)


def write_capture(png: bytes, result: RollResult) -> Path:
    path = SCREENSHOTS / result.capture_name
    image = embed_score(png, result)
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_bytes(image)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Saved {path}", flush=True)
    return path


async def close_context(browser: Browser, context: BrowserContext):
    if browser.is_connected():
        try:
            await context.close()
        except Error:
            if browser.is_connected():
                raise


async def prepare_page(page: Page) -> None:
    await open_rngdle(page)
    await page.get_by_role("button", name=GENERATE_LABEL, exact=True).wait_for(state="visible", timeout=30_000)


async def warm_page(browser: Browser, fallback_cache: AssetCache | None = None) -> tuple[BrowserContext, Page, bool]:
    creation = asyncio.create_task(browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900}))
    try:
        context = await asyncio.shield(creation)
    except asyncio.CancelledError:
        await close_context(browser, await creation)
        raise
    try:
        if fallback_cache is not None:
            await fallback_cache.attach(context)
        page = await context.new_page()
        await prepare_page(page)
        return context, page, fallback_cache is None
    except BaseException:
        await close_context(browser, context)
        raise


async def reset_game_page(context: BrowserContext, old_page: Page) -> Page:
    # Closing the tab drops its session storage and stops its scripts before the reset.
    await old_page.close()
    page = await context.new_page()
    session = await context.new_cdp_session(page)
    try:
        await session.send("Storage.clearDataForOrigin", {"origin": ORIGIN, "storageTypes": "all"})
        await context.clear_cookies()
    finally:
        await session.detach()
    return page


async def recycle_page(browser, context, old_page, assets):
    reused = False
    try:
        same_site = all(frame.url == "about:blank" or frame.url.startswith(SITE) for frame in old_page.frames)
        if same_site and len(context.pages) == 1:
            try:
                page = await asyncio.wait_for(reset_game_page(context, old_page), timeout=5)
            except (Error, TimeoutError):
                page = None
            if page is not None:
                await prepare_page(page)
                reused = await page.evaluate("key => localStorage.getItem(key) === null", GUEST_RESULT_KEY)
                if reused:
                    return context, page, True
    finally:
        if not reused:
            await close_context(browser, context)
    # Restore the isolated-session path if Chromium cannot reset this context safely.
    return await warm_page(browser, assets)


async def discard_warm_pages(browser: Browser, pending):
    tasks = dict(pending)
    pending.clear()
    for task in tasks:
        task.cancel()
    completed = await asyncio.gather(*tasks, return_exceptions=True)
    for task, value in zip(tasks, completed):
        context = value[0] if isinstance(value, tuple) else tasks[task]
        if context is not None:
            await close_context(browser, context)


async def save_capture(browser, context, page, result, restored, on_capture, on_capture_error):
    try:
        if not restored:
            await open_rngdle(page, reload=True)
            revealed = await read_revealed_result(page)
            if (revealed.number, revealed.score, revealed.tier, revealed.rarity) != (
                result.number, result.score, result.tier, result.rarity
            ):
                raise RuntimeError("The revealed roll did not match the captured result.")
        png = await page.screenshot(animations="disabled", timeout=15_000)
        await asyncio.to_thread(write_capture, png, result)
    except (OSError, Error, RuntimeError) as error:
        if on_capture_error:
            on_capture_error(str(error))
        else:
            print(f"Could not save screenshot. {error}", file=sys.stderr)
    else:
        if on_capture:
            on_capture(result)
        else:
            await asyncio.to_thread(notify, result)
    finally:
        await close_context(browser, context)


async def wait_for_stop(stop: Event):
    while not stop.is_set():
        await asyncio.sleep(0.04)


async def roll_until_stop(page, early, stopping):
    active = asyncio.create_task(roll(page, try_early=early))
    try:
        done, _ = await asyncio.wait((active, stopping), return_when=asyncio.FIRST_COMPLETED)
        return active.result() if active in done else None
    finally:
        if not active.done():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)


async def run_browser(browser, stop, on_capture, on_roll, on_retry, on_ready,
                      on_capture_error, on_lifetime, on_lifetime_error):
    assets = AssetCache()
    ahead = {}
    captures = set()
    retiring = None
    stopping = asyncio.create_task(wait_for_stop(stop))
    retry_delay = 2
    early_misses = 0
    try:
        if on_ready and not stop.is_set():
            on_ready()
        while not stop.is_set():
            if not ahead:
                ahead[asyncio.create_task(warm_page(browser))] = None
            done, _ = await asyncio.wait((*ahead, stopping), return_when=asyncio.FIRST_COMPLETED)
            if stopping in done:
                break
            next_page = next(task for task in ahead if task in done)
            del ahead[next_page]
            context = None
            delay = 0
            try:
                context, page, reusable = next_page.result()
                if stop.is_set():
                    break
                target = WARM_PAGES - 1 if reusable else WARM_PAGES
                while len(ahead) < target:
                    ahead[asyncio.create_task(warm_page(browser))] = None
                completed = await roll_until_stop(page, early_misses < 2, stopping)
                if completed is None:
                    break
                result, restored = completed
                early_misses = early_misses + 1 if restored else 0
            except (Error, RuntimeError, AssertionError) as error:
                if not browser.is_connected():
                    raise
                delay = retry_delay
                retry_delay = min(retry_delay * 2, 60)
                if on_retry and not stop.is_set():
                    on_retry(delay, str(error))
                elif not on_retry:
                    print(f"Roll failed. Retrying in {delay}s. {error}", file=sys.stderr)
            else:
                retry_delay = 2
                if result.tier == "Mythic":
                    try:
                        total = await asyncio.to_thread(record_mythics, [(result.stamp, result.number)])
                    except (OSError, sqlite3.Error) as error:
                        message = f"Could not update lifetime Mythics.\n{error}"
                        if on_lifetime_error:
                            on_lifetime_error(message)
                        else:
                            print(message, file=sys.stderr)
                    else:
                        if on_lifetime:
                            on_lifetime(total)
                if on_roll:
                    on_roll(result)
                else:
                    print(f"Rolled {result.number:,} ({result.tier}, {result.rarity}) "
                          f"· {result.score:,} EP", flush=True)

                if result.tier in screenshot_tiers():
                    finished = {task for task in captures if task.done()}
                    if len(captures) == CAPTURE_SLOTS and not finished:
                        finished, _ = await asyncio.wait(captures, return_when=asyncio.FIRST_COMPLETED)
                    captures.difference_update(finished)
                    for task in finished:
                        task.result()
                    captures.add(asyncio.create_task(
                        save_capture(browser, context, page, result, restored, on_capture, on_capture_error)
                    ))
                    context = None
                elif reusable and not stop.is_set():
                    ahead[asyncio.create_task(recycle_page(browser, context, page, assets))] = context
                    context = None
                else:
                    if retiring is not None:
                        await retiring
                    retiring = asyncio.create_task(close_context(browser, context))
                    context = None
                if len(ahead) < WARM_PAGES and not stop.is_set():
                    ahead[asyncio.create_task(warm_page(browser))] = None
            finally:
                if context is not None:
                    await close_context(browser, context)
            if delay:
                await discard_warm_pages(browser, ahead)
                await asyncio.wait((stopping,), timeout=delay)
    finally:
        stopping.cancel()
        try:
            await discard_warm_pages(browser, ahead)
        finally:
            await asyncio.gather(stopping, return_exceptions=True)
            cleanup = captures if retiring is None else captures | {retiring}
            if cleanup:
                await asyncio.wait(cleanup)
                for task in cleanup:
                    task.result()


async def run_roller(stop, on_capture, on_roll, on_retry, on_ready,
                     on_capture_error, on_lifetime, on_lifetime_error):
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(
                channel="msedge" if WINDOWS else "chromium", headless=True
            )
        except Error as error:
            setup = ("Install or repair Microsoft Edge." if WINDOWS else
                     "Run `python -m playwright install chromium` using the app's Python.")
            raise RuntimeError(f"Could not start the browser. {setup}\n{error}") from error
        try:
            await run_browser(browser, stop, on_capture, on_roll, on_retry, on_ready,
                              on_capture_error, on_lifetime, on_lifetime_error)
        finally:
            if browser.is_connected():
                await browser.close()


def main(stop: Event | None = None, on_capture=None, *, on_roll=None, on_retry=None,
         on_ready=None, on_capture_error=None, on_lifetime=None, on_lifetime_error=None) -> None:
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    asyncio.run(run_roller(stop or Event(), on_capture, on_roll, on_retry, on_ready,
                           on_capture_error, on_lifetime, on_lifetime_error))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nRNGdle roller stopped.")
    except (Error, RuntimeError, AssertionError, OSError) as error:
        sys.exit(f"RNGdle roller stopped: {error}")
