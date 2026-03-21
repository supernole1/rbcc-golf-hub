"""
RBCC Player Money Standings Scraper
Scrapes purse/money data from the GolfGenius RUMBLERS league.
Port of GolfGeniusPlayerAnalysis/scraper/scrape_players.R to Python/Playwright.
"""
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from playwright.async_api import async_playwright, Page

LEAGUE_URL     = "https://www.golfgenius.com/ggid/RUMBLERS"
GGID           = "RUMBLERS"
PURSE_PER_ROUND = 15
DATA_FILE = Path(__file__).parent.parent / "data" / "player_standings" / "standings.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

_DETAIL_DATES_JS = """
() => {
    const tables = document.querySelectorAll('table');
    for (const t of tables) {
        const headers = t.querySelectorAll('th');
        let roundCol = -1;
        for (let h = 0; h < headers.length; h++) {
            if (headers[h].textContent.trim().match(/^round$/i)) { roundCol = h; break; }
        }
        if (roundCol >= 0) {
            const rows = t.querySelectorAll('tbody tr');
            const dates = [];
            for (const row of rows) {
                const cells = row.querySelectorAll('td');
                if (cells[roundCol]) {
                    const d = cells[roundCol].textContent.trim();
                    if (d) dates.push(d);
                }
            }
            if (dates.length > 0) return JSON.stringify(dates);
        }
    }
    return '[]';
}
"""

_PLAYER_LINKS_JS = """
() => {
    const links = document.querySelectorAll('table a[href*="member_info"]');
    const players = [];
    for (const a of links) {
        const name = a.textContent.trim();
        if (name) players.push({name: name, url: a.href});
    }
    return JSON.stringify(players);
}
"""


async def _scrape_one_player(page: Page, url: str, retries: int = 3, wait_ms: int = 3000) -> dict:
    """Visit a player detail page and return {money, rounds_played, last_played} or {error: True}."""
    for attempt in range(retries):
        try:
            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(wait_ms)

            text: str = await page.evaluate("() => document.body.innerText")

            # Detect rate limit
            if re.search(r'retry|forbidden', text, re.IGNORECASE) and "Purse:" not in text:
                if attempt < retries - 1:
                    await page.wait_for_timeout(10_000)
                    continue
                return {"error": True}

            purse_m = re.search(r'Purse:\s*\$([\d,]+\.?\d*)', text)
            money = float(purse_m.group(1).replace(",", "")) if purse_m else 0.0

            rounds_m = re.search(r'Rounds\s*Played:\s*(\d+)', text)
            rounds = int(rounds_m.group(1)) if rounds_m else 0

            # Click Detail tab → get last played date
            last_played = ""
            try:
                await page.evaluate("""
                    () => {
                        for (const a of document.querySelectorAll('a')) {
                            if (a.textContent.trim().match(/^detail$/i)) { a.click(); return; }
                        }
                    }
                """)
                await page.wait_for_timeout(1500)
                dates_json: str = await page.evaluate(_DETAIL_DATES_JS)
                dates = json.loads(dates_json)
                if dates:
                    last_played = dates[0]  # most recent first
            except Exception:
                pass

            return {"error": False, "money": money, "rounds_played": rounds, "last_played": last_played}

        except Exception:
            if attempt < retries - 1:
                await page.wait_for_timeout(5_000)
                continue
            return {"error": True}

    return {"error": True}


async def scrape_player_standings(on_progress: Callable[[dict], None] | None = None) -> list[dict]:
    """
    Scrape all player money standings from GolfGenius RUMBLERS league.
    Saves result to DATA_FILE and returns the players list.
    Calls on_progress({type, message, ...}) throughout.
    """
    def emit(event: dict) -> None:
        if on_progress:
            on_progress(event)

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(user_agent=USER_AGENT)
        page = await context.new_page()
        await page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        # ── Step 1: navigate to RUMBLERS, then to Player Statistics ──────────
        emit({"type": "status", "message": "Navigating to RUMBLERS league..."})
        await page.goto(LEAGUE_URL, wait_until="domcontentloaded")
        await page.wait_for_timeout(8_000)

        emit({"type": "status", "message": "Clicking Player Statistics..."})
        clicked = await page.evaluate("""
            () => {
                for (const a of document.querySelectorAll('a')) {
                    if (a.textContent.trim().match(/player\\s*stat/i)) { a.click(); return true; }
                }
                return false;
            }
        """)
        if not clicked:
            raise RuntimeError("Could not find 'Player Statistics' link on the page")
        await page.wait_for_timeout(5_000)

        # ── Step 2: get inside the iframe ────────────────────────────────────
        emit({"type": "status", "message": "Loading player list..."})
        iframe_src: str = await page.evaluate("""
            () => {
                const f = document.querySelector('iframe.page-iframe') || document.querySelector('iframe');
                return f ? f.src : '';
            }
        """)
        if iframe_src:
            await page.goto(iframe_src, wait_until="domcontentloaded")
            await page.wait_for_timeout(5_000)

        # ── Step 3: extract player links ─────────────────────────────────────
        raw: list[dict] = json.loads(await page.evaluate(_PLAYER_LINKS_JS))
        if not raw:
            raise RuntimeError("No player links found — page may not have loaded correctly")

        total = len(raw)
        emit({"type": "status", "message": f"Found {total} players. Scraping details…", "total": total})

        # ── Step 4: scrape each player ───────────────────────────────────────
        results: list[dict] = []
        failed: list[dict] = []

        for i, p in enumerate(raw):
            emit({
                "type": "player",
                "message": f"({i + 1}/{total}) {p['name']}",
                "current": i + 1,
                "total": total,
            })
            info = await _scrape_one_player(page, p["url"])
            if info.get("error"):
                failed.append(p)
            else:
                rounds = info["rounds_played"]
                money  = info["money"]
                results.append({
                    "name":          p["name"],
                    "money":         money,
                    "money_display": f"${money:,.2f}",
                    "rounds_played": rounds,
                    "purse_entered": rounds * PURSE_PER_ROUND,
                    "purse_display": f"${rounds * PURSE_PER_ROUND:,.2f}",
                    "last_played":   info["last_played"],
                })

        # ── Step 5: retry failed players ─────────────────────────────────────
        if failed:
            emit({"type": "status", "message": f"Retrying {len(failed)} rate-limited players…"})
            await page.wait_for_timeout(10_000)
            still_failed = []
            for p in failed:
                emit({"type": "status", "message": f"Retry: {p['name']}"})
                info = await _scrape_one_player(page, p["url"], retries=3, wait_ms=5_000)
                if info.get("error"):
                    still_failed.append(p["name"])
                else:
                    rounds = info["rounds_played"]
                    money  = info["money"]
                    results.append({
                        "name":          p["name"],
                        "money":         money,
                        "money_display": f"${money:,.2f}",
                        "rounds_played": rounds,
                        "purse_entered": rounds * PURSE_PER_ROUND,
                        "purse_display": f"${rounds * PURSE_PER_ROUND:,.2f}",
                        "last_played":   info["last_played"],
                    })
            if still_failed:
                emit({"type": "warning", "message": f"Could not scrape: {', '.join(still_failed)}"})

        await browser.close()

    if not results:
        raise RuntimeError("No player data was scraped")

    results.sort(key=lambda p: p["money"], reverse=True)

    data = {
        "ggid":          GGID,
        "league_name":   "RBCC Rumblers",
        "scraped_at":    datetime.now(timezone.utc).isoformat(),
        "player_count":  len(results),
        "purse_per_round": PURSE_PER_ROUND,
        "players":       results,
    }
    DATA_FILE.write_text(json.dumps(data, indent=2))
    emit({"type": "complete", "message": f"Done! {len(results)} players scraped.", "count": len(results)})
    return results
