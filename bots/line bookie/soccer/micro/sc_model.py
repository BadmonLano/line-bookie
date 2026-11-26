# -*- coding: utf-8 -*-
r"""
sc_model.py - soccer team + player ratings (2026-10-17).

Team ratings (per club, relative to the league mean = 1.0):
  att/def xG, shots, corners, fouls, cards, possession. Last season (2025-26 Understat xG +
  ESPN match stats) is the prior, regressed 25% to the mean; the current season is blended in
  match by match (prior worth PRIOR_MATCHES games). Promoted clubs start from a promoted-side
  prior. MLS has no Understat, so its xG is a shots/SOT proxy.
Player ratings (per 90): shots, npxG, key passes, xA, cards, SOT rate, finishing, minutes
  share. Last season (any Understat league, so transfers keep their numbers) is blended with
  the current season (Understat 2026 + ESPN); younger players get an age-potential bump on
  the prior, older ones a fade. Form = current output vs the blended rate (shown on the brief);
  the engine adds a per-match form draw so hot days and hat-tricks stay possible.
Priors freeze: once a season is over the updater stops refreshing that season's files, so the
  prior for next season is fixed (see sc_updater 'rollover').
"""
import difflib
import math
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D

PRIOR_MATCHES = 10.0
PRIOR_REGRESS = 0.25
PRIOR_PLAYER_W = 0.7          # weight of last season's minutes vs this season's
try:                                                    # 2026-10-30: history weight from config\h2h.json
    import os as _os, json as _json
    _hk = _json.loads(open(Path(__file__).resolve().parent.parent / "config" / "h2h.json", encoding="utf-8-sig").read())
    if _os.environ.get("SC_H2H_KNOBS"):
        _hk.update(_json.loads(_os.environ["SC_H2H_KNOBS"]))
    if _os.environ.get("SC_H2H") != "0" and _hk.get("on", True):
        PRIOR_MATCHES = float(_hk.get("prior_matches", PRIOR_MATCHES))
        PRIOR_PLAYER_W = float(_hk.get("prior_player_w", PRIOR_PLAYER_W))
except Exception:                                       # noqa: BLE001
    pass
K90 = 5.0                     # shrink (in 90s) toward the position mean
PROMOTED = {"att_xg": 0.82, "def_xg": 1.18, "att_sh": 0.88, "def_sh": 1.12, "att_c": 0.92, "def_c": 1.08}

ALIASES = {"stade rennais": "rennes", "deportivo": "deportivo la coruna", "rb leipzig": "rasenballsport leipzig",
           "hamburg sv": "hamburger sv", "brighton hove albion": "brighton", "paris saint germain": "paris saint germain",
           "borussia monchengladbach": "borussia m gladbach", "1 fc union berlin": "union berlin",
           "afc bournemouth": "bournemouth", "fc augsburg": "augsburg", "sc freiburg": "freiburg",
           "tsg hoffenheim": "hoffenheim", "sc paderborn 07": "paderborn", "sv elversberg": "elversberg",
           "mainz": "mainz 05", "as monaco": "monaco", "aj auxerre": "auxerre", "le havre ac": "le havre",
           "tottenham hotspur": "tottenham", "hull city": "hull", "ipswich town": "ipswich", "leeds united": "leeds",
           "coventry city": "coventry", "fc cologne": "fc cologne", "inter milan": "inter", "internazionale": "inter",
           "ac milan": "ac milan", "as roma": "roma", "lazio": "lazio", "venezia": "venezia", "hellas verona": "verona"}
_STRIP = {"fc", "afc", "sc", "sv", "as", "aj", "ac", "tsg", "cf", "club", "de", "the"}


def season_pair(league, d=None):
    """(prior season key, current season key) for files."""
    cur = C.season_label(league, d)
    if league == "mls":
        return str(int(cur) - 1), cur
    y = int(cur[:4])
    return f"{y - 1}-{str(y)[2:]}", cur


def season_over(league, d=None):
    """True between the end of a season and the next one's start (priors freeze window)."""
    d = d or C.now_et()
    return (d.month == 12 and d.day >= 10) or d.month == 1 if league == "mls" else d.month in (6, 7)


def match_team(name, titles):
    n = C.norm(name)
    n = ALIASES.get(n, n)
    tn = {C.norm(t): t for t in titles}
    if n in tn:
        return tn[n]
    core = lambda s: " ".join(w for w in s.split() if w not in _STRIP)
    tc = {core(k): v for k, v in tn.items()}
    if core(n) in tc:
        return tc[core(n)]
    m = difflib.get_close_matches(core(n), list(tc), n=1, cutoff=0.72)
    return tc[m[0]] if m else None


# ── league + team ratings ────────────────────────────────────────────────────────────────
def _mean(xs, d=0.0):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else d


EXHIBITION_RX = ("all-star", "all star", "allstar", "exhibition", "friendly", "friendlies", "showcase")
BLEND_K_FAST = 40.0     # approved 2026-10-18: shots on target (so saves) and cards follow this season faster
                        # (prop backtest: 2026-27 SOT +5-16%, cards -3-16% vs the 150-match blend)
FAST_KEYS = ("sot", "yc", "rc")
BLEND_K = 150.0        # matches of this season for half weight in the league-average blend (2026-10-18)


@lru_cache(maxsize=16)
def _club_ids(league):
    ids = set()
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        if tj.get("espn_team_id") is not None:
            ids.add(str(tj["espn_team_id"]))
    return frozenset(ids)


def is_exhibition(m, league=None):
    """All-Star games, friendlies, showcases: never in standings, ratings or calibration targets."""
    txt = " ".join(str(x or "") for x in (m.get("season_type"), m.get("name"), m.get("detail"),
                                         (m.get("home") or {}).get("name"), (m.get("away") or {}).get("name"))).lower()
    if any(w in txt for w in EXHIBITION_RX):
        return True
    if league:
        ids = _club_ids(league)
        if len(ids) >= 10 and (str((m.get("home") or {}).get("id")) not in ids or str((m.get("away") or {}).get("id")) not in ids):
            return True
    return False


def blend_weight(n_cur, n_prior):
    """Weight of this season in league averages / calibration targets: n / (n + BLEND_K); 1 with no prior."""
    if not n_prior:
        return 1.0 if n_cur else 0.0
    return n_cur / (n_cur + BLEND_K)


def _league_rows(league, season):
    out = []
    for m in D.load_matches(league, season):
        if not m.get("completed"):
            continue
        if is_exhibition(m, league):
            continue
        st = str(m.get("season_type") or "")
        if league == "mls" and st and "regular" not in st:
            continue
        if (m["home"].get("goals") is None) or (m["away"].get("goals") is None):
            continue
        out.append(m)
    return out


def _us_team_matches(league, year):
    us = C.LEAGUES[league]["us"]
    if not us:
        return {}
    d = C.read_json(D.us_file(us, year), {}) or {}
    return d.get("teams") or {}


def _light_model(league):
    """Phase 4c light tiers: ratings from sc_strength (EPL frame), EPL league means."""
    import sc_strength as ST
    R = ST.ratings()
    base = league_model("epl")
    lg = dict(base["lg"])
    teams = {}
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        tid = str(tj.get("espn_team_id"))
        t = (R.get("teams") or {}).get(tid) or {}
        qr = tj.get("quick_rating") or {}
        if t and (t.get("n", 0) >= 5 or not qr):
            att, dfn, src, n = float(t.get("att", 1.0)), float(t.get("def", 1.0)), "strength model", t.get("n", 0)
        elif qr:
            att, dfn, src, n = float(qr["att"]), float(qr["def"]), qr.get("source"), t.get("n", 0)
        else:
            import sc_europe as EU
            q = EU.quick_rating(tid, tj.get("display_name"), tj.get("domestic_league"))
            att, dfn, src, n = q["att"], q["def"], q["source"], 0
        st = att / dfn
        form = (t.get("form") or qr.get("form") or "")[-5:]
        pts = sum(3 if c == "W" else 1 if c == "D" else 0 for c in form)
        r = {"club": club, "name": tj.get("display_name") or club, "abbr": C.short_code(league, club, tj.get("abbrev")), "id": tid, "promoted": False,
             "n_prior": 0, "n_cur": min(n, 20), "n": n, "source": src,
             "att_xg": att, "def_xg": dfn, "att_sh": att ** 0.8, "def_sh": dfn ** 0.8, "att_sot": att ** 0.85, "def_sot": dfn ** 0.85,
             "att_c": st ** 0.3, "def_c": st ** -0.3, "fouls": 1.0, "yc": 1.0,
             "poss": min(1.25, max(0.78, st ** 0.15)), "finish": 1.0, "keep": 1.0, "form": form,
             "form_mult": 1 + 0.03 * ((pts / max(1, len(form))) - 1.35) / 1.65 if form else 1.0,
             "last_match": t.get("last"), "light": True}
        teams[tid] = r
    return {"league": league, "prior": base["prior"], "current": base["current"], "lg": lg, "teams": teams, "light": True}


@lru_cache(maxsize=16)
def league_model(league, cur_key=None):
    """-> dict with league means + per-team ratings keyed by ESPN team id."""
    if C.is_light(league):
        return _light_model(league)
    prior_s, cur_s = season_pair(league)
    prior_rows, cur_rows = _league_rows(league, prior_s), _league_rows(league, cur_s)
    yr_p, yr_c = int(prior_s[:4]), int(cur_s[:4])
    usp, usc = _us_team_matches(league, yr_p if league != "mls" else 0), _us_team_matches(league, yr_c)

    def means(rows, us_teams):
        sides = [(m[s], m[o]) for m in rows for s, o in (("home", "away"), ("away", "home"))]
        L = {"matches": len(rows),
             "goals_h": _mean([m["home"]["goals"] for m in rows], 1.5),
             "goals_a": _mean([m["away"]["goals"] for m in rows], 1.2),
             "shots": _mean([a.get("shots") for a, b in sides], 12.5), "sot": _mean([a.get("sot") for a, b in sides], 4.3),
             "corners": _mean([a.get("corners") for a, b in sides], 4.9), "fouls": _mean([a.get("fouls") for a, b in sides], 11.5),
             "yc": _mean([a.get("yc") for a, b in sides], 2.0), "rc": _mean([a.get("rc") for a, b in sides], 0.09)}
        xs = [float(h["xG"]) for t in (us_teams or {}).values() for h in t]
        xh = [float(h["xG"]) for t in (us_teams or {}).values() for h in t if h["h_a"] == "h"]
        xa = [float(h["xG"]) for t in (us_teams or {}).values() for h in t if h["h_a"] == "a"]
        gpg_ = L["goals_h"] + L["goals_a"]
        L["xg_team"] = _mean(xs, gpg_ / 2 * 1.05)
        L["xg_h"], L["xg_a"] = _mean(xh, L["goals_h"] * 1.05), _mean(xa, L["goals_a"] * 1.05)
        L["has_xg"] = bool(xs)
        return L

    lgp = means(prior_rows or cur_rows, usp if prior_rows else usc)
    lgc = means(cur_rows, usc) if cur_rows else dict(lgp)
    if usp and not usc:                                 # no current xG yet: current xG level = prior x goals ratio
        r_ = (lgc["goals_h"] + lgc["goals_a"]) / max(0.1, lgp["goals_h"] + lgp["goals_a"])
        lgc.update({"xg_team": lgp["xg_team"] * r_, "xg_h": lgp["xg_h"] * r_, "xg_a": lgp["xg_a"] * r_, "has_xg": True})
    w = blend_weight(len(cur_rows), len(prior_rows))
    BK = ("goals_h", "goals_a", "shots", "sot", "corners", "fouls", "yc", "rc", "xg_team", "xg_h", "xg_a")
    lg = dict(lgp)
    for k in BK:
        lg[k] = (1 - w) * lgp[k] + w * lgc[k]
    lg["matches"] = lgp["matches"]
    lg["blend_w"] = round(w, 4)
    lg["cur_matches"] = len(cur_rows)
    gpg = lg["goals_h"] + lg["goals_a"]
    lg["has_xg"] = bool(lgp.get("has_xg") or lgc.get("has_xg"))
    for L in (lg, lgp, lgc):
        L["sot_rate"] = L["sot"] / max(1.0, L["shots"])
        L["xgps"] = L["xg_team"] / max(1.0, L["shots"])
        L["goals_per_xg"] = ((L["goals_h"] + L["goals_a"]) / 2) / max(0.1, L["xg_team"])

    def proxy_xg(sh, sot, g, L=None):
        L = L or lgp
        gp2 = (L["goals_h"] + L["goals_a"]) / 2
        # x 1.05: same scale as the no-Understat league xG level (goals/2 x 1.05), so proxy ratings centre on 1
        return (0.35 * sh * gp2 / L["shots"] + 0.35 * sot * gp2 / L["sot"] + 0.30 * g) * (1.05 if not L.get("has_xg") else 1.0)

    def gather(rows, us_teams, team_id, name):
        acc = []
        for m in rows:
            for s, o in (("home", "away"), ("away", "home")):
                if str(m[s].get("id")) == str(team_id):
                    a, b = m[s], m[o]
                    acc.append({"gf": a["goals"], "ga": b["goals"], "sf": a.get("shots"), "sa": b.get("shots"),
                                "tf": a.get("sot"), "ta": b.get("sot"), "cf": a.get("corners"), "ca": b.get("corners"),
                                "fo": a.get("fouls"), "yc": a.get("yc"), "rc": a.get("rc"), "po": a.get("poss"),
                                "date": m.get("date"), "home": s == "home"})
        xg = None
        if us_teams:
            t = match_team(name, list(us_teams))
            if t:
                xg = [(float(h["xG"]), float(h["xGA"])) for h in us_teams[t]]
        return acc, xg

    teams = {}
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        tid, name = str(tj.get("espn_team_id")), tj.get("display_name") or club
        pa, pxg = gather(prior_rows, usp, tid, name)
        ca, cxg = gather(cur_rows, usc, tid, name)

        def stat(key, lgk, prom=1.0, xgpair=None, xi=None):
            """Prior season relative to the prior league average, this season relative to this season's
            average (so a higher-scoring season doesn't inflate everybody's rating); the engine multiplies
            back by the blended league average."""
            def rate(acc, xgl, L):
                if xgpair is not None and xgl:
                    vals = [x[xi] for x in xgl]
                elif xgpair is not None:
                    vals = [proxy_xg(r["sf"] or 0, r["tf"] or 0, r["gf"], L) if xi == 0 else
                            proxy_xg(r["sa"] or 0, r["ta"] or 0, r["ga"], L) for r in acc]
                else:
                    vals = [r[key] for r in acc if r.get(key) is not None]
                return (sum(vals), len(vals))
            lvp = lgk if isinstance(lgk, (int, float)) else max(1e-6, lgp[lgk])
            lvc = lgk if isinstance(lgk, (int, float)) else max(1e-6, lgc[lgk])
            ps, pn = rate(pa, pxg, lgp)
            prior = (ps / pn / lvp) if pn >= 8 else prom
            prior = 1 + (prior - 1) * (1 - PRIOR_REGRESS)
            cs, cn = rate(ca, cxg, lgc)
            return (prior * PRIOR_MATCHES + cs / lvc) / (PRIOR_MATCHES + cn)

        promoted = len(pa) < 8
        r = {"club": club, "name": name, "abbr": C.short_code(league, club, tj.get("abbrev")), "id": tid, "promoted": promoted,
             "n_prior": len(pa), "n_cur": len(ca),
             "att_xg": stat(None, "xg_team", PROMOTED["att_xg"], True, 0),
             "def_xg": stat(None, "xg_team", PROMOTED["def_xg"], True, 1),
             "att_sh": stat("sf", "shots", PROMOTED["att_sh"]), "def_sh": stat("sa", "shots", PROMOTED["def_sh"]),
             "att_sot": stat("tf", "sot", PROMOTED["att_sh"]), "def_sot": stat("ta", "sot", PROMOTED["def_sh"]),
             "att_c": stat("cf", "corners", PROMOTED["att_c"]), "def_c": stat("ca", "corners", PROMOTED["def_c"]),
             "fouls": stat("fo", "fouls"), "yc": stat("yc", "yc"),
             "poss": stat("po", 50.0)}
        # finishing / keeping vs xG (shrunk hard: mostly noise)
        gf = sum(x["gf"] for x in pa + ca); ga = sum(x["ga"] for x in pa + ca)
        xf = sum(x[0] for x in (pxg or []) + (cxg or [])) or None
        xa_ = sum(x[1] for x in (pxg or []) + (cxg or [])) or None
        n = len(pa) + len(ca)
        r["finish"] = (gf + 15) / (xf + 15 / lg["goals_per_xg"]) / lg["goals_per_xg"] if xf else 1.0
        r["keep"] = (ga + 15) / (xa_ + 15 / lg["goals_per_xg"]) / lg["goals_per_xg"] if xa_ else 1.0
        r["finish"] = min(1.12, max(0.9, r["finish"])); r["keep"] = min(1.12, max(0.9, r["keep"]))
        # form: last 5 league results (current season first)
        last = sorted(ca, key=lambda x: x["date"] or "")[-5:] or sorted(pa, key=lambda x: x["date"] or "")[-5:]
        r["form"] = "".join("W" if x["gf"] > x["ga"] else "D" if x["gf"] == x["ga"] else "L" for x in last)
        pts = sum(3 if c == "W" else 1 if c == "D" else 0 for c in r["form"])
        r["form_mult"] = 1 + 0.03 * ((pts / max(1, len(r["form"]))) - 1.35) / 1.65 if r["form"] else 1.0
        r["n"] = n
        r["last_match"] = max([x["date"] for x in ca if x.get("date")] or [None]) if ca else None
        teams[tid] = r
    return {"league": league, "prior": prior_s, "current": cur_s, "lg": lg, "teams": teams}


def standings(league, season=None):
    """League table from ESPN completed matches -> list of dicts sorted by pts, gd, gf."""
    season = season or C.season_label(league)
    tab = {}
    for m in _league_rows(league, season):
        h, a = m["home"], m["away"]
        for s, o in ((h, a), (a, h)):
            t = tab.setdefault(str(s["id"]), {"id": str(s["id"]), "name": s.get("name"), "abbr": s.get("abbr"),
                                              "p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "pts": 0})
            t["p"] += 1; t["gf"] += s["goals"]; t["ga"] += o["goals"]
            if s["goals"] > o["goals"]:
                t["w"] += 1; t["pts"] += 3
            elif s["goals"] == o["goals"]:
                t["d"] += 1; t["pts"] += 1
            else:
                t["l"] += 1
    rows = sorted(tab.values(), key=lambda t: (-t["pts"], -(t["gf"] - t["ga"]), -t["gf"]))
    for i, t in enumerate(rows):
        t["pos"] = i + 1
    return rows


# ── player ratings ───────────────────────────────────────────────────────────────────────
POS_MEAN = {  # per 90: shots, npxg, kp, xa, yc, rc
    "F": {"sh": 2.3, "xg": 0.28, "kp": 0.95, "xa": 0.11, "yc": 0.16, "rc": 0.006},
    "M": {"sh": 1.1, "xg": 0.09, "kp": 1.15, "xa": 0.11, "yc": 0.21, "rc": 0.008},
    "D": {"sh": 0.55, "xg": 0.04, "kp": 0.45, "xa": 0.04, "yc": 0.19, "rc": 0.009},
    "G": {"sh": 0.0, "xg": 0.0, "kp": 0.02, "xa": 0.0, "yc": 0.05, "rc": 0.003},
}


@lru_cache(maxsize=4)
def us_index(year):
    """norm(name) -> list of Understat player rows across every league file for that year."""
    idx = {}
    for us in [C.LEAGUES[k]["us"] for k in C.LEAGUE_ORDER if C.LEAGUES[k]["us"]] + C.US_EXTRA:
        for p in (C.read_json(D.us_file(us, year), {}) or {}).get("players", []):
            p = dict(p, league=us)
            idx.setdefault(C.norm(p["name"]), []).append(p)
    return idx


def find_us(name, year, team_hint=None):
    idx = us_index(year)
    n = C.norm(name)
    rows = idx.get(n)
    if not rows:
        parts = n.split()
        if len(parts) >= 2:                     # 'gabriel magalhaes' vs 'gabriel': last-name + initial
            cands = [k for k in idx if k.split() and k.split()[-1] == parts[-1] and k[0] == n[0]]
            if len(cands) == 1:
                rows = idx[cands[0]]
        if not rows and team_hint:              # single-name Understat entries ('Gabriel', 'Rodri')
            th = C.norm(team_hint).split()
            for tok in (parts[0], parts[-1]) if parts else ():
                rr = [r for r in idx.get(tok, []) if th and th[0] in C.norm(r["team"])]
                if rr:
                    rows = rr
                    break
    if not rows:
        return None
    if len(rows) > 1 and team_hint:
        t = [r for r in rows if team_hint and C.norm(team_hint).split()[0] in C.norm(r["team"])]
        rows = t or rows
    agg = {"min": 0, "games": 0, "g": 0, "npg": 0, "a": 0, "xg": 0.0, "npxg": 0.0, "xa": 0.0, "sh": 0, "kp": 0, "yc": 0, "rc": 0}
    for r in rows[:2]:
        for k in agg:
            agg[k] += r.get(k) or 0
    agg["pos"] = rows[0].get("pos"); agg["team"] = rows[0].get("team"); agg["league"] = rows[0].get("league")
    return agg


def age_factor(age):
    try:
        a = float(age)
    except (TypeError, ValueError):
        return 1.0
    if a <= 20:
        return 1.08
    if a <= 22:
        return 1.05
    if a <= 24:
        return 1.02
    if a >= 34:
        return 0.92
    if a >= 31:
        return 0.97
    return 1.0


def player_rating(p, team_games_cur, team_name, lgm, year_prior, year_cur):
    pos = (p.get("position") or "M")[:1].upper()
    pos = pos if pos in POS_MEAN else "M"
    if p.get("goalkeeper"):
        pos = "G"
    pm = POS_MEAN[pos]
    pr = find_us(p.get("name"), year_prior, team_name)
    cu = find_us(p.get("name"), year_cur, team_name) if year_cur else None
    es = p.get("season_stats") or {}
    af = age_factor(p.get("age"))
    p90 = (pr["min"] / 90.0 * PRIOR_PLAYER_W) if pr else 0.0
    c_min = float(cu["min"]) if cu else float(es.get("minutes") or 0)
    c90 = c_min / 90.0

    def blend(k_us, k_es, mean, pot=True):
        ps = (pr[k_us] * PRIOR_PLAYER_W * (af if pot else 1.0)) if pr else 0.0
        if cu:
            cs = float(cu[k_us])
        elif k_es and es.get(k_es) is not None:
            cs = float(es.get(k_es) or 0)
        elif k_us == "npxg":
            cs = float(es.get("shots") or 0) * (mean / max(0.01, pm["sh"]) if pm["sh"] else 0)
        else:
            cs = c90 * mean
        return (ps + cs + K90 * mean) / (p90 + c90 + K90)

    sh = blend("sh", "shots", pm["sh"]); xg = blend("npxg", None, pm["xg"]); kp = blend("kp", None, pm["kp"])
    xa = blend("xa", None, pm["xa"]); yc = blend("yc", "yellow_cards", pm["yc"], False)
    rc = blend("rc", "red_cards", pm["rc"], False)
    npg = (pr["npg"] if pr else 0) + (cu["npg"] if cu else float(es.get("goals") or 0))
    npxg_tot = (pr["npxg"] if pr else 0) + (cu["npxg"] if cu else sh * 0 + float(es.get("shots") or 0) * lgm["xgps"])
    finishing = min(1.25, max(0.8, (npg + 5) / (npxg_tot + 5))) if pos != "G" else 1.0
    s_sh, s_sot = float(es.get("shots") or 0), float(es.get("shots_on_target") or 0)
    sot_rate = (s_sot + 12 * lgm["sot_rate"]) / (s_sh + 12) if pos != "G" else lgm["sot_rate"]
    pen = ((pr["xg"] - pr["npxg"]) if pr else 0) + ((cu["xg"] - cu["npxg"]) if cu else 0)
    # minutes share: current season dominates once games are played
    prior_share = min(1.0, pr["min"] / (34 * 90.0)) if pr else 0.25
    cur_min = float(es.get("minutes") or 0) if es.get("minutes") is not None else c_min
    cur_share = cur_min / max(90.0, team_games_cur * 90.0) if team_games_cur else 0
    P = 5.0
    share = (cur_share * team_games_cur + prior_share * P) / (team_games_cur + P)
    if es.get("starts") is not None and team_games_cur:
        share = 0.5 * share + 0.5 * ((float(es.get("starts") or 0) + prior_share * P) / (team_games_cur + P))
    form = 1.0
    if cu and cu["min"] >= 270 and pr and pr["min"] >= 450:
        cur_out = (cu["npxg"] + cu["xa"]) / (cu["min"] / 90); pri_out = (pr["npxg"] + pr["xa"]) / (pr["min"] / 90)
        if pri_out > 0.05:
            form = min(1.4, max(0.6, cur_out / pri_out))
    return {"name": p.get("name"), "pos": pos, "age": p.get("age"), "sh90": sh, "xg90": xg, "kp90": kp, "xa90": xa,
            "yc90": yc, "rc90": rc, "finish": finishing, "sot": min(0.6, max(0.2, sot_rate)), "pen": pen,
            "share": min(1.0, max(0.0, share)), "form": round(form, 2), "potential": af,
            "prior_min": pr["min"] if pr else 0, "cur_min": int(cur_min), "us_prior": bool(pr), "us_cur": bool(cu),
            "status": (p.get("status") or {}).get("name") if isinstance(p.get("status"), dict) else p.get("status"),
            "injuries": p.get("injuries") or [], "espn_id": p.get("espn_player_id"),
            "season_yc": float(es.get("yellow_cards") or 0)}


BAN_AT = {"epl": (5, 10, 15), "la_liga": (5, 10, 15), "bundesliga": (5, 10, 15), "ligue_1": (3, 6, 9), "mls": (5, 7, 9, 11, 13, 15, 17, 19),
          "serie_a": (5, 10, 14, 17, 18, 19, 20)}
# 2026-11-01: domestic bans are served across domestic comps, not the next league match only.
# Second yellow = 1 match. Straight red = 3. European nights do not serve a domestic ban.
RED_BAN_SECOND_YELLOW = 1
RED_BAN_STRAIGHT = 3


def _news_clears_suspension(note):
    """Verified news only. A vague 'available' does not clear a ban."""
    t = str(note or "").lower()
    if not t:
        return False
    phrases = ("suspension served", "ban served", "served his ban", "served her ban", "served the ban",
               "returns from suspension", "not suspended", "cleared to play", "ban is over", "suspension is over",
               "available after suspension", "suspension completed")
    return any(p in t for p in phrases)


@lru_cache(maxsize=4)
def _domestic_match_dates(_mt_key):
    """team espn id -> sorted YYYY-MM-DD of completed domestic matches (league + domestic cups)."""
    out = {}
    try:
        files = sorted(C.SHARED.glob("lineups_*.json"))
    except Exception:                                   # noqa: BLE001
        return {}
    for f in files:
        blob = C.read_json(f, {}) or {}
        if not isinstance(blob, dict):
            continue
        for r in blob.values():
            if not isinstance(r, dict):
                continue
            slug = str(r.get("slug") or "")
            if slug.startswith("uefa.") or "friendly" in slug:
                continue
            day = str(r.get("date") or "")[:10]
            if len(day) < 10:
                continue
            for side in ("home", "away"):
                t = r.get(side) or {}
                tid = str(t.get("id") or "")
                if tid:
                    out.setdefault(tid, set()).add(day)
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _domestic_served(team_id, card_day):
    """Domestic matches this club played strictly after the card date."""
    if not team_id or not card_day:
        return 0
    try:
        key = tuple((f.name, f.stat().st_mtime) for f in sorted(C.SHARED.glob("lineups_*.json")))
    except Exception:                                   # noqa: BLE001
        key = ()
    dates = _domestic_match_dates(key).get(str(team_id)) or ()
    cut = str(card_day)[:10]
    return sum(1 for d in dates if d > cut)


@lru_cache(maxsize=8)
def _suspensions(league, season, _mt):
    """norm(name) -> reason. A red is a ban until domestic matches serve it (1 for a second yellow,
    3 for a straight red). A cup night counts. A European night does not. Yellow accumulation still
    only bites on the club's latest league match, and a domestic match since clears that one-game ban."""
    rows = sorted(_league_rows(league, season), key=lambda m: m.get("date") or "")
    last, yc, reds = {}, {}, {}
    for m in rows:
        for s in ("home", "away"):
            last[str(m[s]["id"])] = m
    out = {}
    for m in rows:
        day = str(m.get("date") or "")[:10]
        for s in ("home", "away"):
            cards = [c for c in (m[s].get("cards_log") or []) if c.get("by")]
            club = str(m[s]["id"])
            by = {}
            for c in cards:
                by.setdefault(C.norm(c["by"]), []).append(c)
            for k, cs in by.items():
                ys = sum(1 for c in cs if c.get("card") == "Y")
                rs = sum(1 for c in cs if c.get("card") == "R")
                if ys:
                    yc[k] = yc.get(k, 0) + ys
                    if last.get(club) is m and yc[k] in BAN_AT.get(league, (5,)) and _domestic_served(club, day) < 1:
                        out[k] = f"suspended ({yc[k]} yellows)"
                if rs:
                    ban = RED_BAN_SECOND_YELLOW if ys >= 2 else RED_BAN_STRAIGHT
                    label = "second yellow" if ban == 1 else "straight red"
                    reds[k] = (day, ban, club, label)
    for k, (day, ban, club, label) in reds.items():
        served = _domestic_served(club, day)
        if served >= ban:
            continue
        out[k] = f"suspended ({label}, {served}/{ban} domestic served)"
    return out


def suspensions(league):
    if C.is_light(league):
        return {}
    f = D.match_file(league, C.season_label(league))
    mt = f.stat().st_mtime if f.exists() else 0
    try:
        mt += sum(p.stat().st_mtime for p in C.SHARED.glob("lineups_*.json"))
    except Exception:                                   # noqa: BLE001
        pass
    return _suspensions(league, C.season_label(league), mt)


def absent(p):
    """Reason a player is out (injury / suspension) or None."""
    try:                                                # 2026-10-30: hard filter first, day-to-day is not a skip
        import sc_availability as AV
        _k = AV.cfg()
        if _k.get("on"):
            return AV.classify(p, _k)
    except Exception:                                   # noqa: BLE001 - fall back to the older rule
        pass
    if p.get("suspended"):
        return p["suspended"]
    st = str(p.get("status") or "").lower()
    if any(w in st for w in ("injur", "out", "suspend")):
        return st
    for inj in p.get("injuries") or []:
        s = str((inj or {}).get("status") or (inj or {}).get("type") or "").lower() if isinstance(inj, dict) else str(inj).lower()
        if s and not any(w in s for w in ("probable", "active")):
            return s or "injured"
    return None


LINEUP_FRESH_H = 12


def _confirmed_lineup_clears_out(players, pt, now=None):
    """2026-10-31: once a confirmed lineup is on file, nobody in the XI or on the bench is removed as
    injured (stale injury lists marked Freiburg's Makengo / Scherhant out while both started). Only a fresh
    pretip (synced within LINEUP_FRESH_H hours) counts; before lineups post, nothing changes. Suspensions too:
    if the club named him, he is available."""
    if not (pt and pt.get("xi")):
        return 0
    try:
        from datetime import datetime as _dt
        ts = _dt.fromisoformat(str(pt.get("synced")))
        now = now or C.now_et()
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=now.tzinfo)
        if (now - ts).total_seconds() > LINEUP_FRESH_H * 3600:
            return 0
    except (TypeError, ValueError):
        return 0
    named = {C.norm(n) for n in list(pt.get("xi") or []) + list(pt.get("bench") or [])}
    n = 0
    for r in players:
        if r.get("out") and C.norm(r["name"]) in named:
            r["lineup_cleared"] = f"{r['out']} (named in confirmed {'XI' if C.norm(r['name']) in {C.norm(x) for x in pt['xi']} else 'bench'})"
            r["out"] = None; r.pop("out_src", None); n += 1
    return n


def load_club(league, club):
    """team.json (+ squad_current.json) + player ratings + team rating, cached by file mtimes."""
    f = C.DATA / league / club / "team.json"
    g = C.DATA / league / club / "squad_current.json"
    h = C.DATA / league / club / "pretip.json"           # 2026-10-31: a new confirmed lineup re-loads the club
    return _load_club(league, club, (f.stat().st_mtime if f.exists() else 0) + (g.stat().st_mtime if g.exists() else 0)
                      + (h.stat().st_mtime if h.exists() else 0))


@lru_cache(maxsize=128)
def _load_club(league, club, _mt):
    tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
    lm = league_model(league)
    tr = lm["teams"].get(str(tj.get("espn_team_id"))) or {}
    prior_s, cur_s = season_pair(league)
    yp = int(prior_s[:4]) if league != "mls" else None
    yc = int(cur_s[:4]) if league != "mls" else None
    games = tr.get("n_cur", 0)
    light = C.is_light(league)
    if light:                                           # ESPN domestic stats only: games = most appearances in the squad
        games = max([int((p.get("season_stats") or {}).get("appearances") or 0) for p in tj.get("squad") or []] or [0])
    players = []
    try:
        import sc_squad as Q
        cur_sq = Q.current_squad(league, club)
    except Exception:                                   # noqa: BLE001
        cur_sq = None
    try:                                                # Phase 4d guard: one player, one club
        import sc_owner as O
        cur_sq = O.filter_squad(league, club, cur_sq if cur_sq else (tj.get("squad") or tj.get("roster") or []))
    except Exception:                                   # noqa: BLE001
        pass
    for p in (cur_sq if cur_sq else (tj.get("squad") or tj.get("roster") or [])):
        if league == "mls" or light:
            r = player_rating(p, games, tj.get("display_name"), lm["lg"], -1, None)
        else:
            r = player_rating(p, games, tj.get("display_name"), lm["lg"], yp, yc)
        r["out"] = absent(r)
        players.append(r)
    sus = suspensions(league)
    live = (C.read_json(C.DATA / league / club / "injuries_live.json", {}) or {}).get("players") or {}
    for r in players:
        k = C.norm(r["name"])
        lv = live.get(k)
        if k in sus:
            note = (lv or {}).get("note") if isinstance(lv, dict) else None
            if _news_clears_suspension(note):
                r["ban_cleared"] = f"news override: {note}"
            else:
                r["suspended"] = sus[k]
        if lv:
            r["status"] = lv.get("status") or r.get("status")
            r["injuries"] = lv.get("injuries") or r.get("injuries")
        r["out"] = absent(r)
        if r["out"] and lv and str(lv.get("src") or "espn").lower() != "espn" and not r.get("suspended") and not absent(dict(r, status=None)):
            r["out_src"] = "news"                        # 2026-10-22: out only on third-party injury news
            nd = _note_date(lv.get("note"))              # 2026-10-22 (approved): stale / future-dated news is ignored
            cut = (RECENT_CUT[0] or C.now_et().astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))[:10]
            ls = _last_start_date(tj.get("espn_team_id"), r["name"])
            if nd and (nd > cut or (ls and nd < ls)):
                r["out"] = None; r["status"] = None
                r["news_ignored"] = f"{lv.get('note')} ({'future-dated' if nd > cut else 'older than last start ' + ls})"
    pt = C.read_json(C.DATA / league / club / "pretip.json", {}) or {}
    _confirmed_lineup_clears_out(players, pt)
    form_info = None
    try:                                                # formations step 2: fine roles (GK CB FB WB DM CM AM W ST)
        import sc_formation as FM
        for r in players:
            rl, rs, sd, src = FM.player_role({"espn_player_id": r.get("espn_id"), "name": r["name"], "pos": r["pos"]}, league)
            if r["pos"] == "G":
                rl, rs = "GK", {"GK": 1.0}
            elif rl == "GK":
                rl, rs = FM.DEFAULT_ROLE.get(r["pos"], "CM"), {FM.DEFAULT_ROLE.get(r["pos"], "CM"): 1.0}
            r["role"], r["roles"], r["side"], r["role_src"] = rl, rs, sd, src
        form_info = FM.team_info({"espn_id": str(tj.get("espn_team_id"))})
    except Exception:                                   # noqa: BLE001
        pass
    return {"league": league, "club": club, "name": tj.get("display_name") or club, "abbr": C.short_code(league, club, tj.get("abbrev")),
            "espn_id": str(tj.get("espn_team_id")), "rating": tr, "players": players, "schedule": tj.get("schedule") or [],
            "lineup": pt, "synced": tj.get("roster_last_synced"), "venue": tj.get("venue") if light else None,
            "light": light, "key_players": tj.get("key_players"), "keeper": tj.get("keeper"),
            "synthetic_squad": bool(tj.get("synthetic_squad")),
            "formation": (form_info or {}).get("usual"), "formation_info": form_info}


def rotation_factor(club):
    """Manager rotation habit after short rest: club XI changes (<= 4 days) vs the league mean (sc_profiles)."""
    try:
        import sc_profiles as PR
        t = PR.team(club["league"], club["espn_id"]) or {}
        lm = PR.league_means(club["league"])
        if t.get("rot_short") is not None and (t.get("n_short") or 0) >= 3 and lm.get("rot_short"):
            return max(0.5, min(1.8, t["rot_short"] / lm["rot_short"]))
        if t.get("rot") is not None and lm.get("rot"):
            return max(0.6, min(1.6, t["rot"] / lm["rot"]))
    except Exception:                                   # noqa: BLE001
        pass
    return 1.0


XI_RECENT_W = 0.6        # approved 2026-10-18: projected XI weights the last 3 starts (point-in-time test 2026-27, 1,150
                         # team-matches: 7.77 -> 8.25 of 11 correct at w .5-.8 vs season share alone)
RECENT_CUT = [None]      # backtests set an ISO kickoff so only earlier lineups count


@lru_cache(maxsize=64)
def _lineup_hist(_key):
    """team espn id -> [(date, {starter espn ids}, {starter norm names})] from lineups_<league>_<season>.json + cups."""
    out = {}
    for f in sorted(C.SHARED.glob("lineups_*.json")):
        for r in (C.read_json(f, {}) or {}).values():
            for sd in ("home", "away"):
                t = r.get(sd) or {}
                if not t.get("pl") or not r.get("date"):
                    continue
                st = [p for p in t["pl"] if len(p) > 4 and p[4]]
                out.setdefault(str(t.get("id")), []).append((r["date"], {str(p[0]) for p in st}, {C.norm(p[1]) for p in st}))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return out


def recent_starts(espn_team_id, n=3):
    """{espn id or norm name: starts in the club's last n matches before now / RECENT_CUT}, plus n_used."""
    try:
        key = tuple((f.name, f.stat().st_mtime) for f in sorted(C.SHARED.glob("lineups_*.json")))
        h = _lineup_hist(key).get(str(espn_team_id)) or []
    except Exception:                                   # noqa: BLE001
        return {}, 0
    cut = RECENT_CUT[0] or C.now_et().astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    h = [x for x in h if x[0] < cut][-n:]
    c = {}
    for _d, ids, names in h:
        for k in list(ids) + list(names):
            c[k] = c.get(k, 0) + 1
    return c, len(h)


XI_EURO_W = 0.25         # 2026-10-22 (approved): European night -> weight of "started the club's last European match"
NEWS_OUT_P_PLAY = 0.75   # news-only "Out" but started the club's last match / last European match -> available, 75%


def _note_date(note):
    """'... since 31/05/2027' -> '2027-05-31' (dd/mm/yyyy), else None."""
    import re
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(note or ""))
    return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m else None


def _last_start_date(espn_team_id, name):
    """ISO date of the player's latest start for the club before RECENT_CUT/now, or None."""
    if not espn_team_id:
        return None
    try:
        key = tuple((f.name, f.stat().st_mtime) for f in sorted(C.SHARED.glob("lineups_*.json")))
        h = _lineup_hist_slug(key).get(str(espn_team_id)) or []
    except Exception:                                   # noqa: BLE001
        return None
    cut = RECENT_CUT[0] or C.now_et().astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    nm = C.norm(name)
    d = [x[0] for x in h if x[0] < cut and nm in x[2]]
    return d[-1][:10] if d else None


def _last_starters(espn_team_id, euro=None):
    """norm names who started the club's most recent match before RECENT_CUT/now (euro=True: last UCL/UEL/UECL match)."""
    try:
        key = tuple((f.name, f.stat().st_mtime) for f in sorted(C.SHARED.glob("lineups_*.json")))
        h = _lineup_hist_slug(key).get(str(espn_team_id)) or []
    except Exception:                                   # noqa: BLE001
        return set()
    cut = RECENT_CUT[0] or C.now_et().astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    h = [x for x in h if x[0] < cut and (euro is None or x[1] == euro)]
    return h[-1][2] if h else set()


@lru_cache(maxsize=64)
def _lineup_hist_slug(_key):
    out = {}
    for f in sorted(C.SHARED.glob("lineups_*.json")):
        for r in (C.read_json(f, {}) or {}).values():
            for sd in ("home", "away"):
                t = r.get(sd) or {}
                if not t.get("pl") or not r.get("date"):
                    continue
                st = {C.norm(p[1]) for p in t["pl"] if len(p) > 4 and p[4]}
                out.setdefault(str(t.get("id")), []).append((r["date"], str(r.get("slug") or "").startswith("uefa."), st))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return out


def pick_xi(club, rng=None, congestion_days=None, lineup=None, rotate=0.0):
    """-> (xi, bench, formation). Uses a confirmed pre-kickoff lineup when one is on file.
    Otherwise fills the club's usual formation (sc_formation: last 8 ESPN matches) slot by slot: each player's
    selection score (minutes share, output, rotation) minus a penalty for playing out of his fine role."""
    euro = bool(club.get("_euro"))
    last_any, last_eu = (set(), set())
    if club.get("espn_id") and not (lineup and lineup.get("xi")):
        last_any = _last_starters(club["espn_id"])
        last_eu = _last_starters(club["espn_id"], euro=True) if euro else set()
    avail = []
    for p in club["players"]:
        if not p.get("out"):
            avail.append(p)
        elif p.get("out_src") == "news" and (C.norm(p["name"]) in last_any or C.norm(p["name"]) in last_eu):
            avail.append(dict(p, out=None, p_play=min(p.get("p_play") or 1.0, NEWS_OUT_P_PLAY), news_override=True))
    if not (lineup and lineup.get("xi")):               # status: doubtful / questionable play with their chance (box build)
        if rng is not None:
            avail = [p for p in avail if p.get("p_play", 1.0) >= 1.0 or rng.random() < p["p_play"]]
        else:
            avail = [p for p in avail if p.get("p_play", 1.0) >= 0.5]
    rot = rotation_factor(club) if (rng is not None and congestion_days is not None and congestion_days <= 3) else 1.0
    if lineup and lineup.get("xi"):
        by = {C.norm(p["name"]): p for p in club["players"]}
        xi = [by[C.norm(n)] for n in lineup["xi"] if C.norm(n) in by]
        if len(xi) >= 10:
            bench = [by[C.norm(n)] for n in lineup.get("bench", []) if C.norm(n) in by][:9]
            return xi[:11], bench, lineup.get("formation") or "confirmed"
    if rng is not None:
        learned_rows = []
        for p in avail:
            rec = p.get("_learned_xi") or {}
            if str(rec.get("method") or "").startswith(("learned", "shrinkage")) and rec.get("p_start") is not None:
                learned_rows.append({"name": p.get("name"), "method": rec.get("method"), "p_start": rec["p_start"]})
        if len(learned_rows) >= 11:
            try:
                import minutes_uncertainty as MU
            except ImportError:
                import sys as _sys
                from pathlib import Path as _P
                _root = str(_P(__file__).resolve().parents[2])
                if _root not in _sys.path:
                    _sys.path.insert(0, _root)
                import minutes_uncertainty as MU
            sampled = MU.sample_soccer_xi(rng, learned_rows, avail)
            if sampled.get("status") == "learned_dated_rates" and sampled.get("xi"):
                xi = list(sampled["xi"])[:11]
                for p in xi:
                    p["_xi_source"] = "learned_dated_rates_sampled"
                rest = [p for p in avail if p not in xi]
                bench = [p for p in rest if str(p.get("pos") or "") != "G"][:8] + [p for p in rest if str(p.get("pos") or "") == "G"][:1]
                return xi, bench, (club.get("formation") or "learned_sampled")
    rc, rn = recent_starts(club.get("espn_id")) if club.get("espn_id") else ({}, 0)
    def score(p):
        learned = p.get("_learned_xi") or {}
        if str(learned.get("method") or "").startswith(("learned", "shrinkage")) and learned.get("p_start") is not None:
            base = float(learned["p_start"])
            p["_xi_source"] = "learned_dated_rates"
        else:
            base = p["share"]
            p["_xi_source"] = "fallback_not_learned"
            if rn >= 3:                                     # recency: last-3 starts blended with the season share
                r3 = max(rc.get(str(p.get("espn_id")), 0), rc.get(C.norm(p["name"]), 0)) / rn
                base = (1 - XI_RECENT_W) * base + XI_RECENT_W * r3
        if euro and last_eu:                            # European night: who started the last European match
            base = (1 - XI_EURO_W) * base + XI_EURO_W * (1.0 if C.norm(p["name"]) in last_eu else 0.0)
        s = base + 0.02 * (p["xg90"] + p["xa90"])
        _ld = p.get("load")
        if rng is None and _ld and _ld.get("rot") and p["pos"] != "G" and p["share"] > 0.5 and _ld.get("xi"):
            s -= 0.18 * _ld["rot"]                      # fatigue: projected XI leans away from heavy-load starters
        if rng is not None:
            s += rng.gauss(0, 0.06)
            if congestion_days is not None and congestion_days <= 3 and p["pos"] != "G" and p["share"] > 0.75:
                s -= 0.18 if rng.random() < min(0.7, 0.35 * rot) else 0.0      # rotation risk (manager habit)
            ld = p.get("load")                          # fatigue 2026-10-18: a heavy-load starter is rested per player
            if ld and ld.get("rot") and p["pos"] != "G" and p["share"] > 0.5 and rng.random() < ld["rot"]:
                s -= 0.18
            if rotate and p["share"] >= 0.55 and rng.random() < rotate * (0.8 if p["pos"] == "G" else 1.0):
                s -= 0.6                                # Phase 4d: cup / dead-game rotation (first-choice player rested)
        return s
    try:
        import sc_formation as FM
        form = club.get("formation") or FM.DEFAULT_FORMATION
        sc = {id(p): score(p) for p in avail}
        xi, _smap = FM.pick(avail, form, sc)
        if len(xi) >= 11:
            rest = sorted([p for p in avail if p not in xi], key=lambda p: -sc[id(p)])
            bench = [p for p in rest if p["pos"] != "G"][:8] + [p for p in rest if p["pos"] == "G"][:1]
            return xi, bench, form
    except Exception:                                   # noqa: BLE001
        pass
    ranked = sorted(avail, key=score, reverse=True)
    gks = [p for p in ranked if p["pos"] == "G"]
    need = {"D": 4, "M": 3, "F": 3}
    xi = gks[:1]
    for pos, n in need.items():
        xi += [p for p in ranked if p["pos"] == pos][:n]
    for p in ranked:                                     # fill gaps
        if len(xi) >= 11:
            break
        if p not in xi and p["pos"] != "G":
            xi.append(p)
    rest = [p for p in ranked if p not in xi]
    bench = [p for p in rest if p["pos"] != "G"][:8] + [p for p in rest if p["pos"] == "G"][:1]
    nd = sum(1 for p in xi if p["pos"] == "D"); nm = sum(1 for p in xi if p["pos"] == "M")
    nf = sum(1 for p in xi if p["pos"] == "F")
    return xi, bench, f"{nd}-{nm}-{nf}"


def early_form(league, club):
    """Phase 4b B3: this season's per-match numbers once a team has 5+ matches (else None).
    Blend into strength = the team model's current-season weight n / (n + PRIOR_MATCHES)."""
    if C.is_light(league):
        return None
    lm = league_model(league)
    tr = lm["teams"].get(str(club["espn_id"])) or {}
    cur = season_pair(league)[1]
    rows = []
    for m in _league_rows(league, cur):
        for s_, o in (("home", "away"), ("away", "home")):
            if str(m[s_].get("id")) == str(club["espn_id"]):
                rows.append((m[s_], m[o]))
    n = len(rows)
    if n < 5:
        return None
    avg = lambda f: round(sum(f(a, b) or 0 for a, b in rows) / n, 2)
    out = {"matches": n, "shots": avg(lambda a, b: a.get("shots")), "sot": avg(lambda a, b: a.get("sot")),
           "shots_against": avg(lambda a, b: b.get("shots")), "sot_against": avg(lambda a, b: b.get("sot")),
           "goals": avg(lambda a, b: a.get("goals")), "goals_against": avg(lambda a, b: b.get("goals")),
           "weight_in_strength": round(n / (n + PRIOR_MATCHES), 2)}
    us = C.LEAGUES[league]["us"]
    if us:
        d = (C.read_json(D.us_file(us, int(cur[:4])), {}) or {}).get("teams") or {}
        t = match_team(club["name"], list(d))
        if t and d.get(t):
            h = d[t]
            out["xg"] = round(sum(float(x["xG"]) for x in h) / len(h), 2)
            out["xga"] = round(sum(float(x["xGA"]) for x in h) / len(h), 2)
    try:
        import sc_squad as Q
        box = tot = 0
        for r in Q.load_summaries(league, cur).values():
            side = "home" if (r.get("home") or {}).get("id") == str(club["espn_id"]) else "away" if (r.get("away") or {}).get("id") == str(club["espn_id"]) else None
            if not side:
                continue
            nm = r[side].get("name")
            for e in r.get("ev") or []:
                if e.get("k") == "shot" and Q.ev_side(r, e) == side:
                    tot += 1; box += e.get("loc") != "out"
        if tot:
            out["shots_in_box"] = round(box / max(1, n), 2)
            out["box_share"] = round(box / tot, 3)
    except Exception:                                   # noqa: BLE001
        pass
    out["att_rating"] = round(tr.get("att_xg", 1.0), 3); out["def_rating"] = round(tr.get("def_xg", 1.0), 3)
    return out
