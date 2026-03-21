"""
Tournament scraper for GolfGenius tournament pages.
Uses Playwright with stealth settings to bypass bot detection.
"""

import asyncio
import json
import os
import re
from datetime import datetime, timezone

from playwright.async_api import async_playwright


async def scrape_tournament(tournament_config: dict, output_dir: str) -> dict:
    """
    Scrape a GolfGenius tournament and save results to output_dir/tournament_data.json.

    Args:
        tournament_config: dict with keys: name, ggid, slug, rounds_config
        output_dir: absolute path to the directory where tournament_data.json will be written

    Returns:
        The saved data dict.
    """
    ggid = tournament_config["ggid"]
    start_url = f"https://www.golfgenius.com/ggid/{ggid}"

    print(f"[scraper] Starting scrape for {tournament_config['name']} (GGID: {ggid})")
    print(f"[scraper] Start URL: {start_url}")

    os.makedirs(output_dir, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-blink-features=AutomationControlled",
            ],
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            java_script_enabled=True,
        )

        # Stealth: hide webdriver flag
        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = { runtime: {} };
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3]});
            Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
        """)

        page = await context.new_page()

        # Stealth headers
        await page.set_extra_http_headers({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/121.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
        })

        print("[scraper] Navigating to GolfGenius GGID redirect URL...")
        try:
            response = await page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
            final_url = page.url
            print(f"[scraper] Redirected to: {final_url}")
        except Exception as e:
            print(f"[scraper] Navigation error: {e}")
            final_url = start_url

        # Give JS a moment to hydrate
        await page.wait_for_timeout(3000)

        page_content = await page.content()
        page_title = await page.title()
        print(f"[scraper] Page title: {page_title}")

        # Detect tournament status
        status = _detect_status(page_content, page_title)
        print(f"[scraper] Detected status: {status}")

        # Extract course name
        course_name = _extract_course_name(page_content)
        if course_name:
            print(f"[scraper] Course: {course_name}")

        # Extract course pars
        course_pars = _extract_course_pars(page_content)
        if course_pars:
            print(f"[scraper] Pars extracted: {course_pars}")

        # Try to extract teams/leaderboard
        teams = []

        # First: try to find results iframes and scrape them
        iframe_teams = await _try_scrape_iframes(page, context)
        if iframe_teams:
            print(f"[scraper] Extracted {len(iframe_teams)} teams from iframe(s)")
            teams = iframe_teams
        else:
            # Try to parse directly from main page HTML
            teams = _extract_teams_from_html(page_content)
            if teams:
                print(f"[scraper] Extracted {len(teams)} teams from main page HTML")
            else:
                print("[scraper] No team data found on page.")

        # If no teams and status is pre-tournament, try roster
        if not teams and status == "pre_tournament":
            roster_teams = _extract_roster(page_content)
            if roster_teams:
                print(f"[scraper] Extracted {len(roster_teams)} teams from roster")
                teams = roster_teams

        # Determine final status
        if teams:
            has_scores = any(
                team.get("rounds") and any(
                    r.get("net_total") is not None or r.get("scores")
                    for r in team["rounds"].values()
                )
                for team in teams
            )
            if has_scores:
                status = "in_progress" if status != "complete" else "complete"
            else:
                status = "pre_tournament"
        else:
            # No teams found — if tee sheet widget will be scraped, call it pre_tournament
            status = "pre_tournament"

        # Scrape tee sheet if widget URL is configured
        tee_sheet = {}
        widget_url = tournament_config.get("tee_sheet_widget_url")
        if widget_url:
            tee_sheet = await _scrape_tee_sheet(context, widget_url)

        await browser.close()

    data = {
        "tournament_name": tournament_config["name"],
        "ggid": ggid,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "source_url": final_url,
        "course_name": course_name,
        "course_pars": course_pars,
        "rounds_config": tournament_config.get("rounds", []),
        "teams": teams,
        "tee_sheet": tee_sheet,
    }

    out_path = os.path.join(output_dir, "tournament_data.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

    print(f"[scraper] Saved {len(teams)} teams -> {out_path}")
    return data


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _detect_status(html: str, title: str) -> str:
    """Heuristic: guess tournament status from page content."""
    lower = html.lower()
    if any(kw in lower for kw in ["final results", "tournament complete", "final leaderboard"]):
        return "complete"
    if any(kw in lower for kw in ["in progress", "live scores", "current standings", "thru"]):
        return "in_progress"
    if any(kw in lower for kw in ["registration", "pre-tournament", "upcoming", "not yet started"]):
        return "pre_tournament"
    # If there are numeric scores in the page, assume in-progress
    if re.search(r'\b(E|[+-]\d+|\d{2,3})\b', html):
        return "in_progress"
    return "pre_tournament"


def _extract_course_name(html: str) -> str | None:
    patterns = [
        r'<[^>]+class="[^"]*course[^"]*"[^>]*>([^<]{3,60})</[^>]+>',
        r'Course[:\s]+([A-Z][A-Za-z\s]{3,50})',
        r'"course_name"\s*:\s*"([^"]+)"',
        r'<title>[^<]*at\s+([^<]{3,50})</title>',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            name = m.group(1).strip()
            if 3 < len(name) < 60:
                return name
    return None


def _extract_course_pars(html: str) -> list[int]:
    """Try to extract hole pars from HTML."""
    # Look for sequences of par values (3, 4, or 5) — 18 in a row
    m = re.findall(r'\b([345])\b', html)
    if len(m) >= 18:
        candidates = [int(x) for x in m[:18]]
        if all(p in (3, 4, 5) for p in candidates) and 60 <= sum(candidates) <= 76:
            return candidates
    return []


async def _try_scrape_iframes(page, context) -> list[dict]:
    """Try to find tournament widget iframes and extract data from them."""
    teams = []

    # Collect all iframe src attributes
    iframe_srcs = await page.evaluate("""
        () => Array.from(document.querySelectorAll('iframe'))
                   .map(f => f.src || f.getAttribute('src') || '')
                   .filter(s => s.length > 0)
    """)

    print(f"[scraper] Found {len(iframe_srcs)} iframe(s): {iframe_srcs}")

    for src in iframe_srcs:
        if not src.startswith("http"):
            continue
        if any(kw in src.lower() for kw in ["tournament_results", "widgets", "leaderboard", "scores", "results", "gg"]):
            print(f"[scraper] Scraping iframe: {src}")
            try:
                iframe_page = await context.new_page()
                await iframe_page.set_extra_http_headers({
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/121.0.0.0 Safari/537.36"
                    ),
                })
                await iframe_page.goto(src, wait_until="domcontentloaded", timeout=20000)
                await iframe_page.wait_for_timeout(2000)
                iframe_html = await iframe_page.content()
                extracted = _extract_teams_from_html(iframe_html)
                await iframe_page.close()
                if extracted:
                    teams.extend(extracted)
            except Exception as e:
                print(f"[scraper] Error scraping iframe {src}: {e}")

    # Also try Playwright's built-in frame access
    if not teams:
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            frame_url = frame.url
            if any(kw in frame_url.lower() for kw in ["tournament", "leaderboard", "results", "widget", "gg"]):
                try:
                    frame_html = await frame.content()
                    extracted = _extract_teams_from_html(frame_html)
                    if extracted:
                        print(f"[scraper] Extracted {len(extracted)} teams from frame: {frame_url}")
                        teams.extend(extracted)
                except Exception as e:
                    print(f"[scraper] Error reading frame {frame_url}: {e}")

    return teams


def _extract_teams_from_html(html: str) -> list[dict]:
    """
    Parse team/leaderboard data from raw HTML.
    Handles GolfGenius table structures — position, team name, scores.
    """
    teams = []

    # Look for table rows containing leaderboard data
    # GolfGenius typically has: pos | team | scores...
    row_pattern = re.compile(
        r'<tr[^>]*>(.*?)</tr>',
        re.DOTALL | re.IGNORECASE,
    )
    cell_pattern = re.compile(r'<t[dh][^>]*>(.*?)</t[dh]>', re.DOTALL | re.IGNORECASE)
    tag_strip = re.compile(r'<[^>]+>')

    rows = row_pattern.findall(html)
    if not rows:
        return []

    leaderboard_rows = []
    for row in rows:
        cells = cell_pattern.findall(row)
        if len(cells) < 3:
            continue
        clean_cells = [tag_strip.sub("", c).strip() for c in cells]
        # Filter empty rows and header rows
        if not any(clean_cells):
            continue
        if all(c.lower() in ("pos", "position", "team", "player", "score", "net", "gross", "r1", "r2", "", "#") for c in clean_cells):
            continue
        # A position cell should be a number or T1, T2, etc.
        first = clean_cells[0]
        if re.match(r'^T?\d+$', first) or first in ("-", "–", "E"):
            leaderboard_rows.append(clean_cells)

    for cells in leaderboard_rows:
        pos = cells[0]
        team_name = cells[1] if len(cells) > 1 else "Unknown"

        # Clean up team name (may have extra whitespace/newlines from HTML)
        team_name = " ".join(team_name.split())

        # Parse player names: "Last, First + Last, First" or "First Last / First Last"
        players = _parse_player_names(team_name)

        # Score columns: cells[2:] — try to map them to rounds
        score_cells = [c for c in cells[2:] if c.strip()]
        rounds = _parse_score_cells(score_cells)

        teams.append({
            "pos": pos,
            "team_name": team_name,
            "players": players,
            "rounds": rounds,
        })

    return teams


def _parse_player_names(team_name: str) -> list[dict]:
    """Split a team name string into individual player dicts."""
    players = []

    # Try splitting by " + " or " / " or " & "
    for sep in (" + ", " / ", " & ", " and ", " AND "):
        if sep in team_name:
            parts = team_name.split(sep, 1)
            for i, part in enumerate(parts):
                players.append({
                    "name": part.strip(),
                    "role": "A" if i == 0 else "B",
                    "handicap": None,
                })
            return players

    # Single player or couldn't split
    players.append({"name": team_name.strip(), "role": "A", "handicap": None})
    return players


def _parse_score_cells(cells: list[str]) -> dict:
    """
    Map score cells into rounds dict.
    cells may be: [r1_net, r1_gross, r2_net, r2_gross, total] or similar.
    We store whatever we can and label generically.
    """
    rounds = {}

    def try_int(v: str):
        v = v.strip().replace("+", "").replace("E", "0")
        try:
            return int(v)
        except ValueError:
            return None

    if not cells:
        return rounds

    # Map cells to round data based on count
    if len(cells) == 1:
        rounds["R1"] = {"net_total": try_int(cells[0]), "gross_total": None, "scores": []}
    elif len(cells) == 2:
        rounds["R1"] = {"net_total": try_int(cells[0]), "gross_total": try_int(cells[1]), "scores": []}
    elif len(cells) == 3:
        rounds["R1"] = {"net_total": try_int(cells[0]), "gross_total": try_int(cells[1]), "scores": []}
        rounds["R2"] = {"net_total": try_int(cells[2]), "gross_total": None, "scores": []}
    elif len(cells) >= 4:
        rounds["R1"] = {"net_total": try_int(cells[0]), "gross_total": try_int(cells[1]), "scores": []}
        rounds["R2"] = {"net_total": try_int(cells[2]), "gross_total": try_int(cells[3]), "scores": []}
        if len(cells) >= 5:
            rounds["total_net"] = try_int(cells[4])

    return rounds


def _extract_roster(html: str) -> list[dict]:
    """
    Try to extract team roster from a pre-tournament page.
    Looks for player name pairs.
    """
    teams = []
    tag_strip = re.compile(r'<[^>]+>')

    # Look for table rows with 2-player team patterns
    row_pattern = re.compile(r'<tr[^>]*>(.*?)</tr>', re.DOTALL | re.IGNORECASE)
    cell_pattern = re.compile(r'<t[dh][^>]*>(.*?)</t[dh]>', re.DOTALL | re.IGNORECASE)

    rows = row_pattern.findall(html)
    team_num = 1
    for row in rows:
        cells = cell_pattern.findall(row)
        clean = [tag_strip.sub("", c).strip() for c in cells]
        clean = [" ".join(c.split()) for c in clean if c]

        # Look for rows that look like "1  Player A  Player B" or "Player A + Player B"
        if len(clean) >= 2:
            # Check if it looks like player names (has letters, not headers)
            if all(re.search(r'[A-Za-z]{2,}', c) for c in clean[:2]):
                if any(word in clean[0].lower() for word in ("pos", "team", "player", "name", "pair", "#")):
                    continue
                p1 = clean[0]
                p2 = clean[1] if len(clean) > 1 else None

                if p2 and p2.lower() not in ("pos", "team", "score", "net", "gross"):
                    team_name = f"{p1} + {p2}"
                    teams.append({
                        "pos": str(team_num),
                        "team_name": team_name,
                        "players": [
                            {"name": p1, "role": "A", "handicap": None},
                            {"name": p2, "role": "B", "handicap": None},
                        ],
                        "rounds": {},
                    })
                    team_num += 1

    return teams


# ---------------------------------------------------------------------------
# Tee sheet scraping
# ---------------------------------------------------------------------------

def _flight_short(flight: str) -> str:
    """'BLUE - Men' → 'BLUE',  'WHITE/GOLD - Men' → 'WHITE/GOLD'"""
    return flight.split(" - ")[0].strip() if " - " in flight else flight.strip()


async def _scrape_tee_sheet(context, widget_url: str) -> dict:
    """
    Scrape tee sheet from the GolfGenius next_round widget.
    Returns dict keyed by round (R1, R2) with foursomes grouped by flight.
    """
    print(f"[scraper] Tee sheet widget: {widget_url}")
    page = await context.new_page()
    await page.set_extra_http_headers({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/121.0.0.0 Safari/537.36"
        ),
    })

    tee_sheet = {}
    try:
        await page.goto(widget_url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(8000)

        options = await page.evaluate("""
            () => {
                const sel = document.getElementById('widget_round_panel_selector');
                if (!sel) return [];
                return Array.from(sel.options).map(o => ({
                    value: o.value,
                    text: o.textContent.trim()
                }));
            }
        """)

        if not options:
            print("[scraper] No round selector found on tee sheet widget")
            return {}

        print(f"[scraper] Tee sheet: {len(options)} round(s) found")

        for i, opt in enumerate(options):
            round_key = f"R{i + 1}"
            round_label = opt.get("text", round_key)
            print(f"[scraper]   {round_key}: {round_label}")

            await page.select_option("#widget_round_panel_selector", value=opt["value"])
            await page.wait_for_timeout(4000)

            extracted = await page.evaluate("""
                () => {
                    // Player → flight from by_individual_table
                    // The Tee column may shift position when a Time column is present (R1 vs R2),
                    // so we detect the flight cell by matching BLUE/WHITE/GOLD content.
                    const playerFlights = {};
                    const isFlight = (s) => s.indexOf('BLUE') !== -1 || s.indexOf('WHITE') !== -1 || s.indexOf('GOLD') !== -1;
                    document.querySelectorAll(
                        'table.by_individual_table tr.player_row'
                    ).forEach(row => {
                        const cells = Array.from(row.querySelectorAll('td'));
                        if (cells.length < 2) return;
                        let name = '';
                        for (const node of cells[0].childNodes) {
                            if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) {
                                name = node.textContent.trim();
                                break;
                            }
                        }
                        if (!name) return;
                        // Find the first cell (after player name) that looks like a tee flight
                        for (let i = 1; i < cells.length; i++) {
                            const val = cells[i].textContent.trim();
                            if (isFlight(val)) {
                                playerFlights[name] = val;
                                break;
                            }
                        }
                    });

                    // Foursomes from by_tee_times_table
                    const foursomes = [];
                    const extractPlayers = (td) => {
                        const out = [];
                        td.querySelectorAll('.players_portrait').forEach(div => {
                            for (const node of div.childNodes) {
                                if (node.nodeType === Node.TEXT_NODE && node.textContent.trim()) {
                                    out.push(node.textContent.trim());
                                    break;
                                }
                            }
                        });
                        return out;
                    };

                    document.querySelectorAll(
                        'table.by_tee_times_table tr.search_rows.hidden-xs'
                    ).forEach(row => {
                        const cells = Array.from(row.querySelectorAll('td'));
                        if (cells.length >= 4) {
                            // R1 layout: time | players | time | players
                            const t1 = cells[0].textContent.trim() || null;
                            const p1 = extractPlayers(cells[1]);
                            const t2 = cells[2].textContent.trim() || null;
                            const p2 = extractPlayers(cells[3]);
                            if (p1.length) foursomes.push({time: t1, players: p1});
                            if (p2.length) foursomes.push({time: t2, players: p2});
                        } else if (cells.length >= 2) {
                            // R2 layout: players | players (no time columns)
                            const p1 = extractPlayers(cells[0]);
                            const p2 = extractPlayers(cells[1]);
                            if (p1.length) foursomes.push({time: null, players: p1});
                            if (p2.length) foursomes.push({time: null, players: p2});
                        }
                    });

                    return {playerFlights, foursomes};
                }
            """)

            player_flights = extracted.get("playerFlights", {})
            raw_foursomes = extracted.get("foursomes", [])
            print(f"[scraper]   {len(raw_foursomes)} foursomes, {len(player_flights)} flight assignments")

            processed = []
            for fs in raw_foursomes:
                players = fs.get("players", [])
                teams = []
                for start in (0, 2):
                    pair = players[start:start + 2]
                    if pair:
                        raw_flight = player_flights.get(pair[0], "")
                        teams.append({
                            "players": pair,
                            "flight": raw_flight,
                            "flight_short": _flight_short(raw_flight),
                        })
                if teams:
                    processed.append({"time": fs.get("time"), "teams": teams})

            tee_sheet[round_key] = {
                "label": round_label,
                "foursomes": processed,
            }

    except Exception as exc:
        print(f"[scraper] Tee sheet error: {exc}")
    finally:
        await page.close()

    return tee_sheet


# ---------------------------------------------------------------------------
# Sync wrapper for Flask
# ---------------------------------------------------------------------------

def run_scrape(tournament_config: dict, output_dir: str) -> dict:
    """Synchronous entry point — runs the async scraper via asyncio.run()."""
    return asyncio.run(scrape_tournament(tournament_config, output_dir))


if __name__ == "__main__":
    import sys

    # Quick CLI test: python tournament_scraper.py DF2026
    cfg = {
        "name": "Rocky Bayou Deep Freeze 2026",
        "ggid": sys.argv[1] if len(sys.argv) > 1 else "DF2026",
        "slug": "df2026",
        "tee_sheet_widget_url": (
            "https://www.golfgenius.com/leagues/12437492516591258004"
            "/widgets/next_round?page_id=12437492657117219044&shared=false"
        ),
        "rounds": [
            {"label": "R1", "format": "best_ball", "description": "Two Man Best Ball"},
            {"label": "R2", "format": "alt_shot", "description": "Alternating Shot"},
        ],
    }
    out = os.path.join(os.path.dirname(__file__), "..", "data", "tournaments", "df2026")
    result = run_scrape(cfg, out)
    print(json.dumps(result, indent=2))
