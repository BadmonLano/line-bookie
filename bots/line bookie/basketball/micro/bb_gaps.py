# -*- coding: utf-8 -*-
"""bb_gaps.py - game-day gaps (2026-10-20): roster continuity / opening rust, coaching change,
referee crew. Each term has its own switch in config.json "gaps" (env BB_CONT / BB_COACH / BB_REFS
= 1/0 override). Every term is a no-op when its switch is off; the sim never breaks on an error here.

  continuity   share of last season's team minutes played by men still on the roster. Below the
               league mean -> eff_mult down a little, fading to 0 by game N_CONT of the season.
  coach_change new head coach this season -> team pace pulled toward league pace by W_COACH,
               fading to 0 by game N_COACH (scheme data is still last season's staff).
  refs         tonight's crew (data/referees/assignments.json, official.nba.com) -> FT rate and
               foul rate scaled by the crew's shrunk FTA/game vs league (_ref_index.json).
"""
from __future__ import annotations
import json, os
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
K_CONT, N_CONT = float(os.environ.get("BB_CONT_K", "0.04")), 20   # eff hit per 1.0 continuity below mean, games to fade
W_COACH, N_COACH = 0.35, 25        # pace regression weight at game 1, games to fade
REF_SHRINK_N = 40                  # games of league-average prior per referee
REF_BOUNDS = (0.92, 1.08)

# head-coach changes per season (NBA.com coaching tracker). 2025-26: Knicks Brown, Suns Ott,
# Nuggets Adelman, Grizzlies Iisalo (first full year), Blazers Splitter (after game 1).
NEW_COACH = {
    "2026-27": {"bulls", "mavericks", "magic", "bucks", "pelicans", "trailblazers"},
    "2025-26": {"knicks", "suns", "nuggets", "grizzlies", "trailblazers"},
}


def _cfg():
    try:
        c = json.load(open(HERE.parent / "config.json", encoding="utf-8")).get("gaps") or {}
    except Exception:                                  # noqa: BLE001
        c = {}
    out = {}
    for k, env in (("continuity", "BB_CONT"), ("coach_change", "BB_COACH"), ("refs", "BB_REFS")):
        v = os.environ.get(env)
        out[k] = (v == "1") if v in ("0", "1") else bool(c.get(k, False))
    return out


def season_of(d: str) -> str:
    y, m = int(d[:4]), int(d[5:7])
    s = y if m >= 8 else y - 1
    return f"{s}-{str(s + 1)[2:]}"


def _prev(season: str) -> str:
    s = int(season[:4]) - 1
    return f"{s}-{str(s + 1)[2:]}"


_GL = {}


def _gamelogs(season):
    if season not in _GL:
        try:
            g = json.load(open(DATA / "priors" / f"gamelogs_{season}.json", encoding="utf-8"))
            h = g["headers"]
            _GL[season] = [dict(zip(h, r)) for r in g["rows"]]
        except Exception:                              # noqa: BLE001
            _GL[season] = []
    return _GL[season]


def _canon(a):
    try:
        import teamabbr as TA
        return TA.canon(a)
    except Exception:                                  # noqa: BLE001
        return str(a or "").upper()


def _roster_now(folder):
    names = set()
    for f in (DATA / "teams" / folder / "players").glob("*.json"):
        try:
            p = json.load(open(f, encoding="utf-8"))
        except Exception:                              # noqa: BLE001
            continue
        if str(p.get("roster_status") or "").lower() in ("departed", "season_only") or p.get("on_current_roster") is False:
            continue
        if p.get("name"):
            names.add(p["name"].lower())
    return names


_CONT = {}


def continuity(folder, abbr, game_date):
    """(continuity 0..1 or None, games played before game_date this season)."""
    s = season_of(game_date)
    key = (folder, s)
    ab = _canon(abbr)
    if key not in _CONT:
        prev = [r for r in _gamelogs(_prev(s)) if _canon(r["TEAM_ABBREVIATION"]) == ab]
        tot = sum(float(r["MIN"] or 0) for r in prev)
        cur = _gamelogs(s)
        if cur and s != season_of(date.today().isoformat()):
            roster = {r["PLAYER_NAME"].lower() for r in cur if _canon(r["TEAM_ABBREVIATION"]) == ab}
        else:
            roster = _roster_now(folder) | {r["PLAYER_NAME"].lower() for r in cur if _canon(r["TEAM_ABBREVIATION"]) == ab}
        ret = sum(float(r["MIN"] or 0) for r in prev if r["PLAYER_NAME"].lower() in roster)
        _CONT[key] = (ret / tot) if tot > 0 and roster else None
    gp = len({r["GAME_DATE"][:10] for r in _gamelogs(s)
              if _canon(r["TEAM_ABBREVIATION"]) == ab and r["GAME_DATE"][:10] < game_date})
    return _CONT[key], gp


def _league_cont(s):
    k = ("_lg", s)
    if k not in _CONT:
        vals = []
        for d in (DATA / "teams").iterdir():
            tj = d / "team.json"
            if not tj.exists():
                continue
            try:
                ab = json.load(open(tj, encoding="utf-8")).get("abbrev")
            except Exception:                          # noqa: BLE001
                continue
            c, _ = continuity(d.name, ab, f"{s[:4]}-10-01")
            if c is not None:
                vals.append(c)
        _CONT[k] = sum(vals) / len(vals) if vals else None
    return _CONT[k]


_REF = {}


def _ref_index():
    if "idx" not in _REF:
        try:
            idx = json.load(open(DATA / "referees" / "_ref_index.json", encoding="utf-8"))
        except Exception:                              # noqa: BLE001
            idx = {}
        g = sum(v.get("games_with_box") or 0 for v in idx.values())
        lg = (sum(v.get("sum_fta") or 0 for v in idx.values()) / g) if g else None
        lgf = (sum(v.get("sum_fouls") or 0 for v in idx.values()) / g) if g else None
        _REF["idx"], _REF["lg"], _REF["lgf"] = idx, lg, lgf
    return _REF["idx"], _REF["lg"], _REF["lgf"]


def crew_for(game_date, home_folder):
    for fn in ("assignments.json", "assignments_hist.json"):
        try:
            a = json.load(open(DATA / "referees" / fn, encoding="utf-8"))
        except Exception:                              # noqa: BLE001
            continue
        c = (a.get(game_date) or {}).get(home_folder)
        if c:
            return c
    return []


def crew_mults(crew):
    idx, lg, lgf = _ref_index()
    if not crew or not lg:
        return 1.0, 1.0, []
    fm, pm, used = [], [], []
    for nm in crew:
        r = idx.get(str(nm).lower().strip())
        if not r or not r.get("games_with_box"):
            fm.append(1.0); pm.append(1.0); continue
        n = r["games_with_box"]
        fm.append((r["sum_fta"] + REF_SHRINK_N * lg) / (n + REF_SHRINK_N) / lg)
        pm.append((r["sum_fouls"] + REF_SHRINK_N * lgf) / (n + REF_SHRINK_N) / lgf)
        used.append(r.get("name") or nm)
    lo, hi = REF_BOUNDS
    ft = min(hi, max(lo, sum(fm) / len(fm)))
    fl = min(hi, max(lo, sum(pm) / len(pm)))
    return ft, fl, used


def pre(home_pb, away_pb, D, lg, game_date):
    """Before sides are built: continuity -> D[side]['eff_mult']; coach change -> pb['pace']."""
    info = {}
    if not game_date:
        return home_pb, away_pb, info
    cfg = _cfg()
    s = season_of(game_date)
    try:
        if cfg["continuity"]:
            m = _league_cont(s)
            for side, pb in (("home", home_pb), ("away", away_pb)):
                c, gp = continuity(pb.get("folder"), pb.get("abbrev"), game_date)
                if c is None or m is None:
                    continue
                fade = max(0.0, 1.0 - gp / N_CONT)
                mult = 1.0 - K_CONT * (m - c) * fade
                D[side]["eff_mult"] = D[side]["eff_mult"] * mult
                info.setdefault("continuity", {})[side] = {"c": round(c, 3), "lg": round(m, 3), "gp": gp, "eff": round(mult, 4)}
    except Exception as e:                             # noqa: BLE001
        info["continuity_error"] = type(e).__name__
    try:
        if cfg["coach_change"]:
            new = NEW_COACH.get(s) or set()
            lp = lg.get("pace")
            out = []
            for side, pb in (("home", home_pb), ("away", away_pb)):
                if pb.get("folder") in new and lp and pb.get("pace"):
                    _, gp = continuity(pb.get("folder"), pb.get("abbrev"), game_date)
                    w = W_COACH * max(0.0, 1.0 - gp / N_COACH)
                    p2 = lp + (float(pb["pace"]) - lp) * (1.0 - w)
                    info.setdefault("coach_change", {})[side] = {"pace": round(float(pb["pace"]), 2), "to": round(p2, 2), "w": round(w, 3)}
                    pb = dict(pb, pace=p2)
                out.append(pb)
            home_pb, away_pb = out
    except Exception as e:                             # noqa: BLE001
        info["coach_change_error"] = type(e).__name__
    return home_pb, away_pb, info


def post(H, A, home_pb, game_date, info):
    """After sides are built: crew -> scale every player's ft_rate."""
    try:
        if not _cfg()["refs"] or not game_date:
            return info
        crew = crew_for(game_date, home_pb.get("folder"))
        ft, fl, used = crew_mults(crew)
        if crew:
            for S in (H, A):
                fr = S.get("ft_rate") or {}
                for k in list(fr):
                    fr[k] = fr[k] * ft
            info["refs"] = {"crew": crew, "known": used, "ft_mult": round(ft, 4), "foul_mult": round(fl, 4)}
    except Exception as e:                             # noqa: BLE001
        info["refs_error"] = type(e).__name__
    return info
