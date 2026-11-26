#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
blend.py - last-season prior + current-season stats (Bayesian shrinkage) + potential.

WHAT THE SIM USED BEFORE (2026-10-17): every rate (usage, TS, reb/ast/tov %, FT rate, 3PA
share, minutes) came from the player file's season_stats = his LAST season (2025-26; older
for guys who missed it, e.g. Haliburton 2024-25). The brain2 coach packet showed the same
numbers. No current season, no history, no age. Worse, once 2026-27 games start,
team_tracker's ESPN backfill REPLACES season_stats with the new season's game log (one game
= the whole sample) and carries the old advanced block along, mixing seasons.

NOW
  prior     = last completed season (frozen snapshot in data\priors\<season>.json so the
              backfill cannot wipe it) x a 2-season history factor (scoring/boards/assists
              per 36 from the season before, half weight, when it exists) x a light age trend.
  current   = this season's file stats (rates derived from his ESPN averages until NBA.com
              advanced for the new season exists).
  blended   = w x current + (1 - w) x prior, w = MIN / (MIN + K[stat]). K is in minutes and
              is bigger for stats that stabilise slowly: usage/3PA share/minutes move fast,
              3P% / FT% / TS slow. 0 games -> w = 0 -> the prior, never zeros.
  potential = ceiling from career-best per-36 season, age curve (young up, old down),
              rookies from draft slot. A SLUMPING player (blended below his expected level)
              is pulled SLUMP_PULL of the way toward potential, not left on his cold line.
              phi = potential / prior also feeds form.py's right tail.

    python blend.py --snapshot         # freeze last season's stats for every player file
    python blend.py --show trailblazers/ja_morant
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import jengine as sim

# minutes for half weight on the current season (rate = MIN/(MIN+K))
K_MIN = {"usg": 250.0, "tas": 350.0, "reb": 300.0, "oreb": 300.0, "dreb": 300.0,
         "ast": 400.0, "tov": 600.0, "ft_rate": 500.0, "stl_pg": 600.0, "blk_pg": 500.0,
         "fl_pg": 500.0, "ts": 1200.0, "ft_pct": 1500.0, "split2": 1500.0, "split3": 2500.0,
         "drtg": 2000.0}
K_GAMES_MIN = 6.0          # minutes-per-game target: half weight after 6 games (role moves fast)
HIST_W = 0.35              # season-before-last weight in the 2-season prior (minutes x this)
HIST_MIN = 400.0           # a season needs this many minutes to count
HIST_BOUNDS = (0.92, 1.08)
HIST_DOWN_MIN_AGE = 26      # under 26 a jump is treated as growth: history may lift, not drag
AGE_TREND_W = 0.5          # how much of the age trend goes into the prior at season start
POT_W = 0.25               # share of (ceiling - expected) that counts as potential
SLUMP_PULL = 0.35          # how far a slumping player is pulled toward potential
PHI_BOUNDS = (0.90, 1.20)
PULL_BOUNDS = (0.92, 1.12)
PRIOR_DIR = Path(__file__).resolve().parent.parent / "data" / "priors"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def current_season(now=None):
    now = now or datetime.now()
    y = now.year if now.month >= 10 else now.year - 1
    return f"{y}-{str(y + 1)[-2:]}"


def last_completed(now=None):
    y = int(current_season(now)[:4]) - 1
    return f"{y}-{str(y + 1)[-2:]}"


def age_trend(age):
    a = _f(age)
    if a is None:
        return 1.0
    for lim, t in ((21, 1.06), (23, 1.04), (25, 1.02), (29, 1.00), (31, 0.98), (33, 0.96)):
        if a <= lim:
            return t
    return 0.94


def _keys(p):
    out = []
    for k in ("espn_player_id", "nba_player_id"):
        if p.get(k):
            out.append(f"{k}:{p[k]}")
    if p.get("name"):
        out.append("name:" + "".join(ch for ch in p["name"].lower() if ch.isalnum()))
    return out


# ---- snapshot ---------------------------------------------------------------------
_SNAP = {}


def _snap(season):
    if season not in _SNAP:
        path = PRIOR_DIR / f"{season}.json"
        _SNAP[season] = (sim._load_json(path, default={}) or {}).get("players") or {}
    return _SNAP[season]


def snapshot(season=None, quiet=False, allow_current=False):
    """Freeze every player file's completed-season stats (never the in-progress season).
    Existing entries are kept; a player is only added/updated from a completed season.
    allow_current=True: updater.rollover after the Finals (Jun-Sep), when the season labelled
    current is in fact complete, freezes it straight away instead of waiting for Oct 1."""
    cur = current_season()
    if allow_current and season == cur:
        cur = None                          # nothing in progress: the Finals are over
    season = season or last_completed()
    path = PRIOR_DIR / f"{season}.json"
    blob = sim._load_json(path, default={}) or {}
    players = blob.get("players") or {}
    n_new = n_seen = 0
    for tk, meta in sim.load_teams_config().items():
        pdir = sim.team_dir(meta["folder"]) / "players"
        for pf in sorted(pdir.glob("*.json")):
            p = sim._load_json(pf, default={}) or {}
            ss = p.get("season_stats") or {}
            if not ss or ss.get("season_display") == cur:
                continue
            n_seen += 1
            entry = {"name": p.get("name"), "team_file": f"{meta['folder']}/{pf.stem}",
                     "season_display": ss.get("season_display"), "season_stats": ss,
                     "play_types": (p.get("note_card") or {}).get("play_types"),
                     "age_at_snapshot": p.get("age"), "frozen_at": datetime.now().isoformat(timespec="seconds")}
            for k in _keys(p):
                if k not in players or (p.get("on_current_roster") and players[k].get("season_display") != season):
                    players[k] = entry
                    n_new += 1
    PRIOR_DIR.mkdir(parents=True, exist_ok=True)
    blob = {"season": season, "made_at": datetime.now().isoformat(timespec="seconds"),
            "note": "frozen last-season stats; blend.py prior. Never overwritten by team_tracker.",
            "players": players}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(blob, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    _SNAP.pop(season, None)
    if not quiet:
        print(f"blend snapshot {season}: {n_seen} files with a completed season, {n_new} keys written, "
              f"{len(players)} keys total -> {path}")
    return path


# ---- split a file into prior / current -----------------------------------------------
def split(p):
    """(prior_file, current_file_or_None, cur_min, cur_gp).
    prior_file: p with season_stats = last completed season (snapshot if the file has moved on)."""
    cur = current_season()
    ss = p.get("season_stats") or {}
    if ss.get("season_display") != cur:
        return p, None, 0.0, 0
    av = ss.get("averages") or {}
    gp = _f(av.get("gp")) or _f(ss.get("gp")) or 0.0
    mn = (_f(av.get("min")) or 0.0) * gp
    prior = None
    snap = _snap(last_completed())
    for k in _keys(p):
        if k in snap:
            prior = snap[k]
            break
    cur_ss = dict(ss)
    # the backfill carries last season's NBA.com blocks into the new season: not current data
    if cur_ss.get("advanced_season") != cur:
        cur_ss.pop("advanced", None)
    if (cur_ss.get("shooting") or {}).get("season") != cur:
        cur_ss.pop("shooting", None)
    cur_file = dict(p, season_stats=cur_ss)
    if prior is None:
        return cur_file, None, mn, gp            # no prior on record: current only
    pf = dict(p, season_stats=prior["season_stats"])
    if prior.get("play_types"):
        pf["note_card"] = dict(p.get("note_card") or {}, play_types=prior["play_types"])
    return pf, cur_file, mn, gp


def blend_rows(prior_row, cur_row, cur_min, cur_gp):
    out = dict(prior_row)
    w = {}
    for k, K in K_MIN.items():
        a, b = _f(prior_row.get(k)), _f(cur_row.get(k))
        if a is None or b is None:
            continue
        wk = cur_min / (cur_min + K) if cur_min > 0 else 0.0
        out[k] = wk * b + (1 - wk) * a
        w[k] = round(wk, 3)
    a, b = _f(prior_row.get("min")), _f(cur_row.get("min"))
    if a is not None and b is not None and cur_gp > 0:
        wg = cur_gp / (cur_gp + K_GAMES_MIN)
        out["min"] = wg * b + (1 - wg) * a
        w["min"] = round(wg, 3)
    out["blend"] = {"basis": "blended" if cur_min > 0 else "prior", "cur_min": round(cur_min),
                    "cur_gp": int(cur_gp), "w": w,
                    "last": _vals(prior_row), "current": _vals(cur_row)}
    return out


def recency_nudge(row, pfile, season_start=None):
    """2026-10-30 modest last-N recency on player rates (config bb_coach.json recency). The owner prefers matchup
    history, so this is small: usg/reb/tas x (1 + w*(lastN/season per-36 - 1)*n/(n+k)), capped +-cap.
    Current-season game logs only. Records row['recency'] for the packet. Never raises."""
    try:
        c = json.loads((Path(__file__).resolve().parents[2] / "config" / "bb_coach.json").read_text(encoding="utf-8-sig")).get("recency") or {}
        if not c.get("enabled", True):
            return row
        ss = season_start or f"{current_season()[:4]}-10-01"
        L = sorted([x for x in pfile.get("game_logs") or [] if isinstance(x, dict) and (x.get("min") or 0) > 0
                    and str(x.get("date") or "") >= ss], key=lambda x: str(x.get("date")), reverse=True)
        n_last = int(c.get("last_n", 8))
        if len(L) < 4:
            return row
        def p36(xs, k):
            m = sum(x.get("min") or 0 for x in xs)
            return 36.0 * sum(x.get(k) or 0 for x in xs) / m if m else None
        n = min(len(L), n_last); w, cap, kg = float(c.get("w", .15)), float(c.get("cap", .04)), float(c.get("k_games", 6))
        out = {}
        for key, stat in (("usg", "fga"), ("reb", "reb"), ("tas", "ast")):
            a, b = p36(L[:n], stat), p36(L, stat)
            if row.get(key) is None or not a or not b or len(L) <= n:
                continue
            f = 1 + max(-cap, min(cap, w * (a / b - 1) * n / (n + kg)))
            row[key] = row[key] * f
            out[key] = round(f, 3)
        if out:
            row["recency"] = {"last_n": n, "season_games": len(L), "mult": out}
    except Exception:                                   # noqa: BLE001
        pass
    return row


def _vals(r):
    return {k: (round(r[k], 3) if isinstance(r.get(k), float) else r.get(k))
            for k in ("min", "usg", "ts", "reb", "ast", "tov", "tas", "ft_rate")}


# ---- history + potential ---------------------------------------------------------------
def _per36(h):
    gp, mn = _f(h.get("gp")) or 0.0, _f(h.get("min")) or 0.0
    if gp * mn < HIST_MIN or mn <= 0:
        return None
    return {k: (_f(h.get(k)) or 0.0) / mn * 36.0 for k in ("pts", "reb", "ast")} | {"tot_min": gp * mn,
                                                                                  "season": h.get("season_display")}


def seasons(ss):
    """Per-36 lines per completed season from history (+ the file's own season line)."""
    rows = {}
    for h in ss.get("history") or []:
        x = _per36(h)
        if x:
            rows[x["season"]] = x
    av = ss.get("averages") or {}
    if av.get("min") and ss.get("season_display"):
        x = _per36(dict(av, season_display=ss.get("season_display"), gp=av.get("gp") or ss.get("gp")))
        if x:
            rows[x["season"]] = x
    return [rows[k] for k in sorted(rows)]


def potential(ss, age, est=None):
    """{'expected36','ceiling36','potential36','phi','hist':{pts,reb,ast factors}}."""
    t = age_trend(age)
    if est is not None:
        sl = (est.get("draft") or {})
        sel, rnd = sl.get("selection"), sl.get("round")
        bonus = 1.06 if (rnd == 1 and sel and sel <= 5) else 1.04 if (rnd == 1 and sel and sel <= 14) else 1.02
        phi = min(PHI_BOUNDS[1], max(PHI_BOUNDS[0], t * bonus))
        return {"basis": "rookie_draft_slot", "phi": round(phi, 3), "trend": t, "hist": {}}
    rows = seasons(ss)
    if not rows:
        return {"basis": "none", "phi": round(t, 3), "trend": t, "hist": {}}
    last = rows[-1]
    hist = {}
    if len(rows) >= 2:
        prev = rows[-2]
        a, b = last["tot_min"], HIST_W * prev["tot_min"]
        for k in ("pts", "reb", "ast"):
            if last[k] > 0:
                two = (a * last[k] + b * prev[k]) / (a + b)
                fk = min(HIST_BOUNDS[1], max(HIST_BOUNDS[0], two / last[k]))
                if fk < 1.0 and (_f(age) or 99) < HIST_DOWN_MIN_AGE:
                    fk = 1.0
                hist[k] = round(fk, 4)
    base36 = last["pts"] * hist.get("pts", 1.0)
    expected = base36 * t
    best = max(rows, key=lambda r: r["pts"])
    ceil = best["pts"]
    try:
        yrs = int(last["season"][:4]) - int(best["season"][:4])
    except (TypeError, ValueError):
        yrs = 0
    if (_f(age) or 0) >= 30 and yrs > 2:
        ceil *= 0.97 ** (yrs - 2)
    pot = expected + POT_W * max(0.0, ceil - expected)
    phi = min(PHI_BOUNDS[1], max(PHI_BOUNDS[0], pot / last["pts"])) if last["pts"] > 0 else 1.0
    return {"basis": "history", "last36": round(last["pts"], 1), "expected36": round(expected, 1),
            "ceiling36": round(ceil, 1), "ceiling_season": best["season"], "potential36": round(pot, 1),
            "phi": round(phi, 3), "trend": t, "hist": hist}


def adjust_prior(row, pot):
    """2-season history + light age trend on the PRIOR rates. Scoring moves through usage
    and TS (sqrt each, so per-36 scoring moves by the full factor); boards/assists through
    reb%/ast%. Returns the scoring factor applied."""
    h = pot.get("hist") or {}
    t = 1.0 + AGE_TREND_W * ((pot.get("trend") or 1.0) - 1.0)
    f = h.get("pts", 1.0) * t
    s = f ** 0.5
    if row.get("usg"):
        row["usg"] *= s
    if row.get("ts"):
        row["ts"] *= s
    if h.get("reb") and row.get("reb"):
        row["reb"] *= h["reb"]
        for k in ("oreb", "dreb"):
            if row.get(k):
                row[k] *= h["reb"]
    if h.get("ast") and row.get("ast"):
        row["ast"] *= h["ast"]
    row["potential"] = pot
    row["prior_adjust"] = {"hist": h, "age_trend_applied": round(t, 3), "scoring_factor": round(f, 4)}
    return f


def slump_pull(row, prior_row, pot, f_prior):
    """Blended line below the (adjusted) prior -> pull SLUMP_PULL of the way toward potential."""
    pu, pt = prior_row.get("usg") or 0, prior_row.get("ts") or 0
    if not pu or not pt or not row.get("usg") or not row.get("ts"):
        return 1.0
    lvl = (row["usg"] * row["ts"]) / (pu * pt)
    if lvl >= 1.0:
        return 1.0
    pot_rel = max(1.0, (pot.get("phi") or 1.0) / max(1e-6, f_prior))
    target = lvl + SLUMP_PULL * (pot_rel - lvl)
    pull = min(PULL_BOUNDS[1], max(PULL_BOUNDS[0], target / lvl))
    s = pull ** 0.5
    row["usg"] *= s
    row["ts"] *= s
    row.setdefault("prior_adjust", {})["slump_pull"] = round(pull, 4)
    row["prior_adjust"]["level_vs_prior"] = round(lvl, 4)
    return pull


def main(argv):
    if "--snapshot" in argv:
        i = argv.index("--snapshot")
        season = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else None
        snapshot(season)
        return 0
    if "--show" in argv:
        team, slug = argv[argv.index("--show") + 1].split("/")
        p = sim._load_json(sim.team_dir(team) / "players" / f"{slug}.json", default={})
        pf, cf, mn, gp = split(p)
        print(json.dumps({"current_season": current_season(), "prior_season": (pf.get("season_stats") or {}).get("season_display"),
                          "has_current": cf is not None, "cur_min": mn, "cur_gp": gp,
                          "potential": potential(pf.get("season_stats") or {}, p.get("age"))}, indent=1))
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
