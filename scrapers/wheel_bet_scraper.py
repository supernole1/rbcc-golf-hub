"""
Golf Genius scraper — extracts hole-by-hole gross and net scores.
"""
import asyncio
import json
import re
from pathlib import Path

from playwright.async_api import async_playwright, BrowserContext, Page

# ── Constants ─────────────────────────────────────────────────────────────────
RESULTS_URL = "https://www.golfgenius.com/pages/11870953008684616189"
WIDGET_URL  = "https://www.golfgenius.com/leagues/11870950312887994633/widgets/tournament_results?shared=false"
GGID        = "RUMBLERS"
DATA_DIR    = Path(__file__).parent.parent / "data" / "wheel_bet"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

# JS extractor — parses the scorecard table injected by expandDetails().
# Structure (from AJAX response analysis):
#   tr.net-line[data-net-name]          ← one row per player
#     td[class*="hole"]                 ← one td per hole (18 total)
#       div.handicap-dots               ← contains ● per stroke on that hole
#       span.score_box                  ← gross score
_EXTRACT_JS = """
() => {
    const results = [];
    const rows = document.querySelectorAll('tr.net-line[data-net-name]');

    for (const row of rows) {
        const name = row.getAttribute('data-net-name');
        if (!name) continue;

        const holeCells = row.querySelectorAll('td[class*="hole"]');
        if (holeCells.length !== 18) {
            results.push({ name: name, error: 'expected 18 hole cells, got ' + holeCells.length });
            continue;
        }

        const gross_scores = [];
        const net_scores   = [];

        for (const cell of holeCells) {
            const dotsEl = cell.querySelector('.handicap-dots');
            const dots   = dotsEl ? (dotsEl.textContent.match(/●/g) || []).length : 0;

            const scoreEl = cell.querySelector('.score_box');
            const gross   = scoreEl ? parseInt(scoreEl.textContent.trim(), 10) : NaN;

            if (isNaN(gross)) {
                gross_scores.push(null);
                net_scores.push(null);
            } else {
                gross_scores.push(gross);
                net_scores.push(gross - dots);
            }
        }

        // Pull totals from the Out/In/Total/Net cells for verification
        const totalEl = row.querySelector('td.total_gross, td.total');
        const netEl   = row.querySelector('td.total_net, td.net_total, td.net');
        const total_gross = totalEl ? parseInt(totalEl.textContent.trim(), 10) : null;
        const total_net   = netEl   ? parseInt(netEl.textContent.trim(),   10) : null;

        results.push({ name, gross_scores, net_scores, total_gross, total_net });
    }
    return results;
}
"""


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _make_context(playwright) -> tuple:
    browser = await playwright.chromium.launch(headless=True)
    ctx = await browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1400, "height": 900},
    )
    await ctx.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
    )
    return browser, ctx


async def _login(page: Page):
    """Navigate to the site and log in with GGID."""
    await page.goto(RESULTS_URL, wait_until="networkidle", timeout=60_000)
    await page.wait_for_timeout(8000)

    # Click Sign In link
    for lnk in await page.locator("a").all():
        txt = (await lnk.text_content() or "").strip().lower()
        if "sign" in txt or "login" in txt:
            await lnk.click()
            break

    await page.wait_for_timeout(3000)

    # Fill GGID field
    ggid_input = page.locator(
        "input[placeholder*='GGID' i], input[name*='ggid' i], input[id*='ggid' i]"
    ).first
    await ggid_input.fill(GGID)

    # Submit
    await page.locator(
        "input[type='submit'], button[type='submit'], button:has-text('Sign In')"
    ).first.click()
    await page.wait_for_timeout(6000)
    print(f"[scraper] Logged in — now at: {page.url}")


async def _get_round_options(page: Page) -> list[dict]:
    """Load the widget and return all round options as [{label, value}]."""
    await page.goto(WIDGET_URL, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(8000)

    options = []
    for opt in await page.locator("select#round option").all():
        label = (await opt.text_content() or "").strip()
        value = (await opt.get_attribute("value") or "").strip()
        if label and value:
            options.append({"label": label, "value": value})
    return options


async def _get_net_individual_url(page: Page, round_value: str) -> str | None:
    """Select a round and return the Net Individual tournament URL."""
    await page.goto(WIDGET_URL, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(5000)

    # Select the round
    await page.select_option("select#round", value=round_value)
    await page.wait_for_timeout(5000)

    # Find "Net Individual" link
    for lnk in await page.locator("a").all():
        txt = (await lnk.text_content() or "").strip().lower()
        href = await lnk.get_attribute("href") or ""
        if "net individual" in txt and "v2tournaments" in href:
            return "https://www.golfgenius.com" + href if href.startswith("/") else href

    # Fallback: any link to v2tournaments that isn't purse or skins
    for lnk in await page.locator("a[href*='v2tournaments']").all():
        txt = (await lnk.text_content() or "").strip().lower()
        href = await lnk.get_attribute("href") or ""
        if "purse" not in txt and "skin" not in txt and "rumble" not in txt.lower():
            return "https://www.golfgenius.com" + href if href.startswith("/") else href

    return None


async def _scrape_net_individual(page: Page, url: str) -> list[dict]:
    """Navigate to the Net Individual page, expand all, extract scores."""
    await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    await page.wait_for_timeout(8000)

    # Click Expand All
    try:
        await page.get_by_text("Expand All", exact=False).first.click()
        print("[scraper] Clicked Expand All, waiting for AJAX...")
        await page.wait_for_timeout(10000)
    except Exception as e:
        print(f"[scraper] Expand All failed: {e}")

    # Extract scores via JS
    raw = await page.evaluate(_EXTRACT_JS)

    players = []
    for item in raw:
        if "error" in item:
            print(f"[scraper] Could not parse {item['name']}: {item['error']}")
            continue
        if len(item["gross_scores"]) != 18 or len(item["net_scores"]) != 18:
            print(f"[scraper] Incomplete scores for {item['name']}, skipping")
            continue
        players.append({
            "name":         item["name"],
            "gross_scores": item["gross_scores"],
            "net_scores":   item["net_scores"],
            "total_gross":  item["total_gross"],
            "total_net":    item["total_net"],
        })

    return players


# ── Public API ────────────────────────────────────────────────────────────────

async def get_available_rounds() -> list[dict]:
    """
    Return all available rounds from the Golf Genius dropdown.
    Each item: {"label": "Sat Mar 07 8:11 (...)", "value": "<round_id>"}
    """
    async with async_playwright() as pw:
        browser, ctx = await _make_context(pw)
        page = await ctx.new_page()
        await _login(page)
        rounds = await _get_round_options(page)
        await browser.close()
    return rounds


async def scrape_round(round_value: str) -> list[dict]:
    """
    Scrape hole-by-hole gross and net scores for the given round_value
    (the value attribute of the <select#round> option).

    Returns list of:
      {"name": str, "gross_scores": [int]*18, "net_scores": [int]*18,
       "total_gross": int, "total_net": int}
    Caches result to data/wheel_bet/scores_{round_value}.json.
    """
    DATA_DIR.mkdir(exist_ok=True)
    cache_file = DATA_DIR / f"scores_{round_value}.json"

    if cache_file.exists():
        print(f"[scraper] Using cached data: {cache_file}")
        with open(cache_file) as f:
            return json.load(f)

    print(f"[scraper] Scraping round {round_value!r}...")
    async with async_playwright() as pw:
        browser, ctx = await _make_context(pw)
        page = await ctx.new_page()

        await _login(page)

        net_url = await _get_net_individual_url(page, round_value)
        if not net_url:
            await browser.close()
            raise RuntimeError(f"Could not find Net Individual URL for round {round_value!r}")
        print(f"[scraper] Net Individual URL: {net_url}")

        players = await _scrape_net_individual(page, net_url)
        await browser.close()

    if not players:
        raise RuntimeError("No player data extracted — check selectors or login.")

    with open(cache_file, "w") as f:
        json.dump(players, f, indent=2)
    print(f"[scraper] Cached {len(players)} players → {cache_file}")
    return players


async def scrape_all_rounds(on_progress=None) -> list[dict]:
    """
    Fetch all available rounds from GG and scrape any not yet cached,
    reusing a single browser session (login once).
    on_progress(event_dict) is called with progress updates:
      {type: "rounds_found", total, to_scrape}
      {type: "already_cached", round, done, total}
      {type: "start",  round, done, total}
      {type: "done",   round, done, total, players}
      {type: "skip",   round, done, total, reason}
      {type: "error",  round, done, total, error}
    Returns list of all round dicts {label, value}.
    """
    DATA_DIR.mkdir(exist_ok=True)

    async with async_playwright() as pw:
        browser, ctx = await _make_context(pw)
        page = await ctx.new_page()
        await _login(page)

        rounds = await _get_round_options(page)
        to_scrape = [r for r in rounds if not (DATA_DIR / f"scores_{r['value']}.json").exists()]

        if on_progress:
            on_progress({"type": "rounds_found", "total": len(rounds), "to_scrape": len(to_scrape)})

        for i, r in enumerate(to_scrape):
            if on_progress:
                on_progress({"type": "start", "round": r["label"], "done": i, "total": len(to_scrape)})
            try:
                net_url = await _get_net_individual_url(page, r["value"])
                if not net_url:
                    if on_progress:
                        on_progress({"type": "skip", "round": r["label"], "done": i + 1,
                                     "total": len(to_scrape), "reason": "no URL found"})
                    continue

                players = await _scrape_net_individual(page, net_url)
                if players:
                    for p in players:
                        p["round_label"] = r["label"]
                    cache_file = DATA_DIR / f"scores_{r['value']}.json"
                    with open(cache_file, "w") as f:
                        json.dump(players, f, indent=2)
                    if on_progress:
                        on_progress({"type": "done", "round": r["label"], "done": i + 1,
                                     "total": len(to_scrape), "players": len(players)})
                else:
                    if on_progress:
                        on_progress({"type": "skip", "round": r["label"], "done": i + 1,
                                     "total": len(to_scrape), "reason": "no player data extracted"})
            except Exception as e:
                print(f"[scraper] Error scraping {r['label']!r}: {e}")
                if on_progress:
                    on_progress({"type": "error", "round": r["label"], "done": i + 1,
                                 "total": len(to_scrape), "error": str(e)})

        await browser.close()

    return rounds


# ── Standalone test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    async def main():
        rounds = await get_available_rounds()
        print(f"\nAvailable rounds ({len(rounds)}):")
        for i, r in enumerate(rounds[:10]):
            print(f"  [{i}] {r['label']!r}  value={r['value']!r}")

        # Scrape the most recent round
        if rounds:
            target = rounds[0]
            print(f"\nScraping: {target['label']!r}")
            players = await scrape_round(target["value"])
            print(f"\nScraped {len(players)} players:")
            for p in players[:3]:
                print(f"  {p['name']}: gross={p['gross_scores'][:9]}... total={p['total_gross']}/{p['total_net']}")

    asyncio.run(main())
