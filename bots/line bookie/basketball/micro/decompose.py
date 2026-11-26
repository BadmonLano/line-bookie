#!/usr/bin/env python3
"""
decompose.py — reverse-engineer the EXACT weights a real game was played at, per player.

You wanted to back out the weights that reproduce a real box. For a single game you don't need a
Monte Carlo search — the rate formulas invert, so we solve them directly and land the box EXACTLY
by construction. For each player we read his actual line + actual minutes and compute the usage,
true-shooting, reb%, ast% and 3PT rate he ACTUALLY played at that game, then set it beside his
SEASON weight. The gap is the signal — how far the game deviated from the norm (a cold night, a
usage spike, a matchup). That deviation is what tactics/context (Brain 2) later explain.

Reads the saved series pull (kalshi/backtest/<a>_<b>_<season>.json). READ-ONLY.

Usage:
  python decompose.py spurs knicks --game 1 [--season 2026] [--team knicks]
"""

import os
import sys
import json
import unicodedata
from pathlib import Path

import jengine as sim
import teamabbr as TA

BACKTEST_DIR = sim.KALSHI_DIR / "backtest"


def _pkey(name):
    t = unicodedata.normalize("NFKD", name or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v")).strip()


def _f(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return None


def _rate(x):
    x = _f(x)
    return None if x is None else (x / 100.0 if x > 1.5 else x)


def _minutes(s):
    if s is None:
        return 0.0
    s = str(s).strip()
    if ":" in s:
        mm, _, ss = s.partition(":")
        try:
            return int(mm) + int(ss) / 60.0
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _mma(s):
    if s and "-" in str(s):
        a, _, b = str(s).partition("-")
        try:
            return float(a), float(b)
        except ValueError:
            return 0.0, 0.0
    return 0.0, 0.0


def _int(s):
    try:
        return float(str(s))
    except (ValueError, TypeError):
        return 0.0


# ── season rates (with league-wide fallback for traded players) ──────────────
def _team_rates(folder):
    out = {}
    pdir = sim.team_dir(folder) / "players"
    if not pdir.exists():
        return out
    for pf in pdir.glob("*.json"):
        p = sim._load_json(pf, default={})
        nm = p.get("name")
        if not nm:
            continue
        adv = ((p.get("season_stats") or {}).get("advanced") or {})
        usg = _rate(adv.get("usg_pct"))
        out[_pkey(nm)] = {
            "name": nm, "usg": usg, "ts": _rate(adv.get("ts_pct")),
            "reb": _rate(adv.get("reb_pct")), "ast": _rate(adv.get("ast_pct")),
            "has": usg is not None,
        }
    return out


def _league_rates():
    idx = {}
    for folder in sim.load_teams_config():
        for k, r in _team_rates(folder).items():
            if r["has"] and (k not in idx or not idx[k]["has"]):
                idx[k] = r
    return idx


def _team_totals(players):
    fga = fta = oreb = tov = fgm = reb = mins = 0.0
    for r in players:
        if r.get("dnp"):
            continue
        m = _minutes(r.get("MIN"))
        if m <= 0:
            continue
        mins += m
        fgm_i, fga_i = _mma(r.get("FG"))
        _, fta_i = _mma(r.get("FT"))
        fga += fga_i; fta += fta_i; fgm += fgm_i
        oreb += _int(r.get("OREB")); tov += _int(r.get("TO")); reb += _int(r.get("REB"))
    return {"poss": fga + 0.44 * fta - oreb + tov,
            "udenom": fga + 0.44 * fta + tov,   # usage denominator (NO oreb subtraction)
            "fgm": fgm, "reb": reb, "game_min": mins / 5.0 if mins else 48.0}


def _pct(x):
    return f"{x*100:.0f}%" if x is not None else "  -"


def run(a, b, season, game, only_team=None):
    path = BACKTEST_DIR / f"{a}_{b}_{season}.json"
    if not path.exists():
        alt = BACKTEST_DIR / f"{b}_{a}_{season}.json"
        path = alt if alt.exists() else path
    data = sim._load_json(path)
    if not data or not data.get("actual_box"):
        print(f"no saved series at {path}\nrun:  python backtest_series.py {a} {b} --season {season}")
        return 1
    boxes = data["actual_box"]
    if game < 1 or game > len(boxes):
        print(f"game {game} out of range (series has {len(boxes)})"); return 2
    box = boxes[game - 1]
    cfg = sim.load_teams_config()
    a2f, ALIAS = {}, {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO", "WAS": "WSH"}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            a2f[ab] = folder
            if ab in ALIAS:
                a2f[ALIAS[ab]] = folder
    TA.expand(a2f)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)
    ha, aa = box.get("home_abbr"), box.get("away_abbr")
    league = _league_rates()

    print("=" * 86)
    print(f"  WEIGHT DECOMPOSITION — {a} vs {b}  Game {game}  ({(box.get('date') or '')[:10]})")
    print(f"  what each player ACTUALLY played at, vs his season weight  (season -> game)")
    print("=" * 86)

    for ab in (aa, ha):
        folder = a2f.get((ab or "").upper())
        if only_team and folder != only_team:
            continue
        players = (box.get("box") or {}).get(ab) or []
        tot = _team_totals(players)
        opp_ab = ha if ab == aa else aa
        opp_tot = _team_totals((box.get("box") or {}).get(opp_ab) or [])
        avail_reb = (tot["reb"] + opp_tot["reb"]) or 1.0   # REB% is share of ALL available boards
        rates = _team_rates(folder) if folder else {}
        print(f"\n  {folder}")
        print(f"    {'player':<20}{'MIN':>4} | {'USG%':>12} {'TS%':>12} {'REB%':>12} {'AST%':>12}")
        rows = []
        for r in players:
            if r.get("dnp"):
                continue
            m = _minutes(r.get("MIN"))
            if m <= 0:
                continue
            nm = r.get("name")
            fgm, fga = _mma(r.get("FG"))
            ftm, fta = _mma(r.get("FT"))
            tov = _int(r.get("TO")); reb = _int(r.get("REB")); ast = _int(r.get("AST")); pts = _int(r.get("PTS"))
            f = m / tot["game_min"] if tot["game_min"] else 0
            poss_used = fga + 0.44 * fta + tov
            tsa = fga + 0.44 * fta
            g_usg = poss_used / (tot["udenom"] * f) if (tot["udenom"] and f) else None
            g_ts = pts / (2 * tsa) if tsa else None
            g_reb = reb / (avail_reb * f) if f else None
            _tm_fgm = tot["fgm"] * f - fgm          # TEAMMATE makes while he was on
            g_ast = ast / _tm_fgm if _tm_fgm > 0 else None
            s = rates.get(_pkey(nm)) if rates.get(_pkey(nm), {}).get("has") else league.get(_pkey(nm), {})
            rows.append((nm, m, pts, s, {"usg": g_usg, "ts": g_ts, "reb": g_reb, "ast": g_ast}))
        rows.sort(key=lambda x: -x[2])
        for nm, m, pts, s, g in rows:
            def pair(k):
                return f"{_pct(s.get(k)):>5}->{_pct(g.get(k)):>5}"
            print(f"    {nm[:19]:<20}{m:>4.0f} | {pair('usg'):>12} {pair('ts'):>12} "
                  f"{pair('reb'):>12} {pair('ast'):>12}")
    print("\n" + "=" * 86)
    print("  read: USG jump = he took over; TS collapse = cold night (variance, not a weight);")
    print("  REB/AST swings = role shift. Season weights that hold across games are the real ones;")
    print("  the deviations are what the coach / context layer (Brain 2) will explain.")
    print("=" * 86)
    return 0


def main(argv):
    args = [x for x in argv[1:] if not x.startswith("--")]
    if len(args) < 2:
        print(__doc__); return 2
    season, game, only = 2026, 1, None
    if "--season" in argv:
        try: season = int(argv[argv.index("--season") + 1])
        except (IndexError, ValueError): pass
    if "--game" in argv:
        try: game = int(argv[argv.index("--game") + 1])
        except (IndexError, ValueError): pass
    if "--team" in argv and len(argv) > argv.index("--team") + 1:
        only = argv[argv.index("--team") + 1]
    return run(args[0], args[1], season, game, only)


if __name__ == "__main__":
    sys.exit(main(sys.argv))