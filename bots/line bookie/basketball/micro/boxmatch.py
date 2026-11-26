#!/usr/bin/env python3
"""
boxmatch.py — put a real game's ACTUAL box next to the engine's PROJECTED box, player by player.

This is the weight-tuning instrument: it feeds each player his ACTUAL minutes from a real game and
projects his full line (PTS/REB/AST/FGA/3PM) from his season rates, then prints actual vs projected
side by side so you can see exactly which weights are off and dial them in.

Reads the saved series pull (kalshi/backtest/<a>_<b>_<season>.json) that backtest_series.py wrote.
READ-ONLY. Uses jengine only for paths/loaders.

Usage:
  python boxmatch.py spurs knicks --game 1 [--season 2026]
  python boxmatch.py spurs knicks --game 1 --team knicks   # one team's board only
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


# ── rates (with a league-wide fallback for traded players) ───────────────────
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
        ss = p.get("season_stats") or {}
        adv = ss.get("advanced") or {}
        d = (ss.get("derived") or {}).get("distributions") or {}
        usg, ts = _rate(adv.get("usg_pct")), _rate(adv.get("ts_pct"))
        fga_m = (d.get("fga") or {}).get("mean")
        tpa_m = (d.get("tpa") or {}).get("mean")
        tpm_m = (d.get("tpm") or {}).get("mean")
        out[_pkey(nm)] = {
            "name": nm, "usg": usg, "ts": ts,
            "tov": _rate(adv.get("tov_pct")) or 0.0,
            "reb": _rate(adv.get("reb_pct")) or 0.0,
            "ast": _rate(adv.get("ast_pct")) or 0.0,
            "tas": (tpa_m / fga_m) if (fga_m and tpa_m is not None and fga_m > 0) else 0.35,
            "tpp": (tpm_m / tpa_m) if (tpa_m and tpm_m is not None and tpa_m > 0) else 0.35,
            "has": usg is not None and ts is not None,
        }
    return out


def _league_rates():
    idx = {}
    for folder in sim.load_teams_config():
        for k, r in _team_rates(folder).items():
            if r["has"] and (k not in idx or not idx[k]["has"]):
                idx[k] = r
    return idx


# ── team box totals from the real game ───────────────────────────────────────
def _totals(players):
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
    return {"poss": fga + 0.44 * fta - oreb + tov, "fgm": fgm, "reb": reb, "pts": pts,
            "game_min": mins / 5.0 if mins else 48.0}


def project_line(rate, m, my_tot, opp_tot):
    """Full projected line from season rates + this game's actual opportunity."""
    P, gm = my_tot["poss"], my_tot["game_min"]
    f = m / gm if gm else 0.0
    poss_used = rate["usg"] * P * f
    tsa = poss_used * (1 - rate["tov"])
    pts = 2 * rate["ts"] * tsa
    fga = poss_used * (1 - rate["tov"])
    tpa = fga * rate["tas"]
    tpm = tpa * rate["tpp"]
    reb = rate["reb"] * (my_tot["reb"] + opp_tot["reb"]) * f
    ast = rate["ast"] * my_tot["fgm"] * f
    return {"pts": pts, "reb": reb, "ast": ast, "fga": fga, "tpm": tpm}


# ── driver ───────────────────────────────────────────────────────────────────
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
        print(f"game {game} out of range (series has {len(boxes)})")
        return 2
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
    hf, af = a2f.get((ha or "").upper()), a2f.get((aa or "").upper())
    league = _league_rates()

    print("=" * 82)
    print(f"  BOX MATCH — {a} vs {b}  Game {game}  ({(box.get('date') or '')[:10]})   [actual minutes fed in]")
    print("=" * 82)

    for ab, folder in [(aa, af), (ha, hf)]:
        if only_team and folder != only_team:
            continue
        players = (box.get("box") or {}).get(ab) or []
        my_tot = _totals(players)
        opp_ab = ha if ab == aa else aa
        opp_tot = _totals((box.get("box") or {}).get(opp_ab) or [])
        rates = _team_rates(folder) if folder else {}
        print(f"\n  {folder}  (actual {my_tot['pts']:.0f})")
        print(f"    {'player':<20}{'MIN':>4} | {'PTS':>9} {'REB':>9} {'AST':>9} {'FGA':>9} {'3PM':>9}")
        print(f"    {'':<20}{'':>4} | {'act  prj':>9} {'act  prj':>9} {'act  prj':>9} {'act  prj':>9} {'act  prj':>9}")
        tot_a = {"pts": 0, "reb": 0, "ast": 0, "fga": 0, "tpm": 0}
        tot_p = {"pts": 0, "reb": 0, "ast": 0, "fga": 0, "tpm": 0}
        rows = []
        for r in players:
            if r.get("dnp"):
                continue
            m = _minutes(r.get("MIN"))
            if m <= 0:
                continue
            nm = r.get("name")
            rate = rates.get(_pkey(nm)) if rates.get(_pkey(nm), {}).get("has") else league.get(_pkey(nm))
            _, fga_a = _mma(r.get("FG"))
            tpm_a, _ = _mma(r.get("3PT"))
            act = {"pts": _int(r.get("PTS")), "reb": _int(r.get("REB")), "ast": _int(r.get("AST")),
                   "fga": fga_a, "tpm": tpm_a}
            prj = project_line(rate, m, my_tot, opp_tot) if rate and rate.get("has") else None
            rows.append((nm, m, act, prj))
        rows.sort(key=lambda x: -x[2]["pts"])
        for nm, m, act, prj in rows:
            for k in tot_a:
                tot_a[k] += act[k]
            if prj:
                for k in tot_p:
                    tot_p[k] += prj[k]
                cell = lambda k, d=0: f"{act[k]:>3.0f} {prj[k]:>4.{d}f}"
                print(f"    {nm[:19]:<20}{m:>4.0f} | {cell('pts'):>9} {cell('reb'):>9} "
                      f"{cell('ast'):>9} {cell('fga'):>9} {cell('tpm',1):>9}")
            else:
                print(f"    {nm[:19]:<20}{m:>4.0f} | {act['pts']:>3.0f}  -- (no rates)")
        print(f"    {'TEAM':<20}{'':>4} | {tot_a['pts']:>3.0f} {tot_p['pts']:>4.0f} "
              f"{tot_a['reb']:>3.0f} {tot_p['reb']:>4.0f} {tot_a['ast']:>3.0f} {tot_p['ast']:>4.0f} "
              f"{tot_a['fga']:>3.0f} {tot_p['fga']:>4.0f} {tot_a['tpm']:>3.0f} {tot_p['tpm']:>4.0f}")
    print("\n" + "=" * 82)
    print("  read: 'act prj' per stat. Close on the stars = weights are good; a whole column off")
    print("  (e.g. every AST low) = that weight needs a global nudge. This is the tuning board.")
    print("=" * 82)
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