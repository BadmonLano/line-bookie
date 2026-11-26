# -*- coding: utf-8 -*-
r"""
bb_roles.py - NBA player roles + derived attributes (box prototype, 2026-10-18).

Inputs (all permitted, already collected):
  player files   season_stats (averages, advanced, shooting, clutch), note_card play_types
  NBA tracking   data/_roles/nba_tracking_<season>.json: speed/distance, touches/time of poss,
                 drives, contested rebounds, hustle (deflections, contests, screen assists, boxouts)
Outputs data/_roles/bb_roles.json keyed by player slug:
  role (label + secondary), attributes 0-100 (league percentile among >= 10 mpg players,
  shrunk toward 50 on small samples), engine factors:
    fade      in-game load factor from distance run per minute (Q4 efficiency fade)
    clutch_eff   clutch FG% vs season FG%, shrunk (cap +-6%)
    clutch_use   clutch FGA/min vs season FGA/min, shrunk (cap +-25%)
  updated / data_through stamps.
No ratings from games (2K/EA). Nothing here is fetched; the fetch lives in nba_refresh (machine).
"""
import glob
import json
import math
import os
import statistics
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data")
TEAMS = os.path.join(DATA, "teams")
RDIR = os.path.join(DATA, "_roles")
OUT = os.path.join(RDIR, "bb_roles.json")
MIN_MPG, MIN_GP = 10.0, 10
CLUTCH_K = 60.0          # clutch FGA (season total) for half weight
CLUTCH_EFF_CAP, CLUTCH_USE_CAP = 0.06, 0.25
FADE_K = 0.012           # Q4 efficiency per sd of distance-per-minute above league (applied x min-share)


def _track(season="2025-26"):
    f = os.path.join(RDIR, "nba_tracking_%s.json" % season)
    if not os.path.exists(f):
        return {}, None
    d = json.load(open(f, encoding="utf-8"))
    by = {}
    for sec, rows in (d.get("data") or {}).items():
        for r in rows:
            by.setdefault(r["PLAYER_ID"], {})[sec] = r
    return by, d.get("fetched")


def _f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _players():
    for f in glob.glob(os.path.join(TEAMS, "*", "players", "*.json")):
        try:
            p = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        if not p.get("on_current_roster"):
            continue
        yield os.path.basename(os.path.dirname(os.path.dirname(f))), p


def _feat(p, tr):
    ss = p.get("season_stats") or {}
    av = ss.get("averages") or {}
    ad = ss.get("advanced") or {}
    sh = ss.get("shooting") or {}
    pt = (p.get("note_card") or {}).get("play_types") or {}
    mpg, gp = _f(av.get("min")), _f(av.get("gp") or ss.get("gp"))
    per36 = 36.0 / mpg if mpg else 0.0
    sd = tr.get("speed_distance") or {}
    po = tr.get("possessions") or {}
    rb = tr.get("rebounding") or {}
    dr = tr.get("drives") or {}
    hu = tr.get("hustle") or {}
    tmin = _f(sd.get("MIN")) or mpg
    t36 = 36.0 / tmin if tmin else 0.0
    hmin = _f(hu.get("MIN")) or tmin
    h36 = 36.0 / hmin if hmin else 0.0
    ptf = {k: _f((v or {}).get("poss_pct")) for k, v in pt.items()}
    cs = sh.get("catch_shoot") or {}
    pu = sh.get("pull_up") or {}
    F = {
        "mpg": mpg, "gp": gp,
        "speed": _f(sd.get("AVG_SPEED")) or None,
        "speed_off": _f(sd.get("AVG_SPEED_OFF")) or None,
        "dist36": _f(sd.get("DIST_MILES")) * t36 if sd else None,
        "touch36": _f(po.get("TOUCHES")) * t36 if po else None,
        "top36": _f(po.get("TIME_OF_POSS")) * t36 if po else None,
        "drib": _f(po.get("AVG_DRIB_PER_TOUCH")) if po else None,
        "post36": _f(po.get("POST_TOUCHES")) * t36 if po else None,
        "elbow36": _f(po.get("ELBOW_TOUCHES")) * t36 if po else None,
        "drive36": _f(dr.get("DRIVES")) * t36 if dr else None,
        "drive_fg": _f(dr.get("DRIVE_FG_PCT")) if dr else None,
        "creb36": (_f(rb.get("OREB_CONTEST")) + _f(rb.get("DREB_CONTEST"))) * t36 if rb else None,
        "defl36": _f(hu.get("DEFLECTIONS")) * h36 if hu else None,
        "cont36": _f(hu.get("CONTESTED_SHOTS")) * h36 if hu else None,
        "cont2_36": _f(hu.get("CONTESTED_SHOTS_2PT")) * h36 if hu else None,
        "scr36": _f(hu.get("SCREEN_ASSISTS")) * h36 if hu else None,
        "loose36": _f(hu.get("LOOSE_BALLS_RECOVERED")) * h36 if hu else None,
        "box36": _f(hu.get("BOX_OUTS")) * h36 if hu else None,
        "ast36": _f(av.get("ast")) * per36, "reb36": _f(av.get("reb")) * per36,
        "blk36": _f(av.get("blk")) * per36, "stl36": _f(av.get("stl")) * per36,
        "tpa36": _f(av.get("tpa")) * per36, "fta36": _f(av.get("fta")) * per36,
        "tp_pct": _f(av.get("tp_pct")) / 100.0 if _f(av.get("tp_pct")) > 1 else _f(av.get("tp_pct")),
        "ft_pct": _f(av.get("ft_pct")) / 100.0 if _f(av.get("ft_pct")) > 1 else _f(av.get("ft_pct")),
        "usg": _f(ad.get("usg_pct")), "ts": _f(ad.get("ts_pct")),
        "cs_fga": _f(cs.get("fga")), "pu_fga": _f(pu.get("fga")),
        "pt": ptf,
        "height": _height(p.get("height")),
        "pos": p.get("position"),
    }
    return F


def _height(h):
    """'6' 7"' or inches -> inches."""
    if isinstance(h, (int, float)):
        return float(h) or None
    try:
        ft, inch = str(h).replace('"', "").split("'")
        return int(ft) * 12 + int(inch.strip() or 0)
    except Exception:
        return None


PT_MEAN = {}   # league mean play-type share (filled in build)


def _pct_fn(vals):
    v = sorted(x for x in vals if x is not None)
    n = len(v)

    def f(x):
        if x is None or not n:
            return None
        lo = sum(1 for y in v if y < x)
        eq = sum(1 for y in v if y == x)
        return 100.0 * (lo + 0.5 * eq) / n
    return f


ATTR = {   # attribute -> [(feature, weight)]; percentile-averaged
    "speed": [("speed_off", 0.6), ("speed", 0.4)],
    "motor": [("dist36", 0.6), ("loose36", 0.2), ("defl36", 0.2)],
    "ball_handling": [("top36", 0.45), ("drib", 0.35), ("pu_fga", 0.2)],
    "driving": [("drive36", 0.7), ("drive_fg", 0.3)],
    "shooting": [("tpa36", 0.4), ("tp_pct", 0.4), ("ft_pct", 0.2)],
    "playmaking": [("ast36", 0.7), ("touch36", 0.3)],
    "post_play": [("post36", 0.8), ("elbow36", 0.2)],
    "rebounding": [("creb36", 0.6), ("reb36", 0.25), ("box36", 0.15)],
    "rim_protection": [("blk36", 0.5), ("cont2_36", 0.5)],
    "perimeter_defense": [("defl36", 0.5), ("stl36", 0.3), ("cont36", 0.2)],
    "screening": [("scr36", 1.0)],
}
TRACKED = {"speed", "speed_off", "dist36", "touch36", "top36", "drib", "post36", "elbow36", "drive36",
           "drive_fg", "creb36", "defl36", "cont36", "cont2_36", "scr36", "loose36", "box36"}


def _role(F, A):
    """Highest of: play-type share vs league mean (ratio) + attribute lean. Labels are
    descriptive only; the engine uses the attributes / play types themselves."""
    pt = F["pt"]
    r = lambda *ks: min(2.5, sum(pt.get(k, 0.0) for k in ks) / max(1e-6, sum(PT_MEAN.get(k, 0.05) for k in ks)))
    a = lambda k: ((A.get(k) or 50) - 50) / 50.0
    h = F["height"] or 78
    big = h >= 81 or a("rim_protection") + a("rebounding") > 0.6
    cand = {
        "primary ball handler": r("PRBallHandler", "Isolation") + 0.6 * a("ball_handling"),
        "movement shooter": r("OffScreen", "Handoff") + 0.3 * a("motor") + 0.3 * a("shooting"),
        "3-and-D wing": r("Spotup") + 0.4 * a("perimeter_defense") + 0.3 * a("shooting") - (0.5 if big else 0),
        "slasher": r("Cut", "Transition") + 0.5 * a("driving") - (0.4 if big else 0),
        "post scorer": r("Postup") * 0.8 + 0.4 * a("post_play"),
        "roll man / rim runner": (r("PRRollman", "Cut") + 0.4 * a("rim_protection")) if big else 0.0,
        "stretch big": (r("Spotup") + 0.8 * a("shooting")) if big else 0.0,
        "playmaking hub": (1.2 + 1.5 * a("playmaking") + 0.3 * a("post_play")) if (A.get("playmaking") or 0) >= 80 and h >= 78 else 0.0,
    }
    if not any(pt.values()):                            # no play-type sample: position + attributes, flagged estimated
        pos = str(F.get("pos") or "").upper()[:1]
        if big or pos == "C":
            return "roll man / rim runner", ("stretch big" if a("shooting") > 0.2 else "post scorer"), True
        if pos == "G" and a("ball_handling") >= 0.1:
            return "primary ball handler", "movement shooter", True
        return "3-and-D wing", ("slasher" if a("driving") > a("shooting") else "movement shooter"), True
    if r("PRBallHandler", "Isolation") < 0.9:           # a lead handler actually runs the pick-and-roll / isos
        cand["primary ball handler"] -= 0.5
    o = sorted(cand.items(), key=lambda kv: -kv[1])
    return o[0][0], o[1][0], False


def build(season="2025-26"):
    tr, fetched = _track(season)
    rows = []
    for team, p in _players():
        F = _feat(p, tr.get(p.get("nba_player_id"), {}) if p.get("nba_player_id") else {})
        rows.append((team, p, F))
    pool = [F for _, _, F in rows if F["mpg"] >= MIN_MPG and F["gp"] >= MIN_GP]
    PT_MEAN.clear()
    for k in {k for F in pool for k in F["pt"]}:
        PT_MEAN[k] = statistics.mean(F["pt"].get(k, 0.0) for F in pool)
    # league clutch-vs-season FG ratio (clutch shooting is lower for everybody)
    _cr = []
    for _, p, F in rows:
        ss = p.get("season_stats") or {}; cl = ss.get("clutch") or {}; av = ss.get("averages") or {}
        fg = _f(av.get("fg_pct")); fg = fg / 100.0 if fg > 1 else fg
        if fg and _f(cl.get("fga")) * _f(cl.get("gp")) >= 20 and cl.get("fg_pct") is not None:
            _cr.append((_f(cl["fg_pct"]) / fg, _f(cl["fga"]) * _f(cl["gp"])))
    lg_cr = sum(a * w for a, w in _cr) / sum(w for _, w in _cr) if _cr else 1.0
    keys = {k for k in pool[0] if k not in ("pt",)} if pool else set()
    pf = {k: _pct_fn([F[k] for F in pool]) for k in keys}
    d36 = [F["dist36"] / 36.0 for F in pool if F["dist36"]]
    dmu, dsd = (statistics.mean(d36), statistics.pstdev(d36) or 1.0) if d36 else (0.0, 1.0)
    out = {}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        prev = (json.load(open(OUT, encoding="utf-8")).get("players") or {}) if os.path.exists(OUT) else {}
    except Exception:
        prev = {}
    for team, p, F in rows:
        # sample shrink: ~ half weight at 400 minutes
        mins = F["mpg"] * F["gp"]
        rel = mins / (mins + 400.0)
        A, est = {}, []
        for a, comps in ATTR.items():
            num = den = 0.0
            tracked = False
            for k, w in comps:
                v = pf[k](F[k]) if k in pf else None
                if v is not None:
                    num += w * v; den += w
                    tracked |= k in TRACKED
            if den:
                A[a] = round(50 + rel * (num / den - 50))
            else:
                A[a] = 50; est.append(a)
        role, second, role_est = _role(F, A)
        ss = p.get("season_stats") or {}
        cl = ss.get("clutch") or {}
        av = ss.get("averages") or {}
        fg = _f(av.get("fg_pct")); fg = fg / 100.0 if fg > 1 else fg
        c_n = _f(cl.get("fga")) * _f(cl.get("gp"))
        w = c_n / (c_n + CLUTCH_K) if c_n else 0.0
        ce = cu = 1.0
        if w and fg and cl.get("fg_pct") is not None:
            ce = 1 + max(-CLUTCH_EFF_CAP, min(CLUTCH_EFF_CAP, w * (_f(cl["fg_pct"]) / fg / lg_cr - 1)))
        if w and _f(cl.get("min")) and F["mpg"] and _f(av.get("fga")):
            ratio = (_f(cl["fga"]) / _f(cl["min"])) / (_f(av["fga"]) / F["mpg"])
            cu = 1 + max(-CLUTCH_USE_CAP, min(CLUTCH_USE_CAP, w * (ratio - 1)))
        dz = ((F["dist36"] / 36.0 - dmu) / dsd) if F["dist36"] else 0.0
        key = p.get("slug") or p["name"]
        out[key] = {
            "name": p["name"], "team": team, "nba_id": p.get("nba_player_id"),
            "role": role, "role2": second, "role_est": role_est, "attributes": A,
            "estimated": est + (["speed", "motor"] if not F["speed"] else []),
            "tracking": bool(F["speed"]),
            "fade_z": round(max(-2.0, min(2.5, dz)), 2),
            "clutch_eff": round(ce, 3), "clutch_use": round(cu, 3),
            "mpg": round(F["mpg"], 1), "gp": int(F["gp"]),
            "updated": now, "data_through": fetched,
            "inj": _inj_key(p),
        }
        old = prev.get(key) or {}
        same = all(old.get(k) == out[key].get(k) for k in ("team", "role", "role2", "attributes", "fade_z",
                                                             "clutch_eff", "clutch_use"))
        if same and old.get("updated"):                 # per-player stamp moves only when his numbers move
            out[key]["updated"] = old["updated"]
    os.makedirs(RDIR, exist_ok=True)
    json.dump({"built": now, "season": season, "lg_clutch_fg_ratio": round(lg_cr, 4), "players": out}, open(OUT, "w", encoding="utf-8"), indent=0)
    return out


_CACHE = None

# ── refresh (updater.py jobs 'roles' daily, 'roles_tracking' weekly, triggered on trade / injury return) ──
TRACK_ENDPOINTS = (("speed_distance", "leaguedashptstats", "SpeedDistance"),
                   ("possessions", "leaguedashptstats", "Possessions"),
                   ("rebounding", "leaguedashptstats", "Rebounding"),
                   ("drives", "leaguedashptstats", "Drives"),
                   ("hustle", "leaguehustlestatsplayer", None))
TRACK_PAUSE_S = 3.0          # polite: one request every 3 s (stats.nba.com is rate-limit-happy)
STALE_ROLES_H, STALE_TRACK_D = 48, 10


def _inj_key(p):
    s = str(p.get("injury_status") or "").lower()
    return "out" if any(w in s for w in ("out", "injur", "suspend", "doubt")) else "ok"


def fetch_tracking(season, dry=False):
    """NBA tracking (speed/distance, touches, contested boards, drives, hustle), player level.
    stats.nba.com needs the home IP; 5 requests, TRACK_PAUSE_S apart. Atomic write; an empty pull
    never overwrites a good file."""
    import asyncio
    import team_tracker as T
    FULL = {"SeasonType": "Regular Season", "PerMode": "PerGame", "LeagueID": "00", "Season": season,
            "PlayerOrTeam": "Player", "College": "", "Conference": "", "Country": "", "DateFrom": "", "DateTo": "",
            "Division": "", "DraftPick": "", "DraftYear": "", "GameScope": "", "Height": "", "LastNGames": 0,
            "Location": "", "Month": 0, "OpponentTeamID": 0, "Outcome": "", "PORound": 0, "PlayerExperience": "",
            "PlayerPosition": "", "SeasonSegment": "", "StarterBench": "", "TeamID": 0, "VsConference": "",
            "VsDivision": "", "Weight": ""}

    async def go():
        data = {}
        for i, (key, ep, mt) in enumerate(TRACK_ENDPOINTS):
            if i:
                await asyncio.sleep(TRACK_PAUSE_S)
            prm = dict(FULL, PtMeasureType=mt) if mt else {k: v for k, v in FULL.items() if k != "PlayerOrTeam"}
            js = await T.nba_stats_get(ep, prm, retries=2, timeout=90.0)
            data[key] = T._rows_from_resultset(js) if js else []
        return data
    data = asyncio.run(go())
    n = {k: len(v) for k, v in data.items()}
    if not any(n.values()):
        raise RuntimeError("tracking: all endpoints empty (blocked? needs the home IP) - nothing written")
    if dry:
        return n
    os.makedirs(RDIR, exist_ok=True)
    f = os.path.join(RDIR, "nba_tracking_%s.json" % season)
    old = {}
    if os.path.exists(f):
        try:
            old = (json.load(open(f, encoding="utf-8")).get("data")) or {}
        except Exception:
            old = {}
    for k, v in data.items():                       # a section that came back empty keeps last week's rows
        if not v and old.get(k):
            data[k] = old[k]
    tmp = f + ".tmp"
    json.dump({"fetched": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "season": season, "data": data},
              open(tmp, "w", encoding="utf-8"))
    os.replace(tmp, f)
    return n


def tracking_season():
    """Season whose tracking we use: newest file on disk (current season once it has games)."""
    fs = sorted(glob.glob(os.path.join(RDIR, "nba_tracking_*.json")))
    return os.path.basename(fs[-1])[len("nba_tracking_"):-len(".json")] if fs else "2025-26"


def triggers():
    """Players whose team changed (trade/signing) or who are back from injury since the last build."""
    try:
        prev = (json.load(open(OUT, encoding="utf-8")).get("players") or {})
    except Exception:
        return ["no roles file"]
    hits = []
    for team, p in _players():
        key = p.get("slug") or p["name"]
        old = prev.get(key)
        if old is None:
            hits.append(f"{p['name']}: new"); continue
        if old.get("team") != team:
            hits.append(f"{p['name']}: {old.get('team')} -> {team}")
        elif old.get("inj") == "out" and _inj_key(p) == "ok":
            hits.append(f"{p['name']}: back from injury")
    return hits


def refresh(mode="daily", dry=False, season=None):
    """daily: rebuild roles/attributes from the player files (usage, play types, clutch; local, ~1 s).
    weekly: pull tracking first (home IP), then rebuild. trigger: rebuild only if triggers() fire."""
    global _CACHE
    season = season or tracking_season()
    if mode == "trigger":
        t = triggers()
        if not t:
            return "no trade / injury-return changes"
        if dry:
            return f"would rebuild: {len(t)} changes ({'; '.join(t[:5])})"
        build(season); _CACHE = None
        return f"rebuilt on {len(t)} changes: {'; '.join(t[:5])}"
    msg = ""
    if mode == "weekly":
        n = fetch_tracking(season, dry=dry)
        msg = "tracking %s %s; " % (season, ",".join("%s %d" % kv for kv in n.items()))
    if dry:
        return msg + "dry: roles not rebuilt"
    out = build(season); _CACHE = None
    est = sum(1 for v in out.values() if v.get("role_est"))
    return msg + f"roles {len(out)} players ({est} estimated roles)"


def health(now=None):
    """Stale flags for the updater health check: roles file age, tracking age, players without tracking."""
    now = now or datetime.now()
    out = {"roles_built": None, "tracking_fetched": None, "stale": []}
    try:
        d = json.load(open(OUT, encoding="utf-8"))
        out["roles_built"] = d.get("built")
        b = datetime.strptime(d["built"], "%Y-%m-%d %H:%M")
        if (now - b).total_seconds() > STALE_ROLES_H * 3600:
            out["stale"].append("roles")
        P = d.get("players") or {}
        out["players"] = len(P)
        out["no_tracking"] = sum(1 for v in P.values() if not v.get("tracking"))
    except Exception:
        out["stale"].append("roles")
    try:
        t = json.load(open(os.path.join(RDIR, "nba_tracking_%s.json" % tracking_season()), encoding="utf-8"))
        out["tracking_fetched"] = t.get("fetched")
        if (now - datetime.strptime(t["fetched"][:19], "%Y-%m-%dT%H:%M:%S")).days > STALE_TRACK_D:
            out["stale"].append("tracking")
    except Exception:
        out["stale"].append("tracking")
    return out


def data():
    global _CACHE
    if _CACHE is None:
        try:
            _CACHE = json.load(open(OUT, encoding="utf-8")).get("players", {})
        except Exception:
            _CACHE = {}
    return _CACHE


def by_name(name):
    d = data()
    k = (name or "").lower().replace(".", "").replace("'", "").replace(" ", "_")
    if k in d:
        return d[k]
    for v in d.values():
        if v["name"] == name:
            return v
    return None


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "build":
        o = build()
        print(len(o), "players", sum(1 for v in o.values() if v["tracking"]), "with tracking")
    else:
        for n in sys.argv[2:] if len(sys.argv) > 2 else []:
            print(json.dumps(by_name(n), indent=1))
