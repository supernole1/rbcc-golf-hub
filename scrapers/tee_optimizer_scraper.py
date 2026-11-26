"""
RBCC Tee Sheet Optimizer Scraper
Navigates GolfGenius RUMBLERS → Tee Sheets dropdown:

  Phase 1 — hover "Tee Sheets" → click "Tee Sheets"
    The page shows a 4-col × N-row table; each cell = one player handle.

  Phase 2 — hover "Tee Sheets" → click "Players"
    Table has two columns: Handle | H.I.
    We extract ALL player HIs in a single table pass — no per-player clicking.

  The two datasets are joined by handle name and saved to DATA_FILE.
"""
import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from playwright.async_api import async_playwright, Page

LEAGUE_URL = "https://www.golfgenius.com/ggid/RUMBLERS"
DATA_FILE = Path(__file__).parent.parent / "data" / "tee_optimizer" / "tee_sheet.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

# ── JS: follow iframe if present ──────────────────────────────────────────────

_IFRAME_SRC_JS = """
() => {
    const f = document.querySelector('iframe.page-iframe') || document.querySelector('iframe');
    return f ? f.src : '';
}
"""

# ── JS: read round label ──────────────────────────────────────────────────────

_ROUND_LABEL_JS = """
() => {
    for (const sel of ['h1','h2','h3','h4','.round-title','.tee-sheet-title',
                        'option[selected]','.selected-round']) {
        const el = document.querySelector(sel);
        if (el) {
            const t = (el.innerText || el.textContent || '').trim();
            if (t && t.length > 3 && t.length < 120) return t;
        }
    }
    return document.title || '';
}
"""

# ── JS: extract tee sheet player names from the 4-column table ───────────────
# Each row = one foursome. Cells may be plain text or <a> links.
# A time-like first cell (e.g. "8:00") is treated as the tee time for that row.

_TEE_SHEET_TABLE_JS = """
() => {
    const TIME_RE = /^\\d{1,2}:\\d{2}/;
    const results = [];
    const seen = new Set();

    function add(name, url, teeTime) {
        const n = name.trim();
        if (!n || n.length < 2 || seen.has(n)) return;
        seen.add(n);
        results.push({ name: n, url: url || '', tee_time: teeTime || '' });
    }

    for (const table of document.querySelectorAll('table')) {
        const rows = Array.from(table.querySelectorAll('tr'));
        let hits = 0;
        const rowData = [];

        for (const row of rows) {
            const cells = Array.from(row.querySelectorAll('td'));
            if (cells.length < 2) continue;

            const firstText = cells[0].innerText.trim();
            const teeTime   = TIME_RE.test(firstText) ? firstText : '';
            const scanCells = teeTime ? cells.slice(1) : cells;

            const rp = [];
            for (const cell of scanCells) {
                const a    = cell.querySelector('a');
                const name = (a ? a.innerText : cell.innerText).trim();
                const url  = a ? a.href : '';
                if (name && name.length >= 2 && name.length <= 60 && !TIME_RE.test(name)) {
                    rp.push({ name, url, tee_time: teeTime });
                }
            }
            if (rp.length >= 2) { rowData.push(rp); hits += rp.length; }
        }

        if (hits >= 4) {
            for (const rp of rowData)
                for (const p of rp) add(p.name, p.url, p.tee_time);
            if (results.length >= 4) break;
        }
    }

    // Fallback: member links anywhere on the page
    if (!results.length) {
        for (const a of document.querySelectorAll('a[href*="member_info"],a[href*="member"]')) {
            add(a.innerText, a.href, '');
        }
    }

    return JSON.stringify(results);
}
"""

# ── JS: extract player handles + HI from the Players listing table ────────────
# Table structure (confirmed):
#   <th>Handle</th>  <th>H.I.⛳</th>
#   <td><a href="...">Name</a></td>  <td class="text-center">12.8</td>

_PLAYERS_WITH_HI_JS = """
() => {
    const results = [];
    const seen = new Set();

    for (const row of document.querySelectorAll('tr[role="row"]')) {
        const cells = row.querySelectorAll('td');
        if (cells.length < 2) continue;

        const a    = cells[0].querySelector('a');
        const name = (a ? a.innerText : cells[0].innerText).trim();
        const url  = a ? a.href : '';
        if (!name || name.length < 2 || seen.has(name)) continue;

        // Second cell is the H.I. value.
        // GolfGenius displays plus-handicap players with a leading "+", e.g. "+1.5".
        // In WHS convention "+1.5" means 1.5 strokes BETTER than scratch — mathematically
        // this is -1.5 when sorting (lower = better player).  We store it as negative so
        // the snake-draft sort works correctly.
        const hiText  = cells[1].innerText.trim();
        const isPlus  = hiText.startsWith('+');
        const hiNum   = parseFloat(hiText);          // parseFloat handles leading + fine
        const hi      = isNaN(hiNum) ? null : (isPlus ? -hiNum : hiNum);

        seen.add(name);
        results.push({ name, url, handicap_index: hi });
    }
    return JSON.stringify(results);
}
"""

# ── Navigation helper ─────────────────────────────────────────────────────────

async def _hover_and_click_submenu(page: Page, parent_pattern: str, child_pattern: str) -> bool:
    """
    Hover over the nav item matching parent_pattern to reveal the dropdown,
    then click the sub-item matching child_pattern.
    """
    # Dispatch hover events via JS
    await page.evaluate(f"""
        () => {{
            const pat = /{parent_pattern}/i;
            for (const el of document.querySelectorAll('a,li,[class*="nav"],[class*="menu"]')) {{
                if (pat.test(el.textContent.trim()) && el.textContent.trim().length < 40) {{
                    el.dispatchEvent(new MouseEvent('mouseover',  {{bubbles: true}}));
                    el.dispatchEvent(new MouseEvent('mouseenter', {{bubbles: true}}));
                    break;
                }}
            }}
        }}
    """)
    await page.wait_for_timeout(700)

    # Playwright native hover as well
    try:
        loc = page.get_by_text(re.compile(parent_pattern, re.IGNORECASE)).first
        if await loc.count() > 0:
            await loc.hover(timeout=5_000)
            await page.wait_for_timeout(500)
    except Exception:
        pass

    # Click the deepest matching child element (dropdown items are later in DOM)
    clicked: str | None = await page.evaluate(f"""
        () => {{
            const pat = /{child_pattern}/i;
            const matches = [];
            for (const el of document.querySelectorAll('a,li'))
                if (pat.test(el.textContent.trim()) && el.textContent.trim().length < 40)
                    matches.push(el);
            if (matches.length) {{
                matches[matches.length - 1].click();
                return matches[matches.length - 1].textContent.trim();
            }}
            return null;
        }}
    """)
    return clicked is not None


async def _follow_iframe(page: Page) -> str:
    """If page has an iframe, navigate into its src. Returns src or ''."""
    src: str = await page.evaluate(_IFRAME_SRC_JS)
    if src:
        await page.goto(src, wait_until="domcontentloaded")
        await page.wait_for_timeout(3_000)
    return src


# ── Main scrape function ───────────────────────────────────────────────────────

async def scrape_tee_optimizer(on_progress: Callable[[dict], None] | None = None) -> dict:
    """
    Scrape the upcoming RUMBLERS tee sheet + player HIs.

    1. RUMBLERS → hover "Tee Sheets" → click "Tee Sheets"
       → read 4-col player table (handles + optional tee times)
    2. RUMBLERS → hover "Tee Sheets" → click "Players"
       → extract entire Handle | H.I. table in one pass (no per-player clicks)
    3. Join by name, save DATA_FILE, return data dict.
    """
    def emit(event: dict) -> None:
        if on_progress:
            on_progress(event)

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        await page.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )

        # ── Phase 1: Tee Sheet ────────────────────────────────────────────────
        emit({"type": "status", "message": "Loading RUMBLERS league page..."})
        await page.goto(LEAGUE_URL, wait_until="domcontentloaded")
        await page.wait_for_timeout(8_000)

        emit({"type": "status", "message": "Opening Tee Sheets menu → Tee Sheets..."})
        found = await _hover_and_click_submenu(page, r"tee\s*sheets?", r"tee\s*sheets?")
        if not found:
            raise RuntimeError(
                "Could not find 'Tee Sheets' in the nav dropdown. "
                "The page may not have fully loaded."
            )
        await page.wait_for_timeout(5_000)
        await _follow_iframe(page)

        round_label: str = (await page.evaluate(_ROUND_LABEL_JS)).strip() or "Upcoming Round"
        emit({"type": "status", "message": f"Tee sheet: {round_label}"})

        tee_players: list[dict] = json.loads(await page.evaluate(_TEE_SHEET_TABLE_JS))
        emit({
            "type": "status",
            "message": f"Found {len(tee_players)} players on the tee sheet.",
        })

        tee_times: dict[str, str] = {p["name"]: p.get("tee_time", "") for p in tee_players}

        # ── Phase 2: Players with HI ──────────────────────────────────────────
        emit({"type": "status", "message": "Loading RUMBLERS → Tee Sheets menu → Players..."})
        await page.goto(LEAGUE_URL, wait_until="domcontentloaded")
        await page.wait_for_timeout(8_000)

        await _hover_and_click_submenu(page, r"tee\s*sheets?", r"^players?$")
        await page.wait_for_timeout(5_000)
        await _follow_iframe(page)

        all_players: list[dict] = json.loads(await page.evaluate(_PLAYERS_WITH_HI_JS))
        emit({
            "type": "status",
            "message": f"Players table: {len(all_players)} entries with HI.",
        })

        hi_map:   dict[str, float | None] = {p["name"]: p["handicap_index"] for p in all_players}

        await browser.close()

    # ── Assemble result ───────────────────────────────────────────────────────
    # If the tee sheet gave us players, use them; otherwise fall back to all players.
    if tee_players:
        source = tee_players
    else:
        emit({
            "type": "warning",
            "message": (
                "Tee sheet table was empty — using all registered players instead. "
                "Re-scrape once the tee sheet is posted."
            ),
        })
        source = all_players

    result_players = [
        {
            "name":           p["name"],
            "tee_time":       tee_times.get(p["name"], ""),
            "handicap_index": hi_map.get(p["name"]),
        }
        for p in source
    ]

    data = {
        "round_label":  round_label,
        "scraped_at":   datetime.now(timezone.utc).isoformat(),
        "player_count": len(result_players),
        "players":      result_players,
    }
    DATA_FILE.write_text(json.dumps(data, indent=2))

    hi_found  = sum(1 for p in result_players if p["handicap_index"] is not None)
    hi_missing = [p["name"] for p in result_players if p["handicap_index"] is None]
    if hi_missing:
        emit({"type": "warning", "message": f"No HI found for: {', '.join(hi_missing)}"})

    emit({
        "type":    "complete",
        "message": f"Done! {len(result_players)} players, {hi_found} with handicap index.",
        "count":   len(result_players),
    })
    return data
