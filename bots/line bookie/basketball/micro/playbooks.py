# -*- coding: utf-8 -*-
r"""
playbooks.py - fill each team's empty playbook fields from free public data (2026-10-17).

Source: stats.nba.com (home IP only; the same headers/fetcher as team_tracker.py):
  leaguedashteamshotlocations  Base + Opponent, By Zone   -> shot_profile / opp_shot_profile
  leaguedashptstats (Team)     Drives, CatchShoot, PullUpShot, PostTouch, ElbowTouch, Passing
                                                           -> tracking (offense)
  leaguedashteamclutch         Advanced, last 5 min +-5   -> tendencies.late_game
  leaguedashteamstats          Advanced, Period=1          -> tendencies.first_quarter_openers
  already on disk: Synergy play types (offense + what each defense allows)
Filled (offensive_scheme.json):  shot_profile, favored_sets, tracking
Filled (defensive_scheme.json):  opp_shot_profile, coverage_scheme, pnr_coverage, switch_rate,
                                 blitz_rate, matchup_tendencies
Filled (tendencies.json):        first_quarter_openers, late_game, situational, notes
No free public source charts PnR coverage, switches or blitzes, so those four are DERIVED
proxies from what each defense allows (play types + shot zones), flagged in "_derived":
  switch_rate  0.30 + 0.10 x z(opponent isolation share)           (switching invites isos)
  blitz_rate   0.12 + 0.05 x z(opponent roll-man share of PnR)     (traps put the ball in the roller's hands)
  pnr_coverage drop      opp rim share low + opp mid-range share high
               switch    switch_rate >= 0.40
               aggressive (hedge/blitz) blitz_rate >= 0.17
               mixed     otherwise
  coverage_scheme  pack-the-paint / run-off-the-line / balanced from opp rim vs 3PA shares
Curated values are never overwritten: a field is only (re)written when it is empty or was
written by this module before (listed in _derived.fields). ato_plays stays empty (no free data).
Season: the current season once it has REG_MIN_GAMES league games, else the last completed one.
Updater job 'playbooks' (weekly, home IP, isolated child). BB_PLAYBOOK_OUT=<dir> = dry write
(tests): files go to <dir>\<team>\*.json instead of the team folders.
"""
import asyncio
import json
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REG_MIN_GAMES = 150
ZONES = ["rim", "paint", "mid", "lc3", "rc3", "atb3", "backcourt", "c3"]
TRACK = {
    "Drives": {"DRIVES": "drives", "DRIVE_FGA": "drive_fga", "DRIVE_PTS": "drive_pts", "DRIVE_PASSES_PCT": "drive_pass_pct",
               "DRIVE_FG_PCT": "drive_fg_pct"},
    "CatchShoot": {"CATCH_SHOOT_FGA": "cs_fga", "CATCH_SHOOT_FG3A": "cs_fg3a", "CATCH_SHOOT_EFG_PCT": "cs_efg"},
    "PullUpShot": {"PULL_UP_FGA": "pu_fga", "PULL_UP_FG3A": "pu_fg3a", "PULL_UP_EFG_PCT": "pu_efg"},
    "PostTouch": {"POST_TOUCHES": "post_touches", "POST_TOUCH_PTS": "post_pts"},
    "ElbowTouch": {"ELBOW_TOUCHES": "elbow_touches", "ELBOW_TOUCH_PTS": "elbow_pts"},
    "Passing": {"PASSES_MADE": "passes", "AST": "ast", "POTENTIAL_AST": "potential_ast"},
}
PT_NAMES = {"PRBallHandler": "PnR ball-handler", "PRRollman": "PnR roll man", "Spotup": "spot-up",
            "Isolation": "isolation", "Postup": "post-up", "Handoff": "handoffs (DHO)", "OffScreen": "off-screen",
            "Cut": "cuts", "Transition": "transition", "OffRebound": "putbacks"}
FULL = {"SeasonType": "Regular Season", "PerMode": "PerGame", "LeagueID": "00", "College": "", "Conference": "",
        "Country": "", "DateFrom": "", "DateTo": "", "Division": "", "DraftPick": "", "DraftYear": "",
        "GameScope": "", "GameSegment": "", "Height": "", "LastNGames": 0, "Location": "", "Month": 0,
        "OpponentTeamID": 0, "Outcome": "", "PORound": 0, "PaceAdjust": "N", "Period": 0,
        "PlayerExperience": "", "PlayerPosition": "", "PlusMinus": "N", "Rank": "N", "SeasonSegment": "",
        "ShotClockRange": "", "StarterBench": "", "TeamID": 0, "VsConference": "", "VsDivision": "",
        "Weight": "", "ISTRound": ""}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pick_season():
    import updater as UP
    cur = UP.current_season()
    try:
        return cur if UP.regular_games_played(cur) >= REG_MIN_GAMES else UP.last_completed()
    except Exception:                                # noqa: BLE001
        return UP.last_completed()


def _rows(d):
    rs = d.get("resultSets")
    if isinstance(rs, dict):
        rs = [rs]
    if not rs:
        return [], None
    return rs[0].get("rowSet") or [], rs[0].get("headers")


async def fetch_all(season):
    import team_tracker as T
    base = dict(FULL, Season=season)
    out = {"season": season, "shot_off": {}, "shot_opp": {}, "track": {}, "clutch": {}, "q1": {}, "errors": []}
    for key, mt in (("shot_off", "Base"), ("shot_opp", "Opponent")):
        rows, _ = _rows(await T.nba_stats_get("leaguedashteamshotlocations",
                                              dict(base, DistanceRange="By Zone", MeasureType=mt)))
        for r in rows:
            z = {}
            for i, nm in enumerate(ZONES):
                fgm, fga, pct = r[2 + 3 * i: 5 + 3 * i]
                z[nm] = {"fgm": fgm, "fga": fga, "fg_pct": pct}
            out[key][str(r[0])] = z
        if not rows:
            out["errors"].append(key)
        await asyncio.sleep(1.0)
    for pt, cols in TRACK.items():
        rows, hdr = _rows(await T.nba_stats_get("leaguedashptstats", dict(base, PlayerOrTeam="Team", PtMeasureType=pt)))
        for r in rows:
            d = dict(zip(hdr, r))
            t = out["track"].setdefault(str(d.get("TEAM_ID")), {})
            for c, nm in cols.items():
                if d.get(c) is not None:
                    t[nm] = d[c]
        if not rows:
            out["errors"].append(pt)
        await asyncio.sleep(1.0)
    for key, extra in (("clutch", dict(MeasureType="Advanced", ClutchTime="Last 5 Minutes",
                                       AheadBehind="Ahead or Behind", PointDiff=5)),
                       ("q1", dict(MeasureType="Advanced", Period=1))):
        ep = "leaguedashteamclutch" if key == "clutch" else "leaguedashteamstats"
        rows, hdr = _rows(await T.nba_stats_get(ep, dict(base, **extra)))
        for r in rows:
            d = dict(zip(hdr, r))
            out[key][str(d.get("TEAM_ID"))] = {k: d.get(k) for k in ("GP", "MIN", "OFF_RATING", "DEF_RATING",
                                                                     "NET_RATING", "PACE", "TM_TOV_PCT", "EFG_PCT")}
        if not rows:
            out["errors"].append(key)
        await asyncio.sleep(1.0)
    return out


# ── derivations ─────────────────────────────────────────────────────────────────────────
def profile(z):
    """zone dict -> shares of FGA + FG% (rim, paint, mid, corner3, above-break3, three)."""
    if not z:
        return {}
    fga = {k: float((z.get(k) or {}).get("fga") or 0) for k in ZONES}
    tot = fga["rim"] + fga["paint"] + fga["mid"] + fga["lc3"] + fga["rc3"] + fga["atb3"] + fga["backcourt"]
    if tot <= 0:
        return {}
    c3 = fga["lc3"] + fga["rc3"]
    pct = lambda k: (z.get(k) or {}).get("fg_pct")  # noqa: E731
    return {"fga_pg": round(tot, 1),
            "rim_share": round(fga["rim"] / tot, 3), "paint_share": round(fga["paint"] / tot, 3),
            "mid_share": round(fga["mid"] / tot, 3), "corner3_share": round(c3 / tot, 3),
            "atb3_share": round(fga["atb3"] / tot, 3), "three_share": round((c3 + fga["atb3"]) / tot, 3),
            "rim_fg": pct("rim"), "paint_fg": pct("paint"), "mid_fg": pct("mid"), "c3_fg": pct("c3"),
            "atb3_fg": pct("atb3")}


def _z(v, xs):
    xs = [x for x in xs if x is not None]
    if v is None or len(xs) < 5:
        return 0.0
    sd = statistics.pstdev(xs) or 1.0
    return (v - statistics.mean(xs)) / sd


def _clip(x, lo, hi):
    return max(lo, min(hi, x))


def derive(raw, teams_meta, existing):
    """-> {folder: {'off': {...}, 'def': {...}, 'tend': {...}}} using raw fetches + playbooks on disk."""
    season = raw["season"]
    byid = {str(m.get("nba_team_id")): f for f, m in teams_meta.items() if m.get("nba_team_id")}
    prof_o = {f: profile(raw["shot_off"].get(t)) for t, f in byid.items()}
    prof_d = {f: profile(raw["shot_opp"].get(t)) for t, f in byid.items()}
    track = {f: raw["track"].get(t) or {} for t, f in byid.items()}
    # league means
    def lg(key, src):
        v = [p.get(key) for p in src.values() if p and p.get(key) is not None]
        return statistics.mean(v) if v else None
    ex_off = {f: (existing.get(f) or {}).get("off") or {} for f in byid.values()}
    ex_def = {f: (existing.get(f) or {}).get("def") or {} for f in byid.values()}
    ptf = {f: {t: (v or {}).get("poss_pct") for t, v in (ex_off[f].get("play_type_frequency") or {}).items()}
           for f in byid.values()}
    ptp = {f: {t: (v or {}).get("ppp") for t, v in (ex_off[f].get("play_type_frequency") or {}).items()}
           for f in byid.values()}
    dpt = {}
    for f in byid.values():
        d = {}
        for src in (ex_def[f].get("opponent_play_types_extra") or {}, ex_def[f].get("opponent_play_types") or {}):
            for t, v in src.items():
                d[t] = (v or {}).get("poss_pct")
        dpt[f] = d
    lg_ptf = {t: statistics.mean([ptf[f][t] for f in ptf if ptf[f].get(t)]) for t in PT_NAMES
              if any(ptf[f].get(t) for f in ptf)}
    iso_allowed = {f: dpt[f].get("Isolation") for f in dpt}
    roll_share = {}
    for f in dpt:
        a, b = dpt[f].get("PRRollman"), dpt[f].get("PRBallHandler")
        roll_share[f] = (a / (a + b)) if a and b else None
    out = {}
    for f in byid.values():
        po, pdv, tr = prof_o.get(f) or {}, prof_d.get(f) or {}, track.get(f) or {}
        off, de, tend = {}, {}, {}
        if po:
            off["shot_profile"] = dict(po, vs_league={k: round(po[k] - lg(k, prof_o), 3) for k in
                                                      ("rim_share", "mid_share", "three_share", "corner3_share")
                                                      if po.get(k) is not None and lg(k, prof_o) is not None},
                                       season=season, source="stats.nba.com leaguedashteamshotlocations")
        if tr:
            off["tracking"] = dict(tr, season=season, source="stats.nba.com leaguedashptstats (team)")
        # favored sets: biggest play types by share, weighted by how far above league they sit
        sets = []
        for t, s in (ptf[f] or {}).items():
            if t not in PT_NAMES or not s or t in ("OffRebound",):
                continue
            l = lg_ptf.get(t) or s
            sets.append((s * (s / l), t, s, s - l, ptp[f].get(t)))
        sets.sort(reverse=True)
        fav = []
        for _, t, s, d, ppp in sets[:3]:
            fav.append(f"{PT_NAMES[t]} {s * 100:.0f}% ({d * 100:+.0f} vs lg{f', {ppp:.2f} ppp' if ppp else ''})")
        if tr and lg("drives", track) and tr.get("drives"):
            dz = _z(tr.get("drives"), [x.get("drives") for x in track.values()])
            if dz >= 0.8:
                fav.append(f"drive-and-kick ({tr['drives']:.0f} drives/g, top third)")
        if tr and tr.get("elbow_touches") is not None:
            ez = _z(tr.get("elbow_touches"), [x.get("elbow_touches") for x in track.values()])
            if ez >= 1.0:
                fav.append(f"elbow / horns actions ({tr['elbow_touches']:.1f} elbow touches/g)")
        if tr and tr.get("post_touches") is not None:
            pz = _z(tr.get("post_touches"), [x.get("post_touches") for x in track.values()])
            if pz >= 1.0:
                fav.append(f"post feeds ({tr['post_touches']:.1f} post touches/g)")
        if fav:
            off["favored_sets"] = fav[:5]
        # defense
        if pdv:
            de["opp_shot_profile"] = dict(pdv, vs_league={k: round(pdv[k] - lg(k, prof_d), 3) for k in
                                                          ("rim_share", "mid_share", "three_share", "rim_fg")
                                                          if pdv.get(k) is not None and lg(k, prof_d) is not None},
                                          season=season, source="stats.nba.com shot locations (opponent)")
        zi = _z(iso_allowed.get(f), list(iso_allowed.values()))
        zr = _z(roll_share.get(f), list(roll_share.values()))
        if iso_allowed.get(f) is not None:
            de["switch_rate"] = round(_clip(0.30 + 0.10 * zi, 0.10, 0.60), 2)
        if roll_share.get(f) is not None:
            de["blitz_rate"] = round(_clip(0.12 + 0.05 * zr, 0.02, 0.30), 2)
        zrim = _z(pdv.get("rim_share"), [p.get("rim_share") for p in prof_d.values() if p]) if pdv else 0.0
        zmid = _z(pdv.get("mid_share"), [p.get("mid_share") for p in prof_d.values() if p]) if pdv else 0.0
        z3 = _z(pdv.get("three_share"), [p.get("three_share") for p in prof_d.values() if p]) if pdv else 0.0
        if pdv or iso_allowed.get(f) is not None:
            if pdv and zrim <= -0.4 and zmid >= 0.3:
                cov = "drop"
            elif de.get("switch_rate", 0) >= 0.40:
                cov = "switch"
            elif de.get("blitz_rate", 0) >= 0.17:
                cov = "aggressive (hedge/blitz)"
            else:
                cov = "mixed"
            de["pnr_coverage"] = cov
        if pdv:
            if zrim <= -0.5 and z3 >= 0.3:
                de["coverage_scheme"] = "pack the paint (concedes threes)"
            elif z3 <= -0.5 and zrim >= 0.3:
                de["coverage_scheme"] = "run shooters off the line (concedes rim)"
            else:
                de["coverage_scheme"] = "balanced"
            mt = []
            if zrim >= 0.8:
                mt.append(f"gives up rim attempts ({pdv['rim_share'] * 100:.0f}% of opp FGA)")
            if z3 >= 0.8:
                mt.append(f"gives up threes ({pdv['three_share'] * 100:.0f}% of opp FGA)")
            if zi >= 0.8:
                mt.append("teams isolate against it")
            if zr >= 0.8:
                mt.append("roll men get the ball a lot")
            de["matchup_tendencies"] = mt
        # tendencies.json
        q1, cl = raw["q1"].get(next((t for t, x in byid.items() if x == f), ""), {}), \
            raw["clutch"].get(next((t for t, x in byid.items() if x == f), ""), {})
        if q1.get("NET_RATING") is not None:
            tend["first_quarter_openers"] = [f"1Q net {q1['NET_RATING']:+.1f} (off {q1.get('OFF_RATING')}, def "
                                             f"{q1.get('DEF_RATING')}), pace {q1.get('PACE')}"]
        if cl.get("NET_RATING") is not None:
            tend["late_game"] = [f"clutch (last 5 min, +-5) net {cl['NET_RATING']:+.1f} over {cl.get('GP')} games, "
                                 f"off {cl.get('OFF_RATING')}, TOV% {cl.get('TM_TOV_PCT')}"]
        sit = []
        trn = (ptf[f] or {}).get("Transition")
        if trn and lg_ptf.get("Transition"):
            sit.append(f"transition {trn * 100:.0f}% of possessions ({(trn - lg_ptf['Transition']) * 100:+.0f} vs lg)")
        if po:
            sit.append(f"shot diet: rim {po['rim_share'] * 100:.0f}%, mid {po['mid_share'] * 100:.0f}%, "
                       f"3PA {po['three_share'] * 100:.0f}% (corner {po['corner3_share'] * 100:.0f}%)")
        if tr.get("pu_fga") and tr.get("cs_fga"):
            sit.append(f"pull-up {tr['pu_fga']:.0f} / catch-and-shoot {tr['cs_fga']:.0f} FGA per game")
        if sit:
            tend["situational"] = sit
        out[f] = {"off": off, "def": de, "tend": tend}
    return out


def _merge(cur, new, src, season):
    """Write a field only when empty or previously derived here. Returns (doc, fields_written)."""
    meta = cur.get("_derived") or {}
    mine = set(meta.get("fields") or [])
    wrote = []
    for k, v in new.items():
        have = cur.get(k)
        empty = have in (None, "", [], {})
        if empty or k in mine:
            cur[k] = v
            wrote.append(k)
            mine.add(k)
    if wrote:
        cur["_derived"] = {"fields": sorted(mine), "source": src, "season": season, "updated": _now(),
                           "by": "playbooks.py"}
    return cur, wrote


def _save(p, doc):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def run(dry=False, raw=None):
    import jengine as sim
    cfg = sim.load_teams_config()
    meta = {(m.get("folder") or f): m for f, m in cfg.items()}
    season = pick_season()
    if raw is None:
        raw = asyncio.run(fetch_all(season))
    if not raw["shot_off"] and not raw["track"]:
        raise RuntimeError("stats.nba.com returned nothing (blocked/throttled?) - nothing written")
    existing = {}
    for f in meta:
        pd = sim.team_dir(f) / "playbook"
        existing[f] = {"off": sim._load_json(pd / "offensive_scheme.json", default={}),
                       "def": sim._load_json(pd / "defensive_scheme.json", default={}),
                       "tend": sim._load_json(pd / "tendencies.json", default={})}
    der = derive(raw, meta, existing)
    out_dir = os.environ.get("BB_PLAYBOOK_OUT")
    src = "stats.nba.com (shot zones, tracking, clutch, 1Q, synergy) + derived coverage proxies"
    filled = {"off": 0, "def": 0, "tend": 0}
    fields = {}
    for f, d in der.items():
        for part, fn in (("off", "offensive_scheme.json"), ("def", "defensive_scheme.json"),
                         ("tend", "tendencies.json")):
            cur = dict(existing[f][part])
            if part == "tend" and d[part]:
                cur.setdefault("team", f)
                if cur.get("source") in (None, "needs_scrape"):
                    cur["source"] = "derived: stats.nba.com"
                cur.setdefault("ato_plays", [])
                cur.setdefault("notes", [])
                if not cur["notes"]:
                    d[part]["notes"] = ["ato_plays: no free public source; left empty"]
            doc, wrote = _merge(cur, d[part], src, raw["season"])
            for w in wrote:
                fields[w] = fields.get(w, 0) + 1
            if wrote:
                filled[part] += 1
                if not dry:
                    p = (Path(out_dir) / f / fn) if out_dir else (sim.team_dir(f) / "playbook" / fn)
                    _save(p, doc)
    return {"season": raw["season"], "teams": len(der), "files_written": filled, "fields": fields,
            "errors": raw.get("errors"), "dry": dry, "out": out_dir or "team folders"}


def coverage_report():
    """% of the 30 teams with each playbook field non-empty (no network)."""
    import jengine as sim
    cfg = sim.load_teams_config()
    keys = {"offensive_scheme.json": ["favored_sets", "shot_profile", "tracking"],
            "defensive_scheme.json": ["opp_shot_profile", "coverage_scheme", "pnr_coverage", "switch_rate",
                                      "blitz_rate", "matchup_tendencies"],
            "tendencies.json": ["first_quarter_openers", "ato_plays", "late_game", "situational"]}
    out_dir = os.environ.get("BB_PLAYBOOK_OUT")
    res = {}
    for fn, ks in keys.items():
        for k in ks:
            n = 0
            for f, m in cfg.items():
                f = m.get("folder") or f
                p = (Path(out_dir) / f / fn) if out_dir and (Path(out_dir) / f / fn).exists() \
                    else sim.team_dir(f) / "playbook" / fn
                v = sim._load_json(p, default={}).get(k)
                n += v not in (None, "", [], {})
            res[f"{fn.split('.')[0]}.{k}"] = round(100.0 * n / max(1, len(cfg)), 0)
    return res


if __name__ == "__main__":
    import sys
    if "--coverage" in sys.argv:
        print(json.dumps(coverage_report(), indent=1))
    else:
        print(json.dumps(run(dry="--dry" in sys.argv), indent=1))
