"""
Tournament scraper for GolfGenius tournament pages.
Uses Playwright with stealth settings to bypass bot detection.
"""

import asyncio
import json
import os
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

BASE_URL = "https://www.golfgenius.com"
COURSE_PAR = 72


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
    # Use the direct results page URL if provided; GGID redirect lands on tee sheet
    start_url = tournament_config.get("results_page_url") or f"https://www.golfgenius.com/ggid/{ggid}"

    print(f"[scraper] Starting scrape for {tournament_config['name']} (GGID: {ggid})")
    print(f"[scraper] Start URL: {start_url}")

    os.makedirs(output_dir, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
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

        # Extract teams from flight links in the results iframe
        teams = await _try_scrape_iframes(page, context, tournament_config)
        print(f"[scraper] Extracted {len(teams)} teams from iframe(s)")

        await browser.close()

    # Determine status
    if teams:
        has_scores = any(
            any(r.get("net_total") is not None for r in team.get("rounds", {}).values())
            for team in teams
        )
        status = "in_progress" if has_scores else "pre_tournament"
    else:
        status = "pre_tournament"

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
        "tee_sheet": {},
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


async def _try_scrape_iframes(page, context, tournament_config: dict = None) -> list[dict]:
    """
    Phase 1 (Playwright): load widget, click each flight link, extract team
    standings (positions, aggregate IDs) from the DOM as JSON — no scorecard
    loading in the browser.

    Phase 2 (urllib): fetch each team's detail page directly with a plain HTTP
    GET (GolfGenius serves full HTML to a spoofed browser User-Agent without
    needing a session cookie) and parse scorecards from the response.
    """
    SPEC_ID = (tournament_config or {}).get("tournament_spec_id", "12437492840592853476")
    COURSE_PAR = 72

    # --- Phase 1: collect team standings from widget ---
    iframe_srcs = await page.evaluate("""
        () => Array.from(document.querySelectorAll('iframe'))
                   .map(f => f.src || f.getAttribute('src') || '')
                   .filter(s => s.length > 0)
    """)
    print(f"[scraper] Found {len(iframe_srcs)} iframe(s): {iframe_srcs}")

    widget_src = next(
        (s for s in iframe_srcs
         if s.startswith("http") and any(kw in s.lower() for kw in ["tournament_results", "widgets", "results"])),
        None
    )
    if not widget_src:
        print("[scraper] No results widget iframe found")
        return []

    print(f"[scraper] Opening widget iframe: {widget_src}")
    iframe_page = await context.new_page()
    await iframe_page.set_extra_http_headers({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/121.0.0.0 Safari/537.36"
        ),
    })

    # teams_by_id preserves insertion order and prevents duplicates when the
    # accordion keeps earlier flights visible while adding new ones.
    teams_by_id: dict[str, dict] = {}

    try:
        await iframe_page.goto(widget_src, wait_until="domcontentloaded", timeout=20000)
        await iframe_page.wait_for_timeout(2000)

        # Collect flight metadata before any clicking (handles go stale)
        raw_links = await iframe_page.query_selector_all(
            f"a.expand-tournament[data-tournament-spec-id='{SPEC_ID}']"
        )
        if not raw_links:
            raw_links = await iframe_page.query_selector_all("a.expand-tournament")

        flights = []
        for el in raw_links:
            flights.append({
                "name":     (await el.inner_text()).strip(),
                "event_id": await el.get_attribute("data-tournament-event-id"),
            })
        print(f"[scraper] Found {len(flights)} flight links: {[f['name'] for f in flights]}")

        for fd in flights:
            flight_name = fd["name"]
            event_id    = fd["event_id"]

            selector = f"a.expand-tournament[data-tournament-event-id='{event_id}']"
            flight_link = await iframe_page.query_selector(selector)
            if not flight_link:
                print(f"[scraper]   WARNING: could not find link for {flight_name}")
                continue

            print(f"[scraper]   {flight_name}: clicking flight link...")
            await flight_link.click()
            try:
                await iframe_page.wait_for_selector("tr.aggregate-row", timeout=10000)
            except Exception:
                print(f"[scraper]   WARNING: no aggregate-rows appeared for {flight_name}")
                continue
            await iframe_page.wait_for_timeout(1000)

            # Extract team rows as JSON — no HTML serialisation, no scorecard
            # loading.  Only rows with aggregate IDs we haven't seen yet are
            # new to this flight (handles accordion-style accumulation).
            seen_ids = list(teams_by_id.keys())
            new_rows = await iframe_page.evaluate(
                """(seenIds) => {
                    const seen = new Set(seenIds);
                    return Array.from(
                        document.querySelectorAll('tr.aggregate-row')
                    ).filter(tr => {
                        const id = tr.getAttribute('data-aggregate-id') || '';
                        return id && !seen.has(id);
                    }).map(tr => {
                        const posTd  = tr.querySelector('td.pos');
                        const scoreTd = tr.querySelector('td.score');
                        const roundTds = Array.from(
                            tr.querySelectorAll('td.past_round_total')
                        );
                        return {
                            agg_id:    tr.getAttribute('data-aggregate-id') || '',
                            team_name: (tr.getAttribute('data-aggregate-name') || '').trim(),
                            pos:       posTd  ? posTd.innerText.trim()  : '?',
                            to_par:    scoreTd ? scoreTd.innerText.trim() : '',
                            r1_raw:    roundTds[0] ? roundTds[0].innerText.trim() : '',
                            r2_raw:    roundTds[1] ? roundTds[1].innerText.trim() : '',
                        };
                    });
                }""",
                seen_ids
            )

            def safe_int(s):
                if not s:
                    return None
                try:
                    return int(s.strip().replace("+", "").replace("E", "0"))
                except ValueError:
                    return None

            for row in new_rows:
                agg_id = row["agg_id"]
                if not agg_id or not row["team_name"]:
                    continue
                r1_raw = safe_int(row["r1_raw"])
                r2_raw = safe_int(row["r2_raw"])
                teams_by_id[agg_id] = {
                    "pos":          row["pos"],
                    "team_name":    row["team_name"],
                    "aggregate_id": agg_id,
                    "to_par":       safe_int(row["to_par"]),
                    "R1":           r1_raw,
                    "R2":           r2_raw,
                    "flight":       flight_name,
                    "players":      _parse_player_names(row["team_name"]),
                    "rounds":       {},
                }

            print(f"[scraper]   {flight_name}: +{len(new_rows)} teams "
                  f"(total so far: {len(teams_by_id)})")

    except Exception as e:
        print(f"[scraper] Error during standings scrape: {e}")
    finally:
        await iframe_page.close()

    teams = list(teams_by_id.values())
    print(f"[scraper] Phase 1 complete: {len(teams)} teams across all flights")

    # --- Phase 2: fetch detail pages directly via HTTP ---
    await _fetch_all_detail_pages(teams, COURSE_PAR)

    return teams


def _fetch_url(url: str) -> str:
    """Synchronous HTTP GET with a spoofed browser User-Agent."""
    import urllib.request
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/121.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        print(f"[scraper]   HTTP error fetching {url}: {e}")
        return ""


async def _fetch_all_detail_pages(teams: list[dict], course_par: int = 72,
                                   concurrency: int = 8) -> None:
    """
    Fetch /tournaments2/details/{agg_id} for every team concurrently,
    parse scorecards, and attach them to team["rounds"] in-place.
    """
    sem = asyncio.Semaphore(concurrency)

    async def fetch_one(team: dict) -> None:
        agg_id = team.get("aggregate_id", "")
        if not agg_id:
            return
        url = f"{BASE_URL}/tournaments2/details/{agg_id}"
        async with sem:
            html = await asyncio.to_thread(_fetch_url, url)
        if not html:
            return
        detail_rounds = _parse_team_detail(html)
        if detail_rounds:
            team["rounds"] = _build_rounds(detail_rounds)
            for rdata in team["rounds"].values():
                for j, p in enumerate(rdata.get("players", [])):
                    p["role"] = "A" if j == 0 else "B"

    await asyncio.gather(*[fetch_one(t) for t in teams])
    scored = sum(1 for t in teams if t.get("rounds"))
    print(f"[scraper] Phase 2 complete: {scored}/{len(teams)} teams have scorecard data")


def _extract_teams_from_standings_html(html: str, flight_name: str, course_par: int = 72) -> list[dict]:
    """
    Parse GolfGenius aggregate-row standings into team dicts.
    Each team gets: pos, team_name, players, flight, rounds{R1,R2}.
    net_total is stored as to-par (raw_net - course_par).
    """
    soup = BeautifulSoup(html, "html.parser")
    teams = []

    def safe_int(s):
        if not s:
            return None
        s = s.strip().replace("+", "")
        try:
            return int(s)
        except ValueError:
            return None

    for tr in soup.find_all("tr", class_=re.compile(r"aggregate-row")):
        agg_id    = tr.get("data-aggregate-id", "")
        team_name = tr.get("data-aggregate-name", "").strip()
        if not team_name:
            continue

        pos_td  = tr.find("td", class_="pos")
        pos     = pos_td.get_text(strip=True) if pos_td else "?"

        # Per-round net scores (raw, e.g. 64)
        round_tds = tr.find_all("td", class_=re.compile(r"past_round_total"))
        r1_raw = safe_int(round_tds[0].get_text()) if len(round_tds) > 0 else None
        r2_raw = safe_int(round_tds[1].get_text()) if len(round_tds) > 1 else None

        # Convert raw net → to-par
        r1_net = (r1_raw - course_par) if r1_raw is not None else None
        r2_net = (r2_raw - course_par) if r2_raw is not None else None

        # Overall to-par from score column
        score_td = tr.find("td", class_=re.compile(r"\bscore\b"))
        to_par_str = score_td.get_text(strip=True) if score_td else ""
        to_par = safe_int(to_par_str.replace("E", "0")) if to_par_str else None

        # Build players from team name (e.g. "Smith, J + Jones, B")
        players = _parse_player_names(team_name)

        teams.append({
            "pos":          pos,
            "team_name":    team_name,
            "aggregate_id": agg_id,
            "to_par":       to_par,
            "flight":       flight_name,
            "players":      players,
            "rounds":       {},  # filled below from inline detail tables
        })

    # Parse inline detail tables — each appears after its aggregate-row in the DOM
    # Map aggregate_id -> team for quick lookup
    team_map = {t["aggregate_id"]: t for t in teams if t["aggregate_id"]}

    # Find all detail tables; each is associated with the nearest preceding aggregate-row
    all_rows = soup.find_all(["tr", "table"])
    last_agg_id = None
    for el in soup.find_all(True):
        if el.name == "tr" and el.get("data-aggregate-id"):
            last_agg_id = el.get("data-aggregate-id")
        elif el.name == "table" and "detail_table" in el.get("class", []):
            if last_agg_id and last_agg_id in team_map:
                team = team_map[last_agg_id]
                detail_rounds = _parse_detail_table(el)
                if detail_rounds:
                    team["rounds"] = _build_rounds(detail_rounds)
                    # Assign player roles
                    for rdata in team["rounds"].values():
                        for j, p in enumerate(rdata.get("players", [])):
                            p["role"] = "A" if j == 0 else "B"

    return teams


def _parse_team_detail(html: str) -> list[dict]:
    """Parse a GolfGenius team detail page HTML; returns list of round dicts."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="detail_table")
    if not table:
        return []
    return _parse_detail_table(table)


def _parse_detail_table(table) -> list[dict]:
    """Parse a detail_table BeautifulSoup element into round dicts."""
    rounds, current = [], None
    for tr in table.find_all("tr"):
        cls = " ".join(tr.get("class", []))
        text = tr.get_text(separator=" ", strip=True)

        if "header_row" in cls:
            strong = tr.find("strong")
            if strong:
                if current is not None:
                    rounds.append(current)
                current = {
                    "date": strong.get_text(strip=True),
                    "players": [],
                    "team_net_per_hole": [],
                    "to_par_per_hole": [],
                    "completed": False,
                }
            continue

        if current is None:
            continue

        if "net-line" in cls or tr.get("data-net-name"):
            current["players"].append(_parse_player_row(tr))
        elif "Net Score" in text:
            current["team_net_per_hole"] = _parse_score_cells(tr)
        elif "To Par" in text:
            current["to_par_per_hole"] = _parse_score_cells(tr)

    if current is not None:
        rounds.append(current)

    for r in rounds:
        r["completed"] = any(p.get("has_scores") for p in r["players"])

    return rounds


def _parse_player_row(tr) -> dict:
    link = tr.find("a")
    player_text = link.get_text(strip=True) if link else ""
    hc_match = re.search(r"\((\+?\d+)\)", player_text)
    if hc_match:
        raw = hc_match.group(1)
        handicap = -int(raw[1:]) if raw.startswith("+") else int(raw)
    else:
        handicap = None
    name = re.sub(r"\s*\(\+?\d+\)", "", player_text).strip()

    score_boxes = tr.find_all("span", class_="score_box")
    holes_gross = [int(sb.get_text(strip=True)) for sb in score_boxes]

    hole_cells = tr.find_all("td", class_=re.compile(r"^hole\d+"))
    strokes = []
    for cell in hole_cells:
        dots = cell.find("div", class_="handicap-dots")
        strokes.append(1 if dots and "●" in dots.get_text() else 0)

    def safe_int(td):
        if td:
            try: return int(td.get_text(strip=True))
            except: return None
        return None

    front9 = safe_int(tr.find("td", class_="sum_front"))
    back9  = safe_int(tr.find("td", class_="sum_back"))
    gross  = (front9 + back9) if (front9 is not None and back9 is not None) else None
    net_td = tr.find("td", class_="net")
    net    = safe_int(net_td) if net_td else (gross - handicap if gross and handicap is not None else None)

    holes_net = [g - s for g, s in zip(holes_gross, strokes)] if len(holes_gross) == 18 == len(strokes) else []

    return {
        "name": name, "handicap": handicap,
        "holes_gross": holes_gross, "holes_net": holes_net,
        "handicap_strokes": strokes,
        "front9": front9, "back9": back9, "gross": gross, "net": net,
        "has_scores": bool(holes_gross and gross and gross > 0),
    }


def _parse_score_cells(tr) -> list[int]:
    scores = []
    for td in tr.find_all("td"):
        cls = " ".join(td.get("class", []))
        if any(x in cls for x in ["name", "sum_front", "sum_back", "total", "net", "out_", "in_"]):
            continue
        try:
            scores.append(int(td.get_text(strip=True)))
        except:
            pass
    return scores[:18]


def _derive_course_pars(net_holes: list, to_par_holes: list) -> list:
    if len(net_holes) == 18 and len(to_par_holes) == 18:
        return [n - t for n, t in zip(net_holes, to_par_holes)]
    return []


def _build_rounds(detail_rounds: list) -> dict:
    """
    Convert detail page rounds (most-recent first) into labelled R1/R2 dict.
    net_total stored as to-par (gross net score - course par).
    """
    rounds_out = {}
    label_num = 1
    for r in reversed(detail_rounds):   # oldest first
        if not r.get("completed"):
            continue
        label = f"R{label_num}"
        label_num += 1

        # Team net score per hole from the detail page
        net_holes = r.get("team_net_per_hole", [])
        to_par_holes = r.get("to_par_per_hole", [])
        net_total_raw = sum(net_holes) if net_holes else None
        net_to_par = sum(to_par_holes) if to_par_holes else (
            (net_total_raw - COURSE_PAR) if net_total_raw else None
        )

        players = r.get("players", [])

        rounds_out[label] = {
            "date": r.get("date", ""),
            "net_total": net_to_par,
            "gross_total": None,
            "scores": to_par_holes,        # per-hole to-par for hole analysis chart
            "team_net_per_hole": net_holes,
            "players": players,
            "completed": True,
        }
    return rounds_out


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
        "results_page_url": "https://www.golfgenius.com/pages/12437492655942813923",
        "tournament_spec_id": "12437492840592853476",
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
