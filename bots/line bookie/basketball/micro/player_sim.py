#!/usr/bin/env python3
"""
player_sim.py — bottom-up PLAYER rate replicator (Brain 1's player layer).

Feeds each player his ACTUAL minutes + the game's ACTUAL possessions and projects his line from
his season RATES (usage, TS%, reb%, ast%, tov%). Tests two things: does each line replicate, and
do the projected player points SUM BACK to the real team total. Now probabilistic — each point
projection carries a spread (from the player's own scoring CV), so calibration can be measured.

Reads the box scores backtest_series.py saved (kalshi/backtest/<a>_<b>_<season>.json). READ-ONLY.

Rate model (player with actual minutes m, game length gm, team possessions P):
    on-court team poss  = P * (m / gm)
    player possessions  = USG% * on-court team poss
    true-shooting att   = player possessions * (1 - TOV%)
    PROJ POINTS (mean)  = 2 * TS% * true-shooting attempts
    PROJ POINTS (std)   = mean * (player scoring CV)
    PROJ REB            = REB% * game's total rebounds * (m / gm)
    PROJ AST            = AST% * team field goals made   * (m / gm)

Usage:
  python player_sim.py <teamA> <teamB> [--season 2026]     # whole saved series
  python player_sim.py <teamA> <teamB> --game 3            # one game, full per-player table
  python player_sim.py <teamA> <teamB> --dist              # probabilistic view + calibration
  python player_sim.py <teamA> <teamB> --dist --game 3     # per-player mean±σ for one game
"""

import os
import sys
import json
import math
import unicodedata
from pathlib import Path

import jengine as sim   # Brain 1 engine: paths + folder loaders (renamed from sim.py)
import teamabbr as TA

BACKTEST_DIR = sim.KALSHI_DIR / "backtest"

DEFAULT_CV = 0.40           # league-typical scoring coefficient of variation (fallback)
MIN_DIST_GAMES = 5          # need at least this many games to trust a player's own std
TEAM_CORR_INFLATE = 1.25    # player scoring is correlated (shared pace) -> team std > independent


def _pkey(name: str) -> str:
    """Match key identical to team_tracker._norm_name: strip diacritics, drop punctuation and
    Jr/Sr/II-IV suffixes, collapse whitespace. Maximizes rate hits vs the tracker's own match."""
    t = unicodedata.normalize("NFKD", name or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    toks = [w for w in t.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v")]
    return " ".join(toks).strip()


# ── stat parsing (ESPN box strings) ──────────────────────────────────────────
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
    """'12-20' -> (12.0, 20.0). (0,0) if unparseable."""
    if s is None:
        return 0.0, 0.0
    s = str(s)
    if "-" in s:
        a, _, b = s.partition("-")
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


def _frac(x):
    """Normalize a rate to a fraction (guard against a percentage form)."""
    if x is None:
        return None
    try:
        x = float(x)
    except (ValueError, TypeError):
        return None
    return x / 100.0 if x > 1.5 else x


# ── player rates from the folder ─────────────────────────────────────────────
def load_team_rates(folder: str) -> dict:
    """{pkey(name): {name, usg, ts, tov, reb, ast, pts_avg, pts_mean/std/n, has_advanced, has_file}}
    for EVERY player file in the folder (so unmatched players can be diagnosed)."""
    out = {}
    pdir = sim.team_dir(folder) / "players"
    if not pdir.exists():
        return out
    for pf in pdir.glob("*.json"):
        p = sim._load_json(pf, default={})
        name = p.get("name")
        if not name:
            continue
        ss = p.get("season_stats") or {}
        adv = ss.get("advanced") or {}
        avg = ss.get("averages") or {}
        usg, ts = _frac(adv.get("usg_pct")), _frac(adv.get("ts_pct"))
        pts_dist = (((ss.get("derived") or {}).get("distributions") or {}).get("pts") or {})
        out[_pkey(name)] = {
            "name": name, "has_file": True,
            "usg": usg, "ts": ts,
            "tov": _frac(adv.get("tov_pct")),
            "reb": _frac(adv.get("reb_pct")),
            "ast": _frac(adv.get("ast_pct")),
            "pts_avg": avg.get("points") if isinstance(avg, dict) else None,
            "pts_mean": pts_dist.get("mean"),
            "pts_std": pts_dist.get("std"),
            "pts_n": pts_dist.get("n"),
            "has_advanced": usg is not None and ts is not None,
        }
    return out


def load_league_rates() -> dict:
    """{pkey: rates} across ALL folders — the cross-team fallback for players who changed teams
    since the game (missing from their old team's current folder). Prefers the entry with
    advanced stats when a name appears in two folders."""
    idx = {}
    for folder in sim.load_teams_config():
        for k, r in load_team_rates(folder).items():
            cur = idx.get(k)
            if cur is None or (r.get("has_advanced") and not cur.get("has_advanced")):
                idx[k] = dict(r, from_folder=folder)
    return idx


# ── team box aggregates ──────────────────────────────────────────────────────
def team_box_totals(players: list) -> dict:
    fga = fta = oreb = tov = fgm = reb = pts = 0.0
    minutes = 0.0
    for r in players:
        if r.get("dnp"):
            continue
        m = _minutes(r.get("MIN"))
        if m <= 0:
            continue
        minutes += m
        fgm_i, fga_i = _mma(r.get("FG"))
        _, fta_i = _mma(r.get("FT"))
        fga += fga_i
        fta += fta_i
        fgm += fgm_i
        oreb += _int(r.get("OREB"))
        tov += _int(r.get("TO"))
        reb += _int(r.get("REB"))
        pts += _int(r.get("PTS"))
    poss = fga + 0.44 * fta - oreb + tov
    game_min = minutes / 5.0 if minutes else 48.0
    return {"poss": poss, "fgm": fgm, "reb": reb, "pts": pts, "fga": fga,
            "fta": fta, "tov": tov, "game_min": game_min, "player_min_sum": minutes}


# ── the rate model ───────────────────────────────────────────────────────────
def project_player(rate: dict, m: float, P: float, gm: float,
                   total_game_reb: float, team_fgm: float) -> dict:
    if not rate or rate.get("usg") is None or rate.get("ts") is None:
        return {}
    f = m / gm if gm else 0.0
    team_poss_on = P * f
    tov = rate.get("tov") or 0.0
    player_poss = rate["usg"] * team_poss_on
    tsa = player_poss * (1.0 - tov)
    proj_pts = 2.0 * rate["ts"] * tsa
    proj = {"pts": round(proj_pts, 1)}
    if rate.get("reb") is not None:
        proj["reb"] = round(rate["reb"] * total_game_reb * f, 1)
    if rate.get("ast") is not None:
        proj["ast"] = round(rate["ast"] * team_fgm * f, 1)
    return proj


def _player_cv(rate: dict) -> float:
    m, s, n = rate.get("pts_mean"), rate.get("pts_std"), rate.get("pts_n")
    if m and s is not None and n and n >= MIN_DIST_GAMES and m > 0:
        return s / m
    return DEFAULT_CV


def replicate_team(players: list, rates: dict, opp_box: dict, my_box: dict,
                   league_rates: dict = None) -> dict:
    """Project every player who logged minutes; compare to actual. Returns rows + reconcile +
    the probabilistic layer. league_rates is the cross-team fallback for traded players."""
    P = my_box["poss"]
    gm = my_box["game_min"]
    total_game_reb = my_box["reb"] + opp_box["reb"]
    rows = []
    sum_proj_pts = 0.0
    sum_proj_var = 0.0
    unmatched = []
    cross_team = []
    for r in players:
        if r.get("dnp"):
            continue
        m = _minutes(r.get("MIN"))
        if m <= 0:
            continue
        name = r.get("name")
        rate = rates.get(_pkey(name))
        act_pts = _int(r.get("PTS"))
        act_reb = _int(r.get("REB"))
        act_ast = _int(r.get("AST"))
        recovered_from = None
        if (not rate or not rate.get("has_advanced")) and league_rates:
            lr = league_rates.get(_pkey(name))
            if lr and lr.get("has_advanced"):
                rate = lr
                recovered_from = lr.get("from_folder")
                cross_team.append({"name": name, "from": recovered_from, "pts": act_pts})
        if not rate or not rate.get("has_advanced"):
            reason = "no_advanced" if (rate and rate.get("has_file")) else "no_file"
            unmatched.append({"name": name, "reason": reason, "min": round(m, 1), "pts": act_pts})
            rows.append({"name": name, "min": round(m, 1), "matched": False, "reason": reason,
                         "actual": {"pts": act_pts, "reb": act_reb, "ast": act_ast}})
            continue
        proj = project_player(rate, m, P, gm, total_game_reb, my_box["fgm"])
        pmean = proj.get("pts", 0.0)
        sum_proj_pts += pmean
        cv = _player_cv(rate)
        pstd = max(2.0, pmean * cv)
        sum_proj_var += pstd * pstd
        z = (act_pts - pmean) / pstd if pstd else None
        rows.append({
            "name": name, "min": round(m, 1), "matched": True,
            "actual": {"pts": act_pts, "reb": act_reb, "ast": act_ast},
            "proj": proj,
            "dist": {"pts_mean": round(pmean, 1), "pts_std": round(pstd, 1),
                     "z": round(z, 2) if z is not None else None,
                     "within_1sd": (abs(z) <= 1.0) if z is not None else None},
            "err": {"pts": round(pmean - act_pts, 1),
                    "reb": round(proj.get("reb", 0) - act_reb, 1) if "reb" in proj else None,
                    "ast": round(proj.get("ast", 0) - act_ast, 1) if "ast" in proj else None},
            "usg": rate["usg"], "ts": rate["ts"],
        })
    team_mean = sum_proj_pts
    team_std = math.sqrt(sum_proj_var) * TEAM_CORR_INFLATE if sum_proj_var else None
    actual_team = my_box["pts"]
    team_z = (actual_team - team_mean) / team_std if team_std else None
    return {"rows": rows, "sum_proj_pts": round(sum_proj_pts, 1),
            "actual_team_pts": round(actual_team, 1),
            "reconcile_err": round(sum_proj_pts - actual_team, 1),
            "team_dist": {"mean": round(team_mean, 1),
                          "std": round(team_std, 1) if team_std else None,
                          "z": round(team_z, 2) if team_z is not None else None,
                          "within_1sd": (abs(team_z) <= 1.0) if team_z is not None else None},
            "unmatched": unmatched, "cross_team": cross_team}


# ── driver ───────────────────────────────────────────────────────────────────
def run(team_a: str, team_b: str, season: int, only_game: int = None, show_dist: bool = False):
    path = BACKTEST_DIR / f"{team_a}_{team_b}_{season}.json"
    if not path.exists():
        alt = BACKTEST_DIR / f"{team_b}_{team_a}_{season}.json"
        path = alt if alt.exists() else path
    data = sim._load_json(path)
    if not data or not data.get("actual_box"):
        print(f"no saved series at {path}.\nrun:  python backtest_series.py {team_a} {team_b} --season {season}")
        return 1

    cfg = sim.load_teams_config()
    abbr2folder = {}
    ALIAS = {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO", "WAS": "WSH"}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            abbr2folder[ab] = folder
            if ab in ALIAS:
                abbr2folder[ALIAS[ab]] = folder
    TA.expand(abbr2folder)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)

    rates_cache = {}
    def rates_for(folder):
        if folder not in rates_cache:
            rates_cache[folder] = load_team_rates(folder)
        return rates_cache[folder]
    league_rates = load_league_rates()
    cross_team_all = {}

    series_pts_err = []
    series_reconcile = []
    player_within = []
    team_within = []
    total_matched = total_players = 0
    miss_no_file = {}
    miss_no_adv = {}
    miss_pts_total = 0.0

    print("=" * 78)
    print(f"  PLAYER RATE REPLICATION - {team_a} vs {team_b} ({season})   [actual minutes fed in]")
    print("=" * 78)

    for gi, box in enumerate(data["actual_box"], 1):
        if only_game and gi != only_game:
            continue
        ha, aa = box.get("home_abbr"), box.get("away_abbr")
        hf = abbr2folder.get((ha or "").upper())
        af = abbr2folder.get((aa or "").upper())
        boxes = box.get("box") or {}
        if not hf or not af or ha not in boxes or aa not in boxes:
            print(f"  G{gi}: could not map teams ({aa}@{ha}) - skipping")
            continue
        home_players, away_players = boxes[ha], boxes[aa]
        home_tot = team_box_totals(home_players)
        away_tot = team_box_totals(away_players)

        for side, players, folder, my_tot, opp_tot in [
            ("away", away_players, af, away_tot, home_tot),
            ("home", home_players, hf, home_tot, away_tot),
        ]:
            rep = replicate_team(players, rates_for(folder), opp_tot, my_tot, league_rates)
            series_reconcile.append(rep["reconcile_err"])
            for c in rep.get("cross_team", []):
                cross_team_all[c["name"]] = c["from"]
            td = rep.get("team_dist") or {}
            if td.get("within_1sd") is not None:
                team_within.append(td["within_1sd"])
            std_txt = f" | proj {td.get('mean')}±{td.get('std')} (z {td.get('z')})" if show_dist and td.get("std") else ""
            print(f"\n  G{gi} {folder} ({side})  actual {rep['actual_team_pts']:.0f} | "
                  f"sum(proj) {rep['sum_proj_pts']:.0f} | reconcile {rep['reconcile_err']:+.1f}{std_txt}")
            if only_game and not show_dist:
                print(f"    {'player':<24}{'min':>5}{'aPTS':>6}{'pPTS':>6}{'d':>6}"
                      f"{'aREB':>6}{'pREB':>6}{'aAST':>6}{'pAST':>6}")
            elif show_dist:
                print(f"    {'player':<24}{'min':>5}{'aPTS':>6}{'proj(mean+-sd)':>16}{'z':>6}{'in1sd':>6}")
            for r in rep["rows"]:
                total_players += 1
                a = r["actual"]
                if not r.get("matched"):
                    reason = r.get("reason", "no_file")
                    (miss_no_file if reason == "no_file" else miss_no_adv)[r["name"]] = a["pts"]
                    miss_pts_total += a["pts"]
                    if only_game:
                        tag = "no file" if reason == "no_file" else "no adv stats"
                        print(f"    {r['name'][:23]:<24}{r['min']:>5.0f}{a['pts']:>6.0f}"
                              f"{'--':>6}{'':>6}{a['reb']:>6.0f}{'--':>6}{a['ast']:>6.0f}{'--':>6}   ({tag})")
                    continue
                total_matched += 1
                series_pts_err.append(abs(r["err"]["pts"]))
                d = r.get("dist") or {}
                if d.get("within_1sd") is not None:
                    player_within.append(d["within_1sd"])
                if show_dist:
                    band = f"{d.get('pts_mean')}±{d.get('pts_std')}"
                    ins = "yes" if d.get("within_1sd") else "no"
                    print(f"    {r['name'][:23]:<24}{r['min']:>5.0f}{a['pts']:>6.0f}"
                          f"{band:>16}{d.get('z',0):>6.2f}{ins:>6}")
                elif only_game:
                    p = r["proj"]
                    print(f"    {r['name'][:23]:<24}{r['min']:>5.0f}{a['pts']:>6.0f}"
                          f"{p.get('pts',0):>6.1f}{r['err']['pts']:>+6.1f}"
                          f"{a['reb']:>6.0f}{p.get('reb',0):>6.1f}"
                          f"{a['ast']:>6.0f}{p.get('ast',0):>6.1f}")
            if rep["unmatched"] and not only_game:
                tags = [f"{u['name']} ({'no file' if u['reason']=='no_file' else 'no adv'}, {u['pts']:.0f}p)"
                        for u in rep["unmatched"]]
                print(f"    missing rates: {', '.join(tags)}")

    print("\n" + "=" * 78)
    if series_pts_err:
        mae_pts = sum(series_pts_err) / len(series_pts_err)
        recon_mae = sum(abs(x) for x in series_reconcile) / len(series_reconcile)
        recon_bias = sum(series_reconcile) / len(series_reconcile)
        print(f"  VERDICT - {total_matched}/{total_players} player-games had rates")
        print(f"    per-player POINTS MAE : {mae_pts:.1f}   (avg miss on an individual line)")
        print(f"    team-total reconcile  : MAE {recon_mae:.1f}  bias {recon_bias:+.1f}  "
              f"(sum of proj player pts vs actual team pts)")
        if player_within:
            pc = 100 * sum(player_within) / len(player_within)
            print(f"    CALIBRATION (+-1 sigma, target ~68%):")
            print(f"      player points : {pc:.0f}%  ({sum(player_within)}/{len(player_within)} lines in band)")
            if team_within:
                tc = 100 * sum(team_within) / len(team_within)
                print(f"      team totals   : {tc:.0f}%  ({sum(team_within)}/{len(team_within)} in band)")
            print(f"      read: <68% => bands too tight (over-confident); >68% => too wide.")
    else:
        print("  no matched player-games - check the folders have season_stats.advanced")

    if cross_team_all:
        recs = ", ".join(f"{n}<-{f}" for n, f in sorted(cross_team_all.items()))
        print(f"\n  RECOVERED CROSS-TEAM ({len(cross_team_all)}) [traded since the game, rates found elsewhere]:")
        print(f"    {recs}")

    if miss_no_file or miss_no_adv:
        print("\n  MISSING RATES (the remaining reconcile hole):")
        print(f"    {miss_pts_total:.0f} actual points came from players with no usable rates")
        if miss_no_adv:
            names = ", ".join(f"{n}({int(p)}p)" for n, p in sorted(miss_no_adv.items(), key=lambda x: -x[1]))
            print(f"    FILE BUT NO ADVANCED ({len(miss_no_adv)}) -> tracker match gap, FIXABLE: {names}")
        if miss_no_file:
            names = ", ".join(f"{n}({int(p)}p)" for n, p in sorted(miss_no_file.items(), key=lambda x: -x[1]))
            print(f"    NO FOLDER FILE ({len(miss_no_file)}) -> left the league / not in any folder: {names}")
    print("=" * 78)
    return 0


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
            print("bad --season")
            return 2
    only_game = None
    if "--game" in argv:
        try:
            only_game = int(argv[argv.index("--game") + 1])
        except (IndexError, ValueError):
            print("bad --game")
            return 2
    return run(args[0], args[1], season, only_game, show_dist="--dist" in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv))