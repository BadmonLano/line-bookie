#!/usr/bin/env python3
"""
carryover.py — do the weights carry over? Runs EVERY game in a series, back-solves each player's
per-game weights, and measures how STABLE each weight is across games (CV = std/mean). Stable = a
real weight (carries over); wild = variance/context (Brain 2's job). Also reports team-level
carryover (pace + offensive rating per game), so you can see the game / team / player hierarchy.

The point: a weight with low CV across games is a real weight at that level. Team weights should be
steadiest, player *season-mean* weights real, player *single-game* weights noisy. That tells you
whether the GAME, the TEAM, or the PLAYER needs the weight.

Reads the saved series pull (kalshi/backtest/<a>_<b>_<season>.json). READ-ONLY.

Usage:
  python carryover.py spurs knicks [--season 2026] [--min 15]   # --min = rotation-minutes filter
"""

import os
import sys
import json
import unicodedata
import statistics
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


def _season_rates():
    idx = {}
    for folder in sim.load_teams_config():
        pdir = sim.team_dir(folder) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = sim._load_json(pf, default={})
            nm = p.get("name")
            if not nm:
                continue
            adv = ((p.get("season_stats") or {}).get("advanced") or {})
            usg = _rate(adv.get("usg_pct"))
            k = _pkey(nm)
            if usg is not None and (k not in idx):
                idx[k] = {"usg": usg, "ts": _rate(adv.get("ts_pct")),
                          "reb": _rate(adv.get("reb_pct")), "ast": _rate(adv.get("ast_pct"))}
    return idx


def _team_totals(players):
    fga = fta = oreb = tov = fgm = reb = pts = mins = 0.0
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
        oreb += _int(r.get("OREB")); tov += _int(r.get("TO"))
        reb += _int(r.get("REB")); pts += _int(r.get("PTS"))
    poss = fga + 0.44 * fta - oreb + tov
    return {"poss": poss, "udenom": fga + 0.44 * fta + tov,
            "fgm": fgm, "reb": reb, "pts": pts,
            "game_min": mins / 5.0 if mins else 48.0}


def _cv(vals):
    vals = [v for v in vals if v is not None]
    if len(vals) < 2:
        return None, (statistics.mean(vals) if vals else None)
    m = statistics.mean(vals)
    return (statistics.pstdev(vals) / m if m else None), m


def _flag(cv):
    if cv is None:
        return " "
    if cv <= 0.15:
        return "OK"     # stable -> real weight, carries over
    if cv >= 0.30:
        return "XX"     # wild -> variance / game-context
    return ".."         # in between


def run(a, b, season, min_filter=15.0):
    path = BACKTEST_DIR / f"{a}_{b}_{season}.json"
    if not path.exists():
        alt = BACKTEST_DIR / f"{b}_{a}_{season}.json"
        path = alt if alt.exists() else path
    data = sim._load_json(path)
    if not data or not data.get("actual_box"):
        print(f"no saved series at {path}\nrun:  python backtest_series.py {a} {b} --season {season}")
        return 1
    boxes = data["actual_box"]
    cfg = sim.load_teams_config()
    a2f, ALIAS = {}, {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO", "WAS": "WSH"}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            a2f[ab] = folder
            if ab in ALIAS:
                a2f[ALIAS[ab]] = folder
    TA.expand(a2f)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)
    season_rates = _season_rates()

    # accumulate per-player game weights, per-team pace/ortg
    pdata = {}   # folder -> name -> {usg:[], ts:[], reb:[], ast:[], min_total}
    tdata = {}   # folder -> {pace:[], ortg:[]}
    for box in boxes:
        for ab in (box.get("away_abbr"), box.get("home_abbr")):
            folder = a2f.get((ab or "").upper())
            players = (box.get("box") or {}).get(ab) or []
            if not folder or not players:
                continue
            tot = _team_totals(players)
            _opp_ab = box.get("home_abbr") if ab == box.get("away_abbr") else box.get("away_abbr")
            opp_tot = _team_totals((box.get("box") or {}).get(_opp_ab) or [])
            avail_reb = (tot["reb"] + opp_tot["reb"]) or 1.0
            tdata.setdefault(folder, {"pace": [], "ortg": []})
            tdata[folder]["pace"].append(round(tot["poss"], 1))
            tdata[folder]["ortg"].append(round(100 * tot["pts"] / tot["poss"], 1) if tot["poss"] else None)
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
                tsa = fga + 0.44 * fta
                d = pdata.setdefault(folder, {}).setdefault(nm, {"usg": [], "ts": [], "reb": [], "ast": [], "min": 0.0})
                d["min"] += m
                d["usg"].append((fga + 0.44 * fta + tov) / (tot["udenom"] * f) if (tot["udenom"] and f) else None)
                d["ts"].append(pts / (2 * tsa) if tsa else None)
                d["reb"].append(reb / (avail_reb * f) if f else None)
                _tm_fgm = tot["fgm"] * f - fgm
                d["ast"].append(ast / _tm_fgm if _tm_fgm > 0 else None)

    print("=" * 92)
    print(f"  WEIGHT CARRYOVER — {a} vs {b} ({season}, {len(boxes)} games)   [CV across games; OK=stable XX=wild]")
    print("=" * 92)

    # team level
    print("\n  TEAM WEIGHTS (should be the steadiest — this is the 'team needs weights' level):")
    print(f"    {'team':<14}{'pace: per-game':<28}{'CV':>5}   {'ORtg: per-game':<28}{'CV':>5}")
    for folder, td in tdata.items():
        pcv, _ = _cv(td["pace"]); ocv, _ = _cv([x for x in td["ortg"] if x is not None])
        pg = "/".join(f"{x:.0f}" for x in td["pace"])
        og = "/".join(f"{x:.0f}" for x in td["ortg"] if x is not None)
        print(f"    {folder:<14}{pg:<28}{(f'{pcv*100:.0f}%' if pcv is not None else '-'):>5} {_flag(pcv)}  "
              f"{og:<28}{(f'{ocv*100:.0f}%' if ocv is not None else '-'):>5} {_flag(ocv)}")

    # player level
    for folder, pl in pdata.items():
        print(f"\n  {folder} — PLAYER WEIGHTS (season | game-mean | CV across games):")
        print(f"    {'player':<20}{'USG s|m|cv':>18}{'TS s|m|cv':>18}{'REB s|m|cv':>18}{'AST s|m|cv':>18}")
        rows = [(nm, d) for nm, d in pl.items() if d["min"] >= min_filter]
        rows.sort(key=lambda x: -x[1]["min"])
        for nm, d in rows:
            s = season_rates.get(_pkey(nm), {})

            def cell(k):
                cv, m = _cv(d[k])
                sv = s.get(k)
                svt = f"{sv*100:.0f}" if sv is not None else "-"
                mt = f"{m*100:.0f}" if m is not None else "-"
                cvt = f"{cv*100:.0f}%{_flag(cv)}" if cv is not None else "-"
                return f"{svt}|{mt}|{cvt}"
            print(f"    {nm[:19]:<20}{cell('usg'):>18}{cell('ts'):>18}{cell('reb'):>18}{cell('ast'):>18}")

    print("\n" + "=" * 92)
    print("  read: OK (CV<=15%) = weight CARRIES OVER -> real weight at that level.")
    print("        XX (CV>=30%) = swings game to game -> variance/context, NOT a fittable weight.")
    print("        game-mean near season = the season weight is the true one; use it, model the spread.")
    print("=" * 92)
    return 0


def main(argv):
    args = [x for x in argv[1:] if not x.startswith("--")]
    if len(args) < 2:
        print(__doc__); return 2
    season, mn = 2026, 15.0
    if "--season" in argv:
        try: season = int(argv[argv.index("--season") + 1])
        except (IndexError, ValueError): pass
    if "--min" in argv:
        try: mn = float(argv[argv.index("--min") + 1])
        except (IndexError, ValueError): pass
    return run(args[0], args[1], season, mn)


if __name__ == "__main__":
    sys.exit(main(sys.argv))