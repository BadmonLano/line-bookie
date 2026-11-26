#!/usr/bin/env python3
"""
backtest_series.py — replay a real playoff series and compare it to jengine, game by game.

Runs on the bot box (needs ESPN network + the team folders). For two teams it:
  1. finds their playoff series from ESPN's postseason schedule (matched by opponent team id),
  2. pulls each game's real box score (final, starters, full player statlines),
  3. runs jengine.project_game on that matchup (correct venue, playoff-deflated), and
  4. prints a game-by-game table (actual vs projected + score-match%) plus series aggregates.

Writes the pull + comparison to kalshi/backtest/<a>_<b>_<season>.json (player_sim.py reads it).
READ-ONLY over the team folders.

Usage:
  python backtest_series.py <teamA> <teamB> [--season 2026] [--regular]
  # season = ENDING year (2025-26 -> 2026). --regular = raw reg-season ratings (no playoff deflation).
"""

import os
import sys
import json
import asyncio
from pathlib import Path

try:
    import httpx
except ImportError:
    print("httpx required: pip install httpx")
    sys.exit(1)

import jengine as sim   # Brain 1 engine (renamed from sim.py)
import teamabbr as TA

ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
BACKTEST_DIR = sim.KALSHI_DIR / "backtest"


# ── ESPN ─────────────────────────────────────────────────────────────────────
async def espn_get(path: str) -> dict:
    url = f"{ESPN_BASE}/{path}"
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            r = await client.get(url)
            if r.status_code == 200:
                return r.json()
            print(f"  espn non-200 ({r.status_code}) {path}")
    except Exception as e:
        print(f"  espn err {path}: {str(e)[:100]}")
    return {}


async def find_series(team_espn_id: str, opp_espn_id: str, season: int) -> list:
    """Postseason games between the two teams -> [{event_id, date}] in date order, matched by the
    OPPONENT's ESPN team id (exact) so abbrev variants never bite."""
    data = await espn_get(f"teams/{team_espn_id}/schedule?season={season}&seasontype=3")
    games = []
    for ev in (data.get("events") or []):
        comp = (ev.get("competitions") or [{}])[0]
        opp = None
        for c in (comp.get("competitors") or []):
            tid = str((c.get("team") or {}).get("id") or "")
            if tid and tid != str(team_espn_id):
                opp = tid
        if opp == str(opp_espn_id):
            games.append({"event_id": str(ev.get("id")), "date": ev.get("date")})
    games.sort(key=lambda g: g.get("date") or "")
    return games


def _num(x):
    try:
        return float(x) if x not in (None, "", "-") else None
    except (ValueError, TypeError):
        return None


def parse_summary(data: dict) -> dict:
    """ESPN game summary -> {date, home/away abbr+score, winner_abbr, starters, box}. Fail-soft."""
    out = {"home_abbr": None, "away_abbr": None, "home_score": None, "away_score": None,
           "winner_abbr": None, "date": None, "starters": {}, "box": {}}
    header = data.get("header") or {}
    comp = (header.get("competitions") or [{}])[0]
    out["date"] = comp.get("date")
    for c in (comp.get("competitors") or []):
        ab = (c.get("team") or {}).get("abbreviation")
        sc = _num(c.get("score"))
        if c.get("homeAway") == "home":
            out["home_abbr"], out["home_score"] = ab, sc
            if c.get("winner"):
                out["winner_abbr"] = ab
        elif c.get("homeAway") == "away":
            out["away_abbr"], out["away_score"] = ab, sc
            if c.get("winner"):
                out["winner_abbr"] = ab
    for tm in ((data.get("boxscore") or {}).get("players") or []):
        ab = (tm.get("team") or {}).get("abbreviation")
        stat_block = (tm.get("statistics") or [{}])[0]
        keys = stat_block.get("names") or stat_block.get("keys") or []
        rows, starters = [], []
        for a in (stat_block.get("athletes") or []):
            nm = (a.get("athlete") or {}).get("displayName")
            if not nm:
                continue
            vals = a.get("stats") or []
            rec = {"name": nm, "starter": bool(a.get("starter")), "dnp": bool(a.get("didNotPlay"))}
            for k, v in zip(keys, vals):
                rec[k] = v
            rows.append(rec)
            if rec["starter"]:
                starters.append(nm)
        out["box"][ab] = rows
        out["starters"][ab] = starters
    return out


# ── sim comparison ───────────────────────────────────────────────────────────
def _abbr_to_folder(cfg: dict) -> dict:
    ALIAS = {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO",
             "WAS": "WSH", "BKN": "BKN", "PHX": "PHX"}
    m = {}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            m[ab] = folder
            if ab in ALIAS:
                m[ALIAS[ab]] = folder
    TA.expand(m)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)
    return m


def compare_game(actual: dict, teams: dict, abbr2folder: dict, playoff: bool = True) -> dict:
    hf = abbr2folder.get((actual.get("home_abbr") or "").upper())
    af = abbr2folder.get((actual.get("away_abbr") or "").upper())
    if not hf or not af or hf not in teams or af not in teams:
        return {"error": f"could not map abbrs {actual.get('home_abbr')}/{actual.get('away_abbr')}"}
    try:
        proj = sim.project_game(teams[hf], teams[af], teams, neutral=False, playoff=playoff)
    except ValueError as e:
        return {"error": str(e)}
    hs, as_ = actual["home_score"], actual["away_score"]
    a_margin = (hs - as_) if None not in (hs, as_) else None
    a_total = (hs + as_) if None not in (hs, as_) else None
    a_winner = actual.get("winner_abbr")
    a_winner_folder = abbr2folder.get((a_winner or "").upper())
    proj_winner = hf if proj["margin"] > 0 else af
    hp_err = proj["pts_home"] - hs if hs is not None else None
    ap_err = proj["pts_away"] - as_ if as_ is not None else None
    match_pct = None
    if a_total:
        match_pct = round(max(0.0, 100.0 * (1.0 - (abs(hp_err) + abs(ap_err)) / a_total)), 1)
    return {
        "home": hf, "away": af,
        "actual": {"home_pts": hs, "away_pts": as_, "margin": a_margin,
                   "total": a_total, "winner": a_winner_folder},
        "proj": {"home_pts": proj["pts_home"], "away_pts": proj["pts_away"],
                 "margin": proj["margin"], "total": proj["total"],
                 "winner": proj_winner, "win_prob_home": proj["win_prob_home"]},
        "err": {
            "margin": round(proj["margin"] - a_margin, 1) if a_margin is not None else None,
            "total": round(proj["total"] - a_total, 1) if a_total is not None else None,
            "home_pts": round(hp_err, 1) if hp_err is not None else None,
            "away_pts": round(ap_err, 1) if ap_err is not None else None,
            "winner_correct": (proj_winner == a_winner_folder) if a_winner_folder else None,
            "match_pct": match_pct,
        },
        "starters": actual.get("starters"),
    }


def _series_aggregates(rows: list) -> dict:
    good = [r for r in rows if "err" in r and r["err"]["margin"] is not None]
    if not good:
        return {}
    n = len(good)
    mae_margin = sum(abs(r["err"]["margin"]) for r in good) / n
    mae_total = sum(abs(r["err"]["total"]) for r in good) / n
    bias_margin = sum(r["err"]["margin"] for r in good) / n
    bias_total = sum(r["err"]["total"] for r in good) / n
    wins = sum(1 for r in good if r["err"]["winner_correct"])
    matches = [r["err"]["match_pct"] for r in good if r["err"].get("match_pct") is not None]
    avg_match = round(sum(matches) / len(matches), 1) if matches else None
    return {"games": n, "winner_acc": f"{wins}/{n}", "winner_pct": round(100 * wins / n, 1),
            "avg_match_pct": avg_match,
            "mae_margin": round(mae_margin, 1), "mae_total": round(mae_total, 1),
            "bias_margin": round(bias_margin, 1), "bias_total": round(bias_total, 1)}


# ── driver ───────────────────────────────────────────────────────────────────
async def run(team_a: str, team_b: str, season: int, playoff: bool = True):
    cfg = sim.load_teams_config()
    if team_a not in cfg or team_b not in cfg:
        print(f"unknown team(s): {team_a}, {team_b}.")
        return 2
    teams = sim.load_league()
    for f in (team_a, team_b):
        if not teams[f].loaded:
            print(f"WARNING: {f} missing ratings - run team_tracker --playbook. sim will error on it.")
    ida, idb = str(cfg[team_a]["espn_team_id"]), str(cfg[team_b]["espn_team_id"])

    print(f"\nfinding {team_a} vs {team_b} postseason series (season {season})...")
    games = await find_series(ida, idb, season)
    if not games:
        print("no postseason games found between them (wrong season, or they didn't meet).")
        return 1
    print(f"found {len(games)} games. pulling box scores...\n")

    abbr2folder = _abbr_to_folder(cfg)
    actual_games, rows = [], []
    for i, g in enumerate(games, 1):
        data = await espn_get(f"summary?event={g['event_id']}")
        await asyncio.sleep(0.25)
        actual = parse_summary(data)
        actual["event_id"] = g["event_id"]
        actual_games.append(actual)
        cmp = compare_game(actual, teams, abbr2folder, playoff=playoff)
        cmp["game"] = i
        cmp["event_id"] = g["event_id"]
        cmp["date"] = (actual.get("date") or "")[:10]
        rows.append(cmp)

    _print_report(team_a, team_b, season, rows, playoff=playoff)

    BACKTEST_DIR.mkdir(parents=True, exist_ok=True)
    out_file = BACKTEST_DIR / f"{team_a}_{team_b}_{season}.json"
    out_file.write_text(json.dumps({
        "teams": [team_a, team_b], "season": season,
        "aggregates": _series_aggregates(rows),
        "games": rows, "actual_box": actual_games,
    }, indent=2), encoding="utf-8")
    print(f"\nsaved full pull + comparison -> {out_file}")
    return 0


def _print_report(team_a, team_b, season, rows, playoff=True):
    mode = "playoff-deflated" if playoff else "reg-season raw"
    print("=" * 74)
    print(f"  BACKTEST - {team_a} vs {team_b}  ({season} playoffs)   [sim: {mode}]")
    print("=" * 74)
    print(f"  {'G':<2} {'date':<11} {'matchup':<20} {'ACTUAL':<9} {'SIM':<9} "
          f"{'dMarg':>6} {'dTot':>6} {'W?':>3} {'match%':>7}")
    print("  " + "-" * 78)
    for r in rows:
        if "error" in r:
            print(f"  {r['game']:<2} {r.get('date',''):<11} [skip: {r['error']}]")
            continue
        a, p, e = r["actual"], r["proj"], r["err"]
        matchup = f"{r['away']}@{r['home']}"
        act = f"{a['away_pts']:.0f}-{a['home_pts']:.0f}"
        simsc = f"{p['away_pts']:.0f}-{p['home_pts']:.0f}"
        wq = "OK" if e["winner_correct"] else "X"
        mp = f"{e['match_pct']:.1f}" if e.get("match_pct") is not None else "-"
        print(f"  {r['game']:<2} {r['date']:<11} {matchup:<20} {act:<9} {simsc:<9} "
              f"{e['margin']:>+6.1f} {e['total']:>+6.1f} {wq:>3} {mp:>7}")
    agg = _series_aggregates(rows)
    if agg:
        print("  " + "-" * 78)
        print(f"  series: {agg['games']} games | winner {agg['winner_acc']} ({agg['winner_pct']}%) | "
              f"avg score-match {agg['avg_match_pct']}%")
        print(f"          margin MAE {agg['mae_margin']} (bias {agg['bias_margin']:+}) | "
              f"total MAE {agg['mae_total']} (bias {agg['bias_total']:+})")
        print(f"  read: +margin bias => sim over-favors home; +total bias => sim runs high.")
    print("=" * 74)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__)
        return 2
    season = 2026
    if "--season" in argv:
        try:
            season = int(argv[argv.index("--season") + 1])
        except (IndexError, ValueError):
            print("bad --season value")
            return 2
    playoff = "--regular" not in argv
    return asyncio.run(run(args[0], args[1], season, playoff=playoff))


if __name__ == "__main__":
    sys.exit(main(sys.argv))