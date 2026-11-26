# RBCC Golf Hub — Claude Notes

> Wheel bet functionality was ported from `../golf-genius-wheel-bet/` — that project's CLAUDE.md has full historical context.

## Project Overview
Flask app for Rocky Bayou CC members. Tournament dashboards + Wheel Bet calculator/history + Tee Sheet Optimizer.
Run with `run.bat` on Windows or `flask run --host=0.0.0.0 --port=5000`.

## Key Files
- `app.py` — all Flask routes and helpers
- `calculators/wheel_bet.py` — wheel bet computation logic (ported from `../golf-genius-wheel-bet/calculator.py`)
- `scrapers/wheel_bet_scraper.py` — Playwright scraper for GolfGenius wheel bet rounds
- `scrapers/tee_optimizer_scraper.py` — Playwright scraper for tee sheet + player handicap indexes
- `data/wheel_bet/scores_<round_id>.json` — cached round data (list of player dicts)
- `data/tee_optimizer/tee_sheet.json` — cached tee sheet with player HIs
- `templates/wheel_bet/` — wheel bet templates
- `templates/tournaments/` — tournament dashboard templates
- `templates/tee_optimizer/index.html` — tee sheet optimizer template

---

## Wheel Bet

### Data Format
`data/wheel_bet/scores_<round_id>.json` is a **list of player dicts**:
```json
[{"name": "Marshall, Dave", "gross_scores": [...18 ints...], "net_scores": [...18 ints...],
  "total_gross": 85, "total_net": 72, "round_label": "Sat Mar 7 8:11 (...)"}]
```
- `round_value` = GolfGenius round ID (numeric string, e.g. `12497433964266408211`)
- Player names vary: last-name only, `"Last, First"`, or `"Last, I"` — `PLAYER_ALIASES` normalizes variants

### Scraping Flow (GolfGenius)
1. Login via RESULTS_URL → Sign In → GGID = **RUMBLERS** (no email/password)
2. Navigate to `widgets/tournament_results?shared=false`
3. Read round options from `select#round`
4. Select round → find "Net Individual" link → navigate with `wait_until="domcontentloaded"` (**not** networkidle — page never idles)
5. Click "Expand All" → waits ~10s for AJAX (`/tournaments2/details?adjusting=false&event_id=...`)
6. Extract via JS from `tr.net-line[data-net-name]` rows
   - Gross score: `span.score_box`
   - Net = gross − count(`div.handicap-dots ●`) per hole

### Wheel Bet Logic
- Supports **2v2, 3v3, 4v4** team sizes
- Pick 2×N players → C(2N,N)/2 unique NvN splits
  - 2v2: 3 splits × 5 bets = 15
  - 3v3: 10 splits × 10 bets = 100 (default)
  - 4v4: 35 splits × 17 bets = 595
- Each split = N×N individual matches + 1 team best-ball match
- Match play: lower score wins hole; tie = halved
- Per-player earnings — individual matches owned by each player, team match split N ways
- `$1/hole` default, configurable

### Player Aliases
`PLAYER_ALIASES` in `app.py` maps variant spellings → canonical name.
`_wb_normalize_players()` applied every time a round JSON is loaded. Deduplicates within a round.
Current aliases: `"Frederic" → "Frederic, S"`, `"Sharrow" → "Sharrow, C"`.
Add new entries to `PLAYER_ALIASES` when new duplicates appear.

> **Note**: `_wb_normalize_players` mutates player dicts in-place. Safe because each round is freshly parsed from JSON — never pass shared/cached dicts to it.

### Pair History Page (`/wheel-bet/pair-history`)
- Player picker → View History → round-by-round best ball table, stats, Chart.js trend, hole-by-hole scorecard
- **All-Pairs Rankings** always shown at bottom (no pair selection required)
  - Min-rounds slider filters client-side; re-renders via `renderRankings()` JS
  - Players with any `None` hole score excluded via `_valid()` guard
  - Data: `NET_RANKING`, `GROSS_RANKING`, `NET_BEST_ROUNDS`, `GROSS_BEST_ROUNDS` JSON arrays

---

## Tee Sheet Optimizer (`/tee-optimizer/`)

Scrapes the upcoming RUMBLERS tee sheet and optimizes foursomes by handicap index.

### Scraper: `scrapers/tee_optimizer_scraper.py`
**Navigation**: RUMBLERS GGID page uses a **hover dropdown** for "Tee Sheets" — must dispatch `mouseover`/`mouseenter` events AND use Playwright's native `.hover()` before clicking sub-items. Direct JS click does not open the dropdown.

**Phase 1 — Tee Sheet**: hover "Tee Sheets" → click "Tee Sheets"
- Loads in an iframe (`iframe.page-iframe`) — extract `src` and `page.goto()` into it directly
- Table structure: each row = one foursome, each `<td>` = one player handle
- First cell may be a tee time (matches `^\d{1,2}:\d{2}`) — skip it if so

**Phase 2 — Player HIs**: hover "Tee Sheets" → click "Players"
- Also loads in iframe; navigate into it the same way
- Table has exactly **two columns**: `Handle | H.I.`
- Confirmed selector: `tr[role="row"]` → `cells[0]` = name link, `cells[1]` = HI value
- Extract ALL player HIs in a **single table pass** — no per-player page clicking needed
- ~130 players total in the league

### Handicap Index convention ⚠️
GolfGenius displays plus-handicap players with a leading `+`, e.g. `+1.5`.
In WHS, `+1.5` means **1.5 strokes better than scratch** — mathematically **lower/better** than 0.

- Store in JSON as **negative**: `+1.5` → `-1.5`, `+0.5` → `-0.5`
- Display back with `hi_display` Jinja2 filter: `-1.5` → `"+1.5"`, `12.8` → `"12.8"`
- The snake-draft sort (ascending) then correctly puts plus-handicap players first

Known plus-handicap players in the league: Chubbs (+1.5), Braswell (+1.2), Olson J (+0.5), Poate P (+2.7).

### Data file: `data/tee_optimizer/tee_sheet.json`
```json
{"round_label": "Fri April 3 11:31 (Fri, April 3)", "scraped_at": "...",
 "player_count": 36,
 "players": [{"name": "Alford", "tee_time": "", "handicap_index": 12.8}, ...]}
```
Player handles match the GolfGenius "Handle" column exactly (nicknames, last names, or "Last, I" format).

### Optimization algorithm: `_optimize_foursomes()` in `app.py`
Snake-draft assignment after sorting by `handicap_index` ascending:
- Sort players low→high (best→worst); plus-handicap negatives come first
- Assign to `k = ceil(N / group_size)` groups in snake order: →→→ ←←← →→→ ...
- Provably minimises avg-HI spread when N is divisible by group_size; near-optimal otherwise
- Players with no HI appended round-robin at the end
- Returns per-group: `avg_hi`, `total_hi` (sum), `hi_range` (max−min within group)

Group size is configurable (2/3/4/5-some) via `?group_size=N` query param.

### Template: `templates/tee_optimizer/index.html`
- SSE scrape progress (same pattern as other scrapers)
- Group size picker buttons
- Avg HI spread indicator (colour-coded: ≤1.0 green, ≤2.5 orange, >2.5 red)
- Group cards: large **Combined HI** (sum) + Avg HI in header; per-player HI badges
- Plus-handicap players shown with gold badge
- Group balance bar chart (horizontal bars proportional to combined HI)
- Full player table sorted by HI ascending

---

## Player Standings (`/player-standings/`)

Ported from `../GolfGeniusPlayerAnalysis/` (R + chromote) to Python/Playwright.

### Scraper: `scrapers/player_standings_scraper.py`
1. Navigate to `https://www.golfgenius.com/ggid/RUMBLERS` (no login needed — GGID is public)
2. Wait 8s, click "Player Statistics" link
3. Find `iframe.page-iframe`, navigate into its `src`
4. Extract all `table a[href*="member_info"]` links → ~109 players
5. Visit each player detail page: extract `Purse: $X` and `Rounds Played: N` via regex
6. Click "Detail" tab → extract most recent round date for `last_played`
7. Retry rate-limited players (up to 3 attempts, 10s pause)
8. Save to `data/player_standings/standings.json`

**Takes ~8–12 minutes** due to per-page delays needed to avoid rate limiting.
Exposed as SSE stream at `/player-standings/scrape-stream` (same pattern as wheel bet scraper).

### Data file: `data/player_standings/standings.json`
```json
{"ggid": "RUMBLERS", "league_name": "RBCC Rumblers", "scraped_at": "...",
 "player_count": 109, "purse_per_round": 15,
 "players": [{"name": "...", "money": 833.39, "money_display": "$833.39",
              "rounds_played": 59, "purse_entered": 885, "purse_display": "$885.00",
              "last_played": "03/07/2026"}]}
```
Pre-seeded from `../GolfGeniusPlayerAnalysis/docs/data/data.js` (data as of Mar 7 2026).

### Template: `templates/player_standings/index.html`
- Summary cards: players / total money / avg per player / total rounds
- Sortable table: rank, name, money won, rounds, purse entered, net, last played
- Net column: green positive, red negative
- Client-side sort (JS) + search filter
- SSE scrape progress bar

---

## Known Gotchas

### Jinja2 block scoping ⚠️
`{% set %}` variables defined inside `{% block content %}` are **not accessible** in `{% block extra_scripts %}` (or any sibling block). In child templates that use `{% extends %}`, each block has its own scope.

**Fix pattern**: recompute at the top of the block that needs them, using `_`-prefixed names to avoid shadowing.

This bug bit `templates/wheel_bet/pair_history.html` — `avg_net`/`avg_gross` were set in `block content` but used in `block extra_scripts`. Fixed 2026-03-21.

### `tojson` in HTML attributes breaks parsing
`{{ x | tojson }}` produces double-quoted JSON — never embed inside a double-quoted HTML attribute. Use `data-*` attributes + JS event listeners instead:
```html
<!-- Bad -->
<span onclick="show({{ name | tojson }})">

<!-- Good -->
<span class="pc-link" data-player="{{ name | e }}">
```
Wire via: `document.querySelectorAll('.pc-link[data-player]').forEach(...)`

### Hidden form inputs vs query string
Use `name="mode" id="modeHidden"` hidden inputs (not toggle button values) to avoid Flask `request.values` query-string-override bug. Give the form an explicit `action=` to prevent query strings leaking into POST.

---

## Deployment

### Local (Windows)
`run.bat` — starts Flask, opens `http://localhost:5000`

### Railway (cloud)
- Dockerfile uses `mcr.microsoft.com/playwright/python:v1.50.0-jammy` (Playwright + Chromium pre-installed)
- Gunicorn: `--timeout 180 --workers 1` (scraping takes 30–60s)
- Filesystem is ephemeral — fine since data is scraped and used same session
- Auto-deploys on `git push`

### ngrok (free phone access)
`run.bat` + `ngrok http 5000` → temporary public URL; laptop must stay awake
