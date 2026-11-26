"""
RBCC Golf Hub — Flask application.
Serves tournament dashboards, triggers GolfGenius scraping, and provides JSON status endpoints.
"""

import asyncio
import json
import os
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "rbcc-golf-hub-dev-secret-2026")

# ---------------------------------------------------------------------------
# Tournament configuration — add new tournaments here
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Wheel Bet configuration
# ---------------------------------------------------------------------------
WB_DATA_DIR = Path(__file__).parent / "data" / "wheel_bet"

# ---------------------------------------------------------------------------
# Player Standings configuration
# ---------------------------------------------------------------------------
PS_DATA_FILE = Path(__file__).parent / "data" / "player_standings" / "standings.json"

# ---------------------------------------------------------------------------
# Tee Sheet Optimizer configuration
# ---------------------------------------------------------------------------
TO_DATA_FILE = Path(__file__).parent / "data" / "tee_optimizer" / "tee_sheet.json"

PLAYER_ALIASES: dict[str, str] = {
    "Frederic": "Frederic, S",
    "Sharrow":  "Sharrow, C",
}

TOURNAMENTS = {
    "df2026": {
        "name": "Rocky Bayou Deep Freeze 2026",
        "ggid": "DF2026",
        "slug": "df2026",
        "data_dir": "data/tournaments/df2026",
        # Direct results page URL (GGID redirect lands on tee sheet, not results)
        "results_page_url": "https://www.golfgenius.com/pages/12437492655942813923",
        # Deep Freeze tournament spec ID (from the results widget iframe)
        "tournament_spec_id": "12437492840592853476",
        "tee_sheet_widget_url": (
            "https://www.golfgenius.com/leagues/12437492516591258004"
            "/widgets/next_round?page_id=12437492657117219044&shared=false"
        ),
        "rounds": [
            {"label": "R1", "format": "best_ball", "description": "Two Man Best Ball"},
            {"label": "R2", "format": "alt_shot", "description": "Alternating Shot"},
        ],
        "archive_url": None,
    }
}


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------

def _data_path(slug: str) -> str:
    """Return the absolute path to a tournament's data directory."""
    cfg = TOURNAMENTS.get(slug)
    if not cfg:
        return ""
    return os.path.join(app.root_path, cfg["data_dir"])


def _json_path(slug: str) -> str:
    return os.path.join(_data_path(slug), "tournament_data.json")


def _load_tournament_data(slug: str) -> dict | None:
    """Load tournament_data.json for the given slug, or None if not scraped yet."""
    path = _json_path(slug)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _format_scraped_at(iso_str: str) -> str:
    """Convert ISO timestamp to a friendly local string."""
    try:
        dt = datetime.fromisoformat(iso_str)
        return dt.strftime("%b %d, %Y %I:%M %p UTC")
    except Exception:
        return iso_str


def _enrich_tournament_list() -> list[dict]:
    """
    Build a list of tournament dicts with live status pulled from saved JSON files.
    Used by the /tournaments list page.
    """
    result = []
    for slug, cfg in TOURNAMENTS.items():
        data = _load_tournament_data(slug)
        entry = dict(cfg)  # copy config
        if data is None:
            entry["ui_status"] = "not_scraped"
            entry["scraped_at_display"] = None
            entry["team_count"] = 0
        else:
            entry["ui_status"] = data.get("status", "pre_tournament")
            raw_ts = data.get("scraped_at", "")
            entry["scraped_at_display"] = _format_scraped_at(raw_ts) if raw_ts else None
            entry["team_count"] = len(data.get("teams", []))
        result.append(entry)
    return result


def _build_leaderboard(teams: list[dict]) -> list[dict]:
    """
    Build a sorted leaderboard from the teams list.
    Sorts by total net score (lowest first); teams with no scores go last.
    """
    rows = []
    for team in teams:
        rounds = team.get("rounds", {})
        r1 = rounds.get("R1", {})
        r2 = rounds.get("R2", {})
        r1_net = r1.get("net_total") if r1 else None
        r1_gross = r1.get("gross_total") if r1 else None
        r2_net = r2.get("net_total") if r2 else None
        r2_gross = r2.get("gross_total") if r2 else None

        totals = [s for s in [r1_net, r2_net] if s is not None]
        total_net = sum(totals) if totals else None

        rows.append({
            "pos": team.get("pos", "—"),
            "team_name": team.get("team_name", "Unknown"),
            "players": team.get("players", []),
            "r1_net": r1_net,
            "r1_gross": r1_gross,
            "r2_net": r2_net,
            "r2_gross": r2_gross,
            "total_net": total_net,
        })

    # Sort: teams with a total go first (ascending), then None teams
    rows.sort(key=lambda r: (r["total_net"] is None, r["total_net"] if r["total_net"] is not None else 9999))
    return rows


_FLIGHT_ORDER = ["BLUE", "WHITE", "WHITE/GOLD", "GOLD"]
_FLIGHT_COLORS = {
    "BLUE":       ("primary",  "white"),
    "WHITE":      ("light",    "dark"),
    "WHITE/GOLD": ("warning",  "dark"),
    "GOLD":       ("warning",  "dark"),
}


def _build_tee_sheet(raw: dict) -> list[dict]:
    """
    Convert raw tee_sheet dict (keyed R1/R2) into a list of round dicts,
    each with flights grouped in Blue → White → White/Gold → Gold order.
    """
    result = []
    for round_key in sorted(raw.keys()):
        rdata = raw[round_key]
        foursomes = rdata.get("foursomes", [])

        by_flight: dict[str, list] = {}
        for fs in foursomes:
            teams = fs.get("teams", [])
            primary = teams[0].get("flight_short", "OTHER") if teams else "OTHER"
            by_flight.setdefault(primary, []).append(fs)

        ordered_flights = []
        for fname in _FLIGHT_ORDER:
            if fname in by_flight:
                bs_cls, text_cls = _FLIGHT_COLORS.get(fname, ("secondary", "white"))
                ordered_flights.append({
                    "name": fname,
                    "bs_class": bs_cls,
                    "text_class": text_cls,
                    "foursomes": by_flight[fname],
                })
        # Any unexpected flights last
        for fname, ffs in by_flight.items():
            if fname not in _FLIGHT_ORDER:
                ordered_flights.append({
                    "name": fname,
                    "bs_class": "secondary",
                    "text_class": "white",
                    "foursomes": ffs,
                })

        result.append({
            "key": round_key,
            "label": rdata.get("label", round_key),
            "flights": ordered_flights,
            "total_foursomes": len(foursomes),
        })
    return result


def _compute_hole_averages(teams: list[dict], round_label: str) -> list[float | None]:
    """Return average net score per hole for a given round across all teams."""
    hole_totals: dict[int, list[int]] = {}
    for team in teams:
        scores = team.get("rounds", {}).get(round_label, {}).get("scores", [])
        for i, score in enumerate(scores):
            if score is not None:
                hole_totals.setdefault(i, []).append(score)

    if not hole_totals:
        return []

    max_hole = max(hole_totals.keys()) + 1
    averages = []
    for i in range(max_hole):
        vals = hole_totals.get(i, [])
        averages.append(round(sum(vals) / len(vals), 2) if vals else None)
    return averages


def _wb_normalize_players(players: list[dict]) -> list[dict]:
    for p in players:
        p["name"] = PLAYER_ALIASES.get(p["name"], p["name"])
    seen: set[str] = set()
    deduped = []
    for p in players:
        if p["name"] not in seen:
            seen.add(p["name"])
            deduped.append(p)
    return deduped


def _wb_cached_rounds() -> list[dict]:
    WB_DATA_DIR.mkdir(parents=True, exist_ok=True)
    rounds = []
    for f in sorted(WB_DATA_DIR.glob("scores_*.json"), reverse=True):
        value = f.stem.replace("scores_", "")
        try:
            data = json.loads(f.read_text())
            label = data[0].get("round_label", value) if data else value
        except Exception:
            label = value
        rounds.append({"label": label, "value": value})
    return rounds


def _wb_serialize_wheels(wheels) -> list[dict]:
    out = []
    for w in wheels:
        matches = []
        for m in w.matches:
            s1 = m.side1 if isinstance(m.side1, str) else " / ".join(m.side1)
            s2 = m.side2 if isinstance(m.side2, str) else " / ".join(m.side2)
            matches.append({
                "label":          m.label,
                "side1":          s1,
                "side2":          s2,
                "holes_won_1":    m.holes_won_1,
                "holes_won_2":    m.holes_won_2,
                "holes_halved":   m.holes_halved,
                "dollars_1":      round(m.dollars_1, 2),
                "dollars_2":      round(m.dollars_2, 2),
                "hole_results_1": m.hole_results_1,
            })
        out.append({
            "team1":          w.team1,
            "team2":          w.team2,
            "team1_label":    w.team1_label,
            "team2_label":    w.team2_label,
            "team1_total":    round(w.team1_total_dollars, 2),
            "team2_total":    round(w.team2_total_dollars, 2),
            "player_dollars": {k: round(v, 2) for k, v in w.player_dollars.items()},
            "matches":        matches,
        })
    return out


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/tournaments")
def tournament_list():
    tournaments = _enrich_tournament_list()
    return render_template("tournaments/list.html", tournaments=tournaments)


@app.route("/tournaments/<slug>")
def tournament_dashboard(slug: str):
    cfg = TOURNAMENTS.get(slug)
    if not cfg:
        flash(f"Tournament '{slug}' not found.", "danger")
        return redirect(url_for("tournament_list"))

    data = _load_tournament_data(slug)

    if data is None:
        return render_template(
            "tournaments/dashboard.html",
            cfg=cfg,
            data=None,
            status="not_scraped",
            leaderboard=[],
            hole_avgs_r1=[],
            hole_avgs_r2=[],
            scraped_at_display=None,
            tee_sheet=[],
        )

    status = data.get("status", "pre_tournament")
    teams = data.get("teams", [])
    leaderboard = _build_leaderboard(teams)
    hole_avgs_r1 = _compute_hole_averages(teams, "R1")
    hole_avgs_r2 = _compute_hole_averages(teams, "R2")
    raw_ts = data.get("scraped_at", "")
    scraped_at_display = _format_scraped_at(raw_ts) if raw_ts else None
    tee_sheet = _build_tee_sheet(data.get("tee_sheet", {}))

    return render_template(
        "tournaments/dashboard.html",
        cfg=cfg,
        data=data,
        status=status,
        leaderboard=leaderboard,
        hole_avgs_r1=hole_avgs_r1,
        hole_avgs_r2=hole_avgs_r2,
        scraped_at_display=scraped_at_display,
        tee_sheet=tee_sheet,
    )


@app.route("/tournaments/<slug>/scrape", methods=["POST"])
def tournament_scrape(slug: str):
    """Trigger a scrape for the tournament and redirect back to the dashboard."""
    cfg = TOURNAMENTS.get(slug)
    if not cfg:
        flash(f"Tournament '{slug}' not found.", "danger")
        return redirect(url_for("tournament_list"))

    # Import here to avoid loading Playwright at startup
    from scrapers.tournament_scraper import run_scrape

    data_dir = os.path.join(app.root_path, cfg["data_dir"])
    try:
        result = run_scrape(cfg, data_dir)
        team_count = len(result.get("teams", []))
        status = result.get("status", "unknown")
        flash(
            f"Scrape complete! Status: {status.replace('_', ' ').title()}. "
            f"{team_count} team(s) found.",
            "success",
        )
    except Exception as e:
        flash(f"Scrape failed: {e}", "danger")

    return redirect(url_for("tournament_dashboard", slug=slug))


@app.route("/tournaments/<slug>/status")
def tournament_status(slug: str):
    """JSON status endpoint."""
    cfg = TOURNAMENTS.get(slug)
    if not cfg:
        return jsonify({"error": "Tournament not found"}), 404

    data = _load_tournament_data(slug)
    if data is None:
        return jsonify({"status": "not_scraped"})

    return jsonify({
        "status": data.get("status", "pre_tournament"),
        "scraped_at": data.get("scraped_at"),
        "team_count": len(data.get("teams", [])),
        "tournament_name": data.get("tournament_name"),
        "source_url": data.get("source_url"),
    })


# ---------------------------------------------------------------------------
# Template filters
# ---------------------------------------------------------------------------

@app.template_filter("hi_display")
def hi_display(value):
    """Format a handicap index for display.
    Positive values (normal HI) → '12.8'
    Negative values (plus-handicap, better than scratch) → '+1.5'
    None → '—'
    """
    if value is None:
        return "—"
    try:
        v = float(value)
        if v < 0:
            return f"+{abs(v):.1f}"
        return f"{v:.1f}"
    except (TypeError, ValueError):
        return str(value)


@app.template_filter("score_class")
def score_class(value):
    """Return Bootstrap/custom CSS class for a golf score (relative to par)."""
    if value is None:
        return ""
    try:
        v = int(value)
        if v < 0:
            return "score-under"
        if v > 0:
            return "score-over"
        return "score-even"
    except (TypeError, ValueError):
        return ""


@app.template_filter("format_score")
def format_score(value):
    """Format a golf score: +2, -3, E, or just the number if not relative."""
    if value is None:
        return "—"
    try:
        v = int(value)
        if v > 0:
            return f"+{v}"
        if v == 0:
            return "E"
        return str(v)
    except (TypeError, ValueError):
        return str(value)


@app.template_filter("status_badge")
def status_badge(status: str) -> str:
    """Return a Bootstrap badge HTML string for a tournament status."""
    mapping = {
        "not_scraped": ("secondary", "Not Yet Scraped"),
        "pre_tournament": ("warning", "Pre-Tournament"),
        "in_progress": ("primary", "In Progress"),
        "complete": ("success", "Complete"),
    }
    cls, label = mapping.get(status, ("secondary", status.replace("_", " ").title()))
    return f'<span class="badge bg-{cls}">{label}</span>'


# ---------------------------------------------------------------------------
# Wheel Bet routes
# ---------------------------------------------------------------------------

@app.route("/wheel-bet/")
def wb_index():
    return render_template("wheel_bet/index.html", cached_rounds=_wb_cached_rounds())


@app.route("/wheel-bet/fetch_rounds")
def wb_fetch_rounds():
    import asyncio
    from scrapers.wheel_bet_scraper import get_available_rounds
    try:
        rounds = asyncio.run(get_available_rounds())
        return {"rounds": rounds}
    except Exception as exc:
        return {"error": str(exc)}, 500


@app.route("/wheel-bet/scrape", methods=["POST"])
def wb_scrape():
    import asyncio, traceback
    from scrapers.wheel_bet_scraper import scrape_round
    round_value = request.form.get("round_value", "").strip()
    round_label = request.form.get("round_label", round_value).strip()
    if not round_value:
        return redirect(url_for("wb_index"))
    try:
        players = asyncio.run(scrape_round(round_value))
        for p in players:
            p["round_label"] = round_label
        WB_DATA_DIR.mkdir(parents=True, exist_ok=True)
        cache = WB_DATA_DIR / f"scores_{round_value}.json"
        cache.write_text(json.dumps(players, indent=2))
    except Exception as exc:
        err = traceback.format_exc()
        return render_template(
            "wheel_bet/index.html",
            cached_rounds=_wb_cached_rounds(),
            error=f"Scrape failed: {exc}\n\n{err}",
        ), 500
    return redirect(url_for("wb_dashboard", round_value=round_value))


@app.route("/wheel-bet/dashboard/<round_value>", methods=["GET", "POST"])
def wb_dashboard(round_value: str):
    from calculators.wheel_bet import compute_wheel
    cache = WB_DATA_DIR / f"scores_{round_value}.json"
    if not cache.exists():
        return render_template(
            "wheel_bet/index.html",
            cached_rounds=_wb_cached_rounds(),
            error=f"No data for round {round_value!r}. Scrape it first.",
        )

    players = _wb_normalize_players(json.loads(cache.read_text()))
    round_label = players[0].get("round_label", round_value) if players else round_value

    for p in players:
        gs = p.get("gross_scores") or []
        ns = p.get("net_scores") or []
        p["handicap"] = sum(gs) - sum(ns)

    all_players_hcp = [{"name": p["name"], "handicap": p["handicap"]} for p in players]
    all_names = [p["name"] for p in players]

    mode      = request.values.get("mode", "net")
    dollars   = float(request.values.get("dollars", "1"))
    team_size = int(request.values.get("team_size", "3"))
    if mode not in ("gross", "net"):
        mode = "net"
    if team_size not in (2, 3, 4):
        team_size = 3
    dollars = max(0.01, min(dollars, 1000))

    team_a = request.values.getlist("team_a")
    team_b = request.values.getlist("team_b")
    team_c = request.values.getlist("team_c")
    team_d = request.values.getlist("team_d")

    all_teams = [("A", team_a), ("B", team_b), ("C", team_c), ("D", team_d)]
    active_teams = [(lbl, t) for lbl, t in all_teams if t]

    result = None
    error  = None

    if len(active_teams) >= 2:
        for lbl, team in active_teams:
            if len(team) != team_size:
                error = f"Team {lbl} needs exactly {team_size} players."
                break
        if not error:
            all_selected = [p for _, t in active_teams for p in t]
            if len(all_selected) != len(set(all_selected)):
                error = "A player cannot be on more than one team."
        if not error:
            score_key = "gross_scores" if mode == "gross" else "net_scores"
            scores = {p["name"]: p[score_key] for p in players}
            missing = [n for n in all_selected if n not in scores]
            if missing:
                error = f"Players not found in score data: {missing}"
            else:
                matchups = []
                player_totals = {}
                for (la, ta), (lb, tb) in combinations(active_teams, 2):
                    w = compute_wheel(ta, tb, scores, dollars, mode)
                    ser = _wb_serialize_wheels([w])[0]
                    matchups.append({
                        "label":          f"Team {la} vs Team {lb}",
                        "team_a_name":    f"Team {la}",
                        "team_b_name":    f"Team {lb}",
                        "team_a_players": list(ta),
                        "team_b_players": list(tb),
                        "team_a_total":   ser["team1_total"],
                        "team_b_total":   ser["team2_total"],
                        "player_dollars": ser["player_dollars"],
                        "matches":        ser["matches"],
                    })
                    for name, amt in ser["player_dollars"].items():
                        player_totals[name] = player_totals.get(name, 0.0) + amt

                sc_players = []
                for lbl, team in active_teams:
                    team_rows = []
                    for name in team:
                        sc = scores[name]
                        team_rows.append({
                            "name": name, "team": lbl,
                            "scores": sc,
                            "front9": sum(sc[:9]), "back9": sum(sc[9:]), "total": sum(sc),
                            "is_bb_row": False,
                        })
                    for h in range(18):
                        best = min(r["scores"][h] for r in team_rows)
                        for r in team_rows:
                            r.setdefault("is_best", []).append(r["scores"][h] == best)
                    sc_players.extend(team_rows)
                    bb = [min(r["scores"][h] for r in team_rows) for h in range(18)]
                    sc_players.append({
                        "name": "Best Ball", "team": lbl,
                        "scores": bb,
                        "front9": sum(bb[:9]), "back9": sum(bb[9:]), "total": sum(bb),
                        "is_best": [False] * 18, "is_bb_row": True,
                    })

                sc_matchups = []
                for (la, ta), (lb, tb) in combinations(active_teams, 2):
                    holes, running, running_list = [], 0, []
                    for h in range(18):
                        bb1 = min(scores[p][h] for p in ta)
                        bb2 = min(scores[p][h] for p in tb)
                        if bb1 < bb2:   holes.append(1);  running += 1
                        elif bb2 < bb1: holes.append(-1); running -= 1
                        else:           holes.append(0)
                        running_list.append(running)
                    sc_matchups.append({
                        "label": f"Team {la} vs Team {lb}",
                        "team_a": la, "team_b": lb,
                        "holes": holes,
                        "running": running_list,
                        "final": running,
                        "dollars_total": round(running * dollars, 2),
                    })

                result = {
                    "active_teams":  active_teams,
                    "player_totals": {k: round(v, 2) for k, v in player_totals.items()},
                    "matchups":      matchups,
                    "scorecard":     {"players": sc_players, "matchups": sc_matchups},
                }

    all_player_scores = [
        {"name": p["name"], "gross_scores": p.get("gross_scores", []), "net_scores": p.get("net_scores", [])}
        for p in players
    ]

    return render_template(
        "wheel_bet/dashboard.html",
        round_value=round_value,
        round_label=round_label,
        all_names=all_names,
        all_players_hcp=all_players_hcp,
        all_player_scores=all_player_scores,
        mode=mode,
        dollars=dollars,
        team_size=team_size,
        team_a=team_a,
        team_b=team_b,
        team_c=team_c,
        team_d=team_d,
        result=result,
        error=error,
    )


@app.route("/wheel-bet/scrape-all-stream")
def wb_scrape_all_stream():
    import queue, threading
    from flask import stream_with_context
    from scrapers.wheel_bet_scraper import scrape_all_rounds
    q: queue.Queue = queue.Queue()
    def run():
        def on_progress(event):
            q.put(event)
        try:
            asyncio.run(scrape_all_rounds(on_progress))
            q.put({"type": "complete"})
        except Exception as exc:
            q.put({"type": "fatal_error", "error": str(exc)})
    threading.Thread(target=run, daemon=True).start()
    @stream_with_context
    def generate():
        while True:
            event = q.get()
            yield f"data: {json.dumps(event)}\n\n"
            if event["type"] in ("complete", "fatal_error"):
                break
    return app.response_class(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/wheel-bet/pair-history")
def wb_pair_history():
    from collections import defaultdict
    p1 = request.args.get("p1", "").strip()
    p2 = request.args.get("p2", "").strip()
    cached = _wb_cached_rounds()

    round_data = []
    all_names_set: set[str] = set()
    for r in cached:
        try:
            data = json.loads((WB_DATA_DIR / f"scores_{r['value']}.json").read_text())
            def _valid(p):
                ns = p.get("net_scores", [])
                gs = p.get("gross_scores", [])
                return (len(ns) == 18 and len(gs) == 18
                        and all(v is not None for v in ns)
                        and all(v is not None for v in gs))
            by_name = {p["name"]: p for p in _wb_normalize_players(data) if _valid(p)}
            round_data.append({"label": r["label"], "by_name": by_name})
            all_names_set.update(by_name.keys())
        except Exception:
            pass

    history = []
    if p1 and p2:
        for rd in reversed(round_data):
            by_name = rd["by_name"]
            if p1 not in by_name or p2 not in by_name:
                continue
            s1, s2 = by_name[p1], by_name[p2]
            net_bb   = [min(s1["net_scores"][h],   s2["net_scores"][h])   for h in range(18)]
            gross_bb = [min(s1["gross_scores"][h], s2["gross_scores"][h]) for h in range(18)]
            history.append({
                "label":     rd["label"],
                "net_f9":    sum(net_bb[:9]),
                "net_b9":    sum(net_bb[9:]),
                "net_tot":   sum(net_bb),
                "gross_f9":  sum(gross_bb[:9]),
                "gross_b9":  sum(gross_bb[9:]),
                "gross_tot": sum(gross_bb),
                "net_bb":    net_bb,
                "gross_bb":  gross_bb,
                "p1_net":    s1["net_scores"],
                "p2_net":    s2["net_scores"],
                "p1_gross":  s1["gross_scores"],
                "p2_gross":  s2["gross_scores"],
            })

    pair_net_rounds:   dict[tuple, list] = defaultdict(list)
    pair_gross_rounds: dict[tuple, list] = defaultdict(list)
    for rd in round_data:
        players_list = list(rd["by_name"].values())
        for i in range(len(players_list)):
            for j in range(i + 1, len(players_list)):
                s1, s2 = players_list[i], players_list[j]
                key = tuple(sorted([s1["name"], s2["name"]]))
                pair_net_rounds[key].append((
                    rd["label"],
                    sum(min(s1["net_scores"][h], s2["net_scores"][h]) for h in range(18))
                ))
                pair_gross_rounds[key].append((
                    rd["label"],
                    sum(min(s1["gross_scores"][h], s2["gross_scores"][h]) for h in range(18))
                ))

    def _rank(pair_rounds_dict):
        rows = []
        for k, rounds in pair_rounds_dict.items():
            scores_list = [r[1] for r in rounds]
            best = min(rounds, key=lambda x: x[1])
            rows.append({
                "p1": k[0], "p2": k[1],
                "avg": round(sum(scores_list) / len(scores_list), 1),
                "rounds": len(scores_list),
                "best": best[1],
                "best_label": best[0],
            })
        rows.sort(key=lambda x: x["avg"])
        return rows

    def _best_single_rounds(pair_rounds_dict):
        all_rounds = []
        for k, rounds in pair_rounds_dict.items():
            for label, score in rounds:
                all_rounds.append({"p1": k[0], "p2": k[1], "label": label,
                                   "score": score, "rounds": len(rounds)})
        all_rounds.sort(key=lambda x: x["score"])
        return all_rounds

    net_ranking        = _rank(pair_net_rounds)
    gross_ranking      = _rank(pair_gross_rounds)
    net_best_rounds    = _best_single_rounds(pair_net_rounds)
    gross_best_rounds  = _best_single_rounds(pair_gross_rounds)

    return render_template(
        "wheel_bet/pair_history.html",
        p1=p1, p2=p2,
        all_names=sorted(all_names_set),
        history=history,
        cached_count=len(cached),
        net_ranking=net_ranking,
        gross_ranking=gross_ranking,
        net_best_rounds=net_best_rounds,
        gross_best_rounds=gross_best_rounds,
        total_pairs=len(net_ranking),
    )


# ---------------------------------------------------------------------------
# Player Standings routes
# ---------------------------------------------------------------------------

@app.route("/player-standings/")
def ps_index():
    data = None
    if PS_DATA_FILE.exists():
        try:
            data = json.loads(PS_DATA_FILE.read_text())
        except Exception:
            data = None
    return render_template("player_standings/index.html", data=data)


@app.route("/player-standings/scrape-stream")
def ps_scrape_stream():
    import queue, threading
    from flask import stream_with_context
    from scrapers.player_standings_scraper import scrape_player_standings
    q: queue.Queue = queue.Queue()

    def run():
        def on_progress(event):
            q.put(event)
        try:
            asyncio.run(scrape_player_standings(on_progress))
        except Exception as exc:
            q.put({"type": "fatal_error", "error": str(exc)})

    threading.Thread(target=run, daemon=True).start()

    @stream_with_context
    def generate():
        while True:
            event = q.get()
            yield f"data: {json.dumps(event)}\n\n"
            if event["type"] in ("complete", "fatal_error"):
                break

    return app.response_class(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Tee Sheet Optimizer helpers
# ---------------------------------------------------------------------------

def _optimize_foursomes(players: list[dict], group_size: int = 4) -> list[dict]:
    """
    Partition players into balanced groups using a snake-draft algorithm.

    Players are sorted by handicap_index ascending (best = lowest first).
    The snake draft provably minimises average-HI spread across groups when
    N is divisible by group_size; it stays near-optimal for other cases.

    Players with no HI are appended to groups last (in round-robin order).

    Returns a list of group dicts:
      {group_num, players, avg_hi, hi_range, has_unknown_hi}
    """
    with_hi    = [p for p in players if p.get("handicap_index") is not None]
    without_hi = [p for p in players if p.get("handicap_index") is None]

    with_hi.sort(key=lambda p: p["handicap_index"])

    n = len(players)
    k = max(1, (n + group_size - 1) // group_size)  # ceiling division → number of groups

    groups: list[list[dict]] = [[] for _ in range(k)]

    # Snake draft for players that have a handicap index
    direction = 1
    idx = 0
    for player in with_hi:
        groups[idx].append(player)
        idx += direction
        if idx >= k:
            idx = k - 1
            direction = -1
        elif idx < 0:
            idx = 0
            direction = 1

    # Append unknown-HI players round-robin
    for i, player in enumerate(without_hi):
        groups[i % k].append(player)

    result = []
    for i, grp in enumerate(groups):
        his = [p["handicap_index"] for p in grp if p.get("handicap_index") is not None]
        avg_hi   = round(sum(his) / len(his), 1) if his else None
        total_hi = round(sum(his), 1) if his else None
        hi_range = round(max(his) - min(his), 1) if len(his) > 1 else 0.0
        result.append({
            "group_num":      i + 1,
            "players":        grp,
            "avg_hi":         avg_hi,
            "total_hi":       total_hi,
            "hi_range":       hi_range,
            "has_unknown_hi": any(p.get("handicap_index") is None for p in grp),
        })
    return result


# ---------------------------------------------------------------------------
# Tee Sheet Optimizer routes
# ---------------------------------------------------------------------------

@app.route("/tee-optimizer/")
def to_index():
    data = None
    groups = []
    group_size = int(request.args.get("group_size", "4"))
    if group_size not in (2, 3, 4, 5):
        group_size = 4

    if TO_DATA_FILE.exists():
        try:
            data = json.loads(TO_DATA_FILE.read_text())
        except Exception:
            data = None

    if data and data.get("players"):
        groups = _optimize_foursomes(data["players"], group_size)

    # Spread stats
    avgs = [g["avg_hi"] for g in groups if g["avg_hi"] is not None]
    spread = round(max(avgs) - min(avgs), 1) if len(avgs) > 1 else 0.0

    return render_template(
        "tee_optimizer/index.html",
        data=data,
        groups=groups,
        group_size=group_size,
        spread=spread,
    )


@app.route("/tee-optimizer/scrape-stream")
def to_scrape_stream():
    import queue, threading
    from flask import stream_with_context
    from scrapers.tee_optimizer_scraper import scrape_tee_optimizer

    q: queue.Queue = queue.Queue()

    def run():
        def on_progress(event):
            q.put(event)
        try:
            asyncio.run(scrape_tee_optimizer(on_progress))
        except Exception as exc:
            q.put({"type": "fatal_error", "error": str(exc)})

    threading.Thread(target=run, daemon=True).start()

    @stream_with_context
    def generate():
        while True:
            event = q.get()
            yield f"data: {json.dumps(event)}\n\n"
            if event["type"] in ("complete", "fatal_error"):
                break

    return app.response_class(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
