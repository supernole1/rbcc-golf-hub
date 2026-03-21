"""
Wheel bet calculator — pure logic, no I/O.

Wheel bet rules:
  • Pick 6 players → split into Team1 (3) vs Team2 (3)
  • 10 bets per split:
      - 9 individual 2-man matches (each T1 player vs each T2 player, 3×3)
      - 1 team best-ball match (min(T1 hole scores) vs min(T2 hole scores))
  • Match play: compare scores hole-by-hole; lower score wins the hole
  • Tie on a hole = halved (no $ changes hands)
  • $ per hole is configurable (default $1)
  • Separate gross and net computations
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from math import comb
from typing import Literal

DOLLARS_PER_HOLE: float = 1.0
HOLES = 18


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class MatchResult:
    side1: str | list[str]
    side2: str | list[str]
    holes_won_1: int
    holes_won_2: int
    holes_halved: int
    dollars_1: float   # net winnings for side1 (positive = won)
    dollars_2: float   # net winnings for side2
    hole_results_1: list[str] = field(default_factory=list)  # 'W'/'L'/'H' per hole for side1

    @property
    def label(self) -> str:
        s1 = self.side1 if isinstance(self.side1, str) else " / ".join(self.side1)
        s2 = self.side2 if isinstance(self.side2, str) else " / ".join(self.side2)
        return f"{s1} vs {s2}"

    def result_str(self, side: int = 1) -> str:
        """Human-readable result: e.g. '+$3 (W10 L5 H3)'"""
        dollars = self.dollars_1 if side == 1 else self.dollars_2
        won = self.holes_won_1 if side == 1 else self.holes_won_2
        lost = self.holes_won_2 if side == 1 else self.holes_won_1
        sign = "+" if dollars >= 0 else ""
        return f"{sign}${dollars:.2f} (W{won} L{lost} H{self.holes_halved})"


@dataclass
class WheelResult:
    team1: list[str]
    team2: list[str]
    matches: list[MatchResult]        # 10 bets
    player_dollars: dict             # {name: individual net $}
    team1_total_dollars: float
    team2_total_dollars: float
    mode: str = "net"

    @property
    def team1_label(self) -> str:
        return " / ".join(self.team1)

    @property
    def team2_label(self) -> str:
        return " / ".join(self.team2)


# ── Core functions ────────────────────────────────────────────────────────────

def best_ball_hole(team: list[str], scores: dict[str, list[int]], hole: int) -> int:
    """Return the best (lowest) score among team members on a 0-indexed hole."""
    return min(scores[p][hole] for p in team)


def play_match(
    p1: str,
    p2: str,
    scores: dict[str, list[int]],
    dollars_per_hole: float = DOLLARS_PER_HOLE,
) -> MatchResult:
    """
    18-hole individual match play between two players.
    Compares scores[p1][hole] vs scores[p2][hole] for each hole.
    """
    won_1 = won_2 = halved = 0
    hole_res: list[str] = []
    for h in range(HOLES):
        s1, s2 = scores[p1][h], scores[p2][h]
        if s1 < s2:
            won_1 += 1; hole_res.append('W')
        elif s2 < s1:
            won_2 += 1; hole_res.append('L')
        else:
            halved += 1; hole_res.append('H')

    dollars_1 = (won_1 - won_2) * dollars_per_hole
    return MatchResult(
        side1=p1,
        side2=p2,
        holes_won_1=won_1,
        holes_won_2=won_2,
        holes_halved=halved,
        dollars_1=dollars_1,
        dollars_2=-dollars_1,
        hole_results_1=hole_res,
    )


def play_team_match(
    team1: list[str],
    team2: list[str],
    scores: dict[str, list[int]],
    dollars_per_hole: float = DOLLARS_PER_HOLE,
) -> MatchResult:
    """
    Best-ball team match: min(team1 scores) vs min(team2 scores) each hole.
    """
    won_1 = won_2 = halved = 0
    hole_res: list[str] = []
    for h in range(HOLES):
        bb1 = best_ball_hole(team1, scores, h)
        bb2 = best_ball_hole(team2, scores, h)
        if bb1 < bb2:
            won_1 += 1; hole_res.append('W')
        elif bb2 < bb1:
            won_2 += 1; hole_res.append('L')
        else:
            halved += 1; hole_res.append('H')

    dollars_1 = (won_1 - won_2) * dollars_per_hole
    return MatchResult(
        side1=list(team1),
        side2=list(team2),
        holes_won_1=won_1,
        holes_won_2=won_2,
        holes_halved=halved,
        dollars_1=dollars_1,
        dollars_2=-dollars_1,
        hole_results_1=hole_res,
    )


def compute_wheel(
    team1: list[str],
    team2: list[str],
    scores: dict[str, list[int]],
    dollars_per_hole: float = DOLLARS_PER_HOLE,
    mode: str = "net",
) -> WheelResult:
    """
    Compute all 10 bets for one 3v3 split.
    Returns a WheelResult with the 9 individual matches + 1 team match.
    """
    matches: list[MatchResult] = []

    # 9 individual matches (3×3 round-robin)
    for p1 in team1:
        for p2 in team2:
            matches.append(play_match(p1, p2, scores, dollars_per_hole))

    # 1 team best-ball match
    team_match = play_team_match(team1, team2, scores, dollars_per_hole)
    matches.append(team_match)

    # Per-player earnings:
    #   individual: N matches each (one vs each opponent)
    #   team match: split equally among teammates
    n = len(team1)
    n_individual = n * n
    team_share = team_match.dollars_1 / n
    player_dollars: dict[str, float] = {}
    for p1 in team1:
        indiv = sum(m.dollars_1 for m in matches[:n_individual] if m.side1 == p1)
        player_dollars[p1] = indiv + team_share
    for p2 in team2:
        indiv = sum(m.dollars_2 for m in matches[:n_individual] if m.side2 == p2)
        player_dollars[p2] = indiv + (-team_share)

    t1_total = sum(player_dollars[p] for p in team1)
    t2_total = sum(player_dollars[p] for p in team2)

    return WheelResult(
        team1=list(team1),
        team2=list(team2),
        matches=matches,
        player_dollars=player_dollars,
        team1_total_dollars=t1_total,
        team2_total_dollars=t2_total,
        mode=mode,
    )


def all_splits(group: tuple, team_size: int) -> list[tuple[tuple, tuple]]:
    """
    Return all unique NvN splits of 2*N players.
    C(2N,N)/2 unique splits (avoid double-counting mirror).
    """
    group = list(group)
    splits = []
    seen = set()
    for combo in combinations(group, team_size):
        rest = tuple(p for p in group if p not in combo)
        key = (tuple(sorted(combo)), tuple(sorted(rest)))
        key_rev = (key[1], key[0])
        if key not in seen and key_rev not in seen:
            seen.add(key)
            splits.append((combo, rest))
    return splits


def all_wheels(
    players: list[dict],
    mode: Literal["gross", "net"] = "net",
    dollars_per_hole: float = DOLLARS_PER_HOLE,
    team_size: int = 3,
) -> list[WheelResult]:
    """
    Enumerate C(n, 2*team_size) player groups, then all splits per group.
    Returns every WheelResult.

    Args:
        players: list of {"name": str, "gross_scores": [...], "net_scores": [...]}
        mode: "gross" or "net"
        dollars_per_hole: bet size per hole
        team_size: players per team (2, 3, or 4)
    """
    score_key = "gross_scores" if mode == "gross" else "net_scores"
    scores = {p["name"]: p[score_key] for p in players}
    names = [p["name"] for p in players]

    results: list[WheelResult] = []
    for group in combinations(names, team_size * 2):
        for team1, team2 in all_splits(group, team_size):
            results.append(
                compute_wheel(list(team1), list(team2), scores, dollars_per_hole, mode)
            )

    return results


# ── Leaderboard helpers ───────────────────────────────────────────────────────

def player_leaderboard(wheels: list[WheelResult]) -> list[dict]:
    """
    Sum each player's $ winnings across all wheels they appear in.
    Returns list sorted by total dollars descending.
    """
    totals: dict[str, float] = {}
    appearances: dict[str, int] = {}

    for w in wheels:
        for name, dollars in w.player_dollars.items():
            totals[name] = totals.get(name, 0.0) + dollars
            appearances[name] = appearances.get(name, 0) + 1

    return sorted(
        [{"name": n, "total": totals[n], "appearances": appearances[n]} for n in totals],
        key=lambda x: x["total"],
        reverse=True,
    )


def team_leaderboard(wheels: list[WheelResult]) -> list[dict]:
    """
    Aggregate $ by unique 3-player team (regardless of which wheel).
    Returns list sorted by total dollars descending.
    """
    totals: dict[tuple, float] = {}
    counts: dict[tuple, int] = {}

    for w in wheels:
        for team, dollars in [
            (tuple(sorted(w.team1)), w.team1_total_dollars),
            (tuple(sorted(w.team2)), w.team2_total_dollars),
        ]:
            totals[team] = totals.get(team, 0.0) + dollars
            counts[team] = counts.get(team, 0) + 1

    return sorted(
        [
            {"team": list(t), "total": totals[t], "appearances": counts[t]}
            for t in totals
        ],
        key=lambda x: x["total"],
        reverse=True,
    )


# ── Standalone test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Generate synthetic 7-player data for a quick sanity check
    import random

    random.seed(42)
    n_players = 7
    fake_players = [
        {
            "name": f"Player {i+1}",
            "gross_scores": [random.randint(3, 7) for _ in range(18)],
            "net_scores": [random.randint(3, 6) for _ in range(18)],
        }
        for i in range(n_players)
    ]

    print(f"Players: {n_players}")
    print(f"C({n_players},6) groups = {comb(n_players, 6)}")
    print(f"Splits per group = 10")
    print(f"Total wheels = {comb(n_players, 6) * 10}")
    print()

    wheels = all_wheels(fake_players, mode="net")
    print(f"Computed {len(wheels)} wheel results")

    sample = wheels[0]
    print(f"\nSample wheel: {sample.team1_label} vs {sample.team2_label}")
    print(f"  Team1 total: ${sample.team1_total_dollars:.2f}")
    print(f"  Team2 total: ${sample.team2_total_dollars:.2f}")
    print(f"  Bets ({len(sample.matches)}):")
    for m in sample.matches:
        print(f"    {m.label}: {m.result_str(1)}")

    lb = player_leaderboard(wheels)
    print("\nPlayer leaderboard (net):")
    for rank, row in enumerate(lb, 1):
        print(f"  {rank}. {row['name']}: ${row['total']:.2f} ({row['appearances']} appearances)")
