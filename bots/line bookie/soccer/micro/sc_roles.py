# -*- coding: utf-8 -*-
r"""
sc_roles.py - player roles, instructions, attributes, keeper styles and multi-position ratings (2026-10-18).

Sources (ESPN works alone; Understat only adds xG/xA when data_sources.understat is on):
  ESPN core athlete season statistics (league + season): minutes, starts, tackles, interceptions, clearances,
      blocks, fouls committed / suffered, offsides, crosses, long balls, through balls, passes, shot assists,
      headed shots; keepers: saves, shots faced, goals conceded, crosses caught, punches, smothers.
  ESPN commentary (summaries, two seasons): shot location (six / box / outside), body, situation (open, fast
      break, set piece), assist type (cross / through / pass), fouls won.
  ESPN lineups (two seasons, slot codes): every start's position and side -> multi-position ratings.
  Age from the ESPN roster when present (age curve); otherwise no age adjustment.
No tracking data is public for soccer: pace, strength and stamina are DERIVED proxies (marked "est" with the share
of the value that is role prior), never copied from game ratings.

  fetch_stats(lg, season)   polite (pause, skip fresh files) ESPN core stats -> data/_shared/pstats_<lg>_<season>.json
  build()                   -> data/_shared/roles.json  {players: {espn id: {...}}, built}
  player(p)                 -> role record for a squad player dict (by espn id, else name)

Shrinkage: every rate is shrunk toward the role mean with k = 900 minutes, so one game never flips a role, and the
role label needs a clear margin (ROLE_MARGIN) over the player's previous label to change (hysteresis).
"""
import math
import sys
import time
from collections import defaultdict, Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

CORE = "https://sports.core.api.espn.com/v2/sports/soccer/leagues/{slug}/seasons/{year}/types/1/athletes/{pid}/statistics"
OUT = C.SHARED / "roles.json"
K_MIN = 900.0                  # shrinkage: minutes of evidence worth as much as the role prior
ROLE_MARGIN = 0.15             # a new role label must beat the old one by this much (score units)
STALE_DAYS = {"usage": 3, "stats": 8}

KEEP = {"general": ("appearances", "starts", "minutes", "foulsCommitted", "foulsSuffered", "yellowCards", "redCards", "subIns", "subOuts"),
        "defensive": ("totalTackles", "effectiveTackles", "interceptions", "totalClearance", "blockedShots"),
        "offensive": ("totalCrosses", "accurateCrosses", "totalLongBalls", "accurateLongBalls", "totalThroughBalls",
                      "accurateThroughBalls", "totalPasses", "accuratePasses", "shotAssists", "totalShots", "shotsHeaded",
                      "headedGoals", "totalGoals", "goalAssists", "offsides"),
        "goalKeeping": ("saves", "shotsFaced", "goalsConceded", "crossesCaught", "punches", "smothers", "unclaimedCrosses",
                        "cleanSheet")}


def _year(season):
    return int(str(season)[:4])


def stats_file(lg, season):
    return C.SHARED / f"pstats_{lg}_{season}.json"


def _targets(lg, season):
    import sc_squad as Q
    ids = {}
    for r in Q.load_summaries(lg, season).values():
        for side in ("home", "away"):
            for p in (r.get(side) or {}).get("players") or []:
                if p.get("id") and (p.get("app") or p.get("st")):
                    ids[str(p["id"])] = p.get("name")
    return ids


def fetch_stats(lg, season, max_new=4000, pause=0.35, refresh_days=None):
    """ESPN core season stats for everyone who appeared in lg/season. Current season entries older than
    refresh_days are refetched (weekly job); last season's are kept."""
    f = stats_file(lg, season)
    have = C.read_json(f, {}) or {}
    pl = have.setdefault("players", {})
    ids = _targets(lg, season)
    now = time.time()
    todo = [i for i in ids if i not in pl or (refresh_days and now - pl[i].get("_t", 0) > refresh_days * 86400)][:max_new]
    slug = C.LEAGUES[lg]["espn"]
    n = err = 0
    for pid in todo:
        try:
            d = C.get_json(CORE.format(slug=slug, year=_year(season), pid=pid))
            row = {"_t": int(now), "name": ids[pid]}
            for c in (d.get("splits") or {}).get("categories") or []:
                for s in c.get("stats") or []:
                    if s.get("name") in KEEP.get(c.get("name"), ()):
                        row[s["name"]] = s.get("value") or 0.0
            pl[pid] = row
            n += 1
        except Exception:                               # noqa: BLE001
            pl.setdefault(pid, {"_t": int(now), "name": ids[pid], "_err": 1})
            err += 1
        if pause:
            time.sleep(pause)
        if n and n % 200 == 0:
            have["fetched"] = C.now_et().isoformat()
            C.write_json(f, have, indent=None)
    have["fetched"] = C.now_et().isoformat()
    C.write_json(f, have, indent=None)
    return {"league": lg, "season": season, "new": n, "errors": err, "total": len(pl)}


def fetch_all(refresh_days=7, pause=0.35):
    import sc_squad as Q
    out = []
    for lg in C.LEAGUE_ORDER:
        ss = Q.seasons(lg)
        for s in ss:
            out.append(fetch_stats(lg, s, pause=pause, refresh_days=refresh_days if s == ss[-1] else None))
    return out


AGES = C.SHARED / "ages.json"


def fetch_ages(pause=0.3):
    """Age / height / weight from the ESPN team rosters of the six leagues (one call per club)."""
    out = (C.read_json(AGES, {}) or {}).get("players") or {}
    n = 0
    for lg in C.LEAGUE_ORDER:
        slug = C.LEAGUES[lg]["espn"]
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            tid = tj.get("espn_team_id")
            if not tid:
                continue
            try:
                d = C.get_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams/{tid}/roster")
                for a in d.get("athletes") or []:
                    if a.get("id"):
                        out[str(a["id"])] = {"name": a.get("displayName"), "age": a.get("age"), "dob": a.get("dateOfBirth"),
                                             "h_in": a.get("height"), "w_lb": a.get("weight")}
                n += 1
            except Exception:                           # noqa: BLE001
                pass
            if pause:
                time.sleep(pause)
    C.write_json(AGES, {"fetched": C.now_et().isoformat(), "players": out}, indent=None)
    return {"clubs": n, "players": len(out)}


# ── build ────────────────────────────────────────────────────────────────────────────────
GROUP = {"GK": "GK", "CB": "CB", "FB": "FB", "WB": "FB", "DM": "DM", "CM": "CM", "AM": "AM", "W": "W", "ST": "ST"}
PRIOR_ATTR = {   # role priors (0-100) used where evidence is thin; marked est
    "pace":        {"GK": 30, "CB": 45, "FB": 65, "DM": 42, "CM": 50, "AM": 58, "W": 70, "ST": 62},
    "strength":    {"GK": 60, "CB": 68, "FB": 50, "DM": 58, "CM": 52, "AM": 42, "W": 40, "ST": 60},
    "aerial":      {"GK": 50, "CB": 70, "FB": 45, "DM": 52, "CM": 45, "AM": 35, "W": 32, "ST": 58},
    "positioning": {"GK": 50, "CB": 55, "FB": 50, "DM": 58, "CM": 52, "AM": 45, "W": 40, "ST": 48},
    "passing":     {"GK": 40, "CB": 50, "FB": 52, "DM": 60, "CM": 62, "AM": 65, "W": 55, "ST": 45},
    "dribbling":   {"GK": 10, "CB": 30, "FB": 50, "DM": 45, "CM": 52, "AM": 65, "W": 70, "ST": 58},
    "crossing":    {"GK": 5, "CB": 20, "FB": 60, "DM": 35, "CM": 42, "AM": 50, "W": 62, "ST": 30},
    "tackling":    {"GK": 10, "CB": 65, "FB": 58, "DM": 65, "CM": 52, "AM": 35, "W": 30, "ST": 25},
    "finishing":   {"GK": 5, "CB": 25, "FB": 30, "DM": 35, "CM": 42, "AM": 55, "W": 58, "ST": 68},
    "stamina":     {"GK": 60, "CB": 60, "FB": 66, "DM": 64, "CM": 66, "AM": 58, "W": 58, "ST": 56},
}
KEEPER_ATTR = ("shot_stopping", "claiming", "sweeping", "distribution")


def _p90(v, mins):
    return 90.0 * (v or 0.0) / max(1.0, mins)


def _agg_stats():
    """espn id -> season-weighted stats (current 1.0, last season 0.6) + minutes."""
    import sc_squad as Q
    out = defaultdict(lambda: defaultdict(float))
    for lg in C.LEAGUE_ORDER:
        ss = Q.seasons(lg)
        for s in ss:
            w = 1.0 if s == ss[-1] else 0.6
            pl = (C.read_json(stats_file(lg, s), {}) or {}).get("players") or {}
            for pid, row in pl.items():
                if row.get("_err"):
                    continue
                o = out[pid]
                for k, v in row.items():
                    if k.startswith("_") or k == "name":
                        continue
                    o[k] += w * float(v or 0.0)
                o["_w_min"] += w * float(row.get("minutes") or 0.0)
                o["_t"] = max(o.get("_t", 0), row.get("_t", 0))
                o["_name"] = row.get("name")
                o["_lg"] = lg
    return out


def _feat(st, prof):
    m = st.get("minutes", 0.0)
    f = {
        "tkl": _p90(st.get("totalTackles"), m), "tkl_pct": (st.get("effectiveTackles", 0) + 1) / (st.get("totalTackles", 0) + 2),
        "int": _p90(st.get("interceptions"), m), "clr": _p90(st.get("totalClearance"), m), "blk": _p90(st.get("blockedShots"), m),
        "fc": _p90(st.get("foulsCommitted"), m), "fs": _p90(st.get("foulsSuffered"), m), "off": _p90(st.get("offsides"), m),
        "crs": _p90(st.get("totalCrosses"), m), "crs_acc": (st.get("accurateCrosses", 0) + 1) / (st.get("totalCrosses", 0) + 4),
        "lb": _p90(st.get("totalLongBalls"), m), "thr": _p90(st.get("totalThroughBalls"), m),
        "pas": _p90(st.get("totalPasses"), m), "pas_acc": (st.get("accuratePasses", 0) + 8) / (st.get("totalPasses", 0) + 10),
        "sa": _p90(st.get("shotAssists"), m), "sh": _p90(st.get("totalShots"), m),
        "hsh": _hsh(st, prof),
        "conv": (st.get("totalGoals", 0) + 0.5) / (st.get("totalShots", 0) + 5),
        "lb_share": (st.get("totalLongBalls", 0) + 1) / (st.get("totalPasses", 0) + 4),
        "sub_off": (st.get("subOuts", 0) + 0.5) / (st.get("starts", 0) + 2),
        "box": _box(prof), "fast": ((prof or {}).get("mix") or {}).get("fast"),
        "x_ast": None, "t_ast": None,
        # keepers
        "sv": (st.get("saves", 0) + 7) / (st.get("saves", 0) + st.get("goalsConceded", 0) + 10),
        "claim": _p90(st.get("crossesCaught", 0) + st.get("punches", 0), m), "smo": _p90(st.get("smothers"), m),
    }
    at = (prof or {}).get("ast_types") or {}
    tot = sum(at.values())
    if tot >= 3:
        f["x_ast"] = (at.get("cross", 0) + 0.3) / (tot + 1.5)
        f["t_ast"] = (at.get("through", 0) + 0.1) / (tot + 1.5)
    return f


def _hsh(st, prof):
    """Headed-shot share. ESPN's shotsHeaded is always 0, so use commentary profiles (head_share x shots),
    shrunk to ~15% with 10 pseudo-shots; fallback headed goals / goals. Low-volume shooters stay near the prior."""
    sh = float((prof or {}).get("sh") or 0)
    if sh > 0 and (prof or {}).get("head_share") is not None:
        return (prof["head_share"] * sh + 1.5) / (sh + 10.0)
    g = float(st.get("totalGoals") or 0)
    if g > 0:
        return (float(st.get("headedGoals") or 0) + 0.6) / (g + 4.0)
    return None


def _box(prof):
    """In-box shot share, shrunk to 60% with 8 pseudo-shots so a 2-shot season can't read as a box player."""
    if not prof or prof.get("box_share") is None:
        return None
    sh = float(prof.get("sh") or 0)
    return (prof["box_share"] * sh + 0.6 * 8.0) / (sh + 8.0)


def _z(groups, key):
    """per-group mean/sd of a feature (minutes-weighted, >= 450 min)."""
    out = {}
    for g, rows in groups.items():
        vals = [(f[key], w) for f, w in rows if f.get(key) is not None]
        if len(vals) < 5:
            continue
        sw = sum(w for _, w in vals)
        mu = sum(v * w for v, w in vals) / sw
        sd = math.sqrt(sum(w * (v - mu) ** 2 for v, w in vals) / sw) or 1e-6
        out[g] = (mu, sd)
    return out


def _sig(x):
    return 1 / (1 + math.exp(-x))


def build():
    import sc_formation as FM, sc_profiles as PR
    fmd = FM.data().get("players") or {}
    st_all = _agg_stats()
    ages = (C.read_json(AGES, {}) or {}).get("players") or {}
    prev = ((C.read_json(OUT, {}) or {}).get("players")) or {}
    returns = (C.read_json(INJ, {}) or {}).get("returns") or {}
    prof_by = {}
    for lg in C.LEAGUE_ORDER:
        for k, v in (PR.load(lg).get("players") or {}).items():
            prof_by.setdefault(k, v)
    keepers_by = {}
    for lg in C.LEAGUE_ORDER:
        for k, v in (PR.load(lg).get("keepers") or {}).items():
            keepers_by.setdefault(k, v)
    _st = [(v.get("stop"), v.get("sot") or 0) for v in keepers_by.values() if v.get("stop") and (v.get("sot") or 0) >= 30]
    _sw = sum(w for _, w in _st) or 1.0
    _mu = sum(x * w for x, w in _st) / _sw if _st else 1.0
    stop_sd = (math.sqrt(sum(w * (x - _mu) ** 2 for x, w in _st) / _sw) if len(_st) >= 5 else 0.08) or 0.08
    feats, groups = {}, defaultdict(list)
    for pid, st in st_all.items():
        if st.get("minutes", 0) < 90:
            continue
        fm = fmd.get(pid) or {}
        role = fm.get("role")
        if not role:
            role = "GK" if st.get("saves", 0) + st.get("goalsConceded", 0) > 3 and st.get("totalShots", 0) == 0 else None
        if not role:
            continue
        g = GROUP.get(role, "CM")
        nm = st.get("_name") or fm.get("name")
        f = _feat(st, prof_by.get(C.norm(nm or "")))
        feats[pid] = (g, f, st, fm, nm)
        if st["minutes"] >= 450:
            groups[g].append((f, st["minutes"]))
    keys = ("tkl", "tkl_pct", "int", "clr", "blk", "fc", "fs", "off", "crs", "crs_acc", "lb", "thr", "pas", "pas_acc", "sa", "sh",
            "hsh", "conv", "lb_share", "sub_off", "box", "fast", "x_ast", "t_ast", "sv", "claim", "smo")
    zs = {k: _z(groups, k) for k in keys}
    players = {}
    for pid, (g, f, st, fm, nm) in feats.items():
        mins = st["minutes"]
        rel = mins / (mins + K_MIN)                    # evidence share (shrinkage)

        def z(k):
            mu_sd = zs[k].get(g)
            if not mu_sd or f.get(k) is None:
                return 0.0
            return max(-3.0, min(3.0, rel * (f[k] - mu_sd[0]) / mu_sd[1]))
        roles = fm.get("roles") or {fm.get("role") or g: 1.0}
        ent = -sum(v * math.log(v) for v in roles.values() if v > 0)
        side = fm.get("side") or "C"
        strong = (prof_by.get(C.norm(nm or "")) or {}).get("strong")
        rec = {"name": nm, "group": g, "pos": fm.get("role") or g, "minutes": round(mins), "evidence": round(rel, 2),
               "side": side, "foot": strong, "updated": C.now_et().date().isoformat(),
               "data_through": time.strftime("%Y-%m-%d", time.localtime(st.get("_t") or time.time()))}
        sc = _role_scores(g, z, side, strong, ent)
        old = (prev.get(pid) or {}).get("role")
        best = max(sc.items(), key=lambda kv: kv[1])
        if old in sc and old != best[0] and best[1] - sc[old] < ROLE_MARGIN:
            best = (old, sc[old])                       # hysteresis: keep the old label unless clearly beaten
        rec["role"] = best[0]
        rec["role_scores"] = {k: round(v, 2) for k, v in sorted(sc.items(), key=lambda kv: -kv[1])}
        rec["instructions"] = _instructions(g, z, ent, rel)
        rec["attrs"], rec["est"] = _attributes(g, z, f, rel, ages.get(pid), st)
        if g == "GK":
            kp = keepers_by.get(C.norm(nm or "")) or {}
            if kp.get("stop") and kp.get("sot"):
                # shot quality-aware stopping (goals prevented vs expected, ev_side fixed) beats raw save %
                zs_ = max(-3.0, min(3.0, (kp["stop"] - _mu) / stop_sd)) * kp["sot"] / (kp["sot"] + 60.0)
                rec["attrs"]["shot_stopping"] = int(round(min(99, max(1, 50 + 14 * (0.7 * zs_ + 0.3 * z("sv"))))))
            sweep = z("smo") + 0.7 * (-z("lb_share")) + 0.5 * z("pas_acc")
            rec["keeper"] = {"style": "sweeper-keeper" if sweep > 0.9 else "line keeper" if sweep < -0.6 else "balanced",
                             "sweep_idx": round(sweep, 2), "save_pct": round(kp.get("save_shr") or f["sv"], 3),
                             "claims90": round(f["claim"], 2), "smothers90": round(f["smo"], 2),
                             "long_ball_share": round(f["lb_share"], 2)}
            rec["role"] = rec["keeper"]["style"]
        rec["positions"] = _positions(roles, fm.get("n") or 0, side)
        if pid in returns:
            rec["returning"] = returns[pid]              # back from a long injury: sharper late fade for 14 days
        players[pid] = rec
    C.write_json(OUT, {"built": C.now_et().isoformat(), "k_min": K_MIN, "players": players}, indent=None)
    _CACHE["mt"] = None
    return {"players": len(players), "groups": {g: len(v) for g, v in groups.items()}}


def _role_scores(g, z, side, strong, ent):
    inv = 1.0 if (strong and side in ("L", "R") and strong != side) else -0.5 if (strong and strong == side) else 0.0
    if g == "CB":
        return {"ball-playing CB": z("pas") + z("lb") + z("pas_acc"), "stopper": z("clr") + z("fc") + z("blk") + z("hsh"),
                "CB": 0.6}
    if g == "FB":
        return {"overlapping full-back": z("crs") + z("x_ast") + 0.5 * z("sa"),
                "inverted full-back": z("pas") + z("pas_acc") - z("crs") + 0.5 * inv,
                "defensive full-back": z("tkl") + z("int") - z("crs") - z("sa"), "full-back": 0.6}
    if g == "DM":
        return {"anchor (holding CDM)": z("int") + z("tkl") - z("sh") - z("sa") - z("box"),
                "deep-lying playmaker": z("pas") + z("lb") + z("thr") + z("sa") - z("sh"),
                "box-to-box": z("sh") + z("box") + z("tkl") + 0.5 * z("fs"), "holding mid": 0.6}
    if g == "CM":
        return {"box-to-box": z("sh") + z("box") + z("tkl"), "deep-lying playmaker": z("pas") + z("lb") + z("pas_acc") - z("sh"),
                "advanced playmaker": z("sa") + z("thr") + z("fs"), "central mid": 0.6}
    if g == "AM":
        sc = {"advanced playmaker": z("sa") + z("thr") + z("pas"), "shadow striker": z("sh") + z("box") + z("off"), "No. 10": 0.6}
    elif g == "W":
        sc = {"touchline winger": z("crs") + z("x_ast") - z("sh") - inv, "inverted winger": z("sh") - z("crs") + 1.5 * inv + 0.5 * z("fs"),
              "inside forward": z("sh") + z("box") + z("off") + 0.5 * inv, "winger": 0.6}
    elif g == "ST":
        sc = {"target man": 2 * z("hsh") + z("fs") + z("box") - z("off") * 0.3, "poacher": z("box") + z("off") - z("sa") - z("pas"),
              "false 9": z("sa") + z("pas") - z("box") + z("thr"), "complete forward": 0.6 + 0.3 * (z("sh") + z("sa"))}
    else:
        return {"keeper": 1.0}
    if ent >= 0.85 and z("sa") > 0.6 and z("sh") > 0.6:
        sc["free roamer"] = 1.0 + z("sa") + z("sh")      # Messi: plays everywhere across the front and makes + takes chances
    return sc


def _instructions(g, z, ent, rel):
    """Sliders 0..1 with the player's real range (coach tweaks stay inside it)."""
    raw = {
        "get_forward": _sig(0.9 * (z("sh") + z("box") + 0.5 * z("off")) / 2),
        "stay_wide": _sig(0.9 * (z("crs") + (z("x_ast") or 0)) / 1.5),
        "roam": min(1.0, ent / 1.4),
        "creative": _sig(0.9 * (z("thr") + z("sa") + 0.5 * z("lb")) / 2),
        "press": _sig(0.9 * (z("tkl") + 0.5 * z("fc")) / 1.5),
        "attack_box": _sig(0.9 * (z("hsh") + z("box") + z("sh")) / 2.0),
    }
    out = {}
    for k, v in raw.items():
        half = 0.12 + 0.18 * (1 - rel)
        out[k] = {"v": round(v, 2), "lo": round(max(0.0, v - half), 2), "hi": round(min(1.0, v + half), 2)}
    return out


def _age_adj(age, attr):
    if not age:
        return 0.0
    if attr == "pace":
        return -1.6 * max(0, age - 27) + 1.0 * max(0, 23 - age) * 0
    if attr == "stamina":
        return -1.2 * max(0, age - 30)
    if attr in ("positioning", "passing"):
        return 0.8 * min(6, max(0, age - 24))
    return 0.0


def _attributes(g, z, f, rel, age_rec, st):
    age = (age_rec or {}).get("age")
    ev = {   # z-evidence for each attribute (within role group)
        "pace": 0.8 * z("fs") + 0.6 * (z("fast") or 0) + 0.5 * z("off"),
        "strength": 0.8 * z("fs") * (1 if g == "ST" else 0.4) + 0.6 * z("hsh") + 0.4 * z("blk"),
        "aerial": 1.2 * z("hsh") + (0.5 * z("clr") if g == "CB" else 0),
        "positioning": z("int") - 0.6 * z("fc") + 0.3 * z("blk"),          # reads it, wins it without fouling (Busquets)
        "passing": 0.8 * z("pas") + 0.8 * z("pas_acc") + 0.6 * z("sa") + 0.4 * z("thr"),
        "dribbling": 1.0 * z("fs") + 0.4 * z("sa"),
        "crossing": z("crs") + 0.8 * z("crs_acc"),
        "tackling": z("tkl") + 0.8 * z("tkl_pct"),
        "finishing": z("conv") + 0.3 * z("box"),
        "stamina": -1.0 * z("sub_off"),
    }
    out, est = {}, {}
    for a, e in ev.items():
        prior = PRIOR_ATTR[a].get(g, 50)
        v = prior + 12 * e + _age_adj(age, a)
        out[a] = int(round(min(99, max(1, v))))
        # share of the value that is role prior (no direct measurement): pace/strength/stamina always partly estimated
        direct = {"pace": 0.45, "strength": 0.5, "stamina": 0.55}.get(a, 0.85)
        est[a] = round(1 - rel * direct, 2)
    if g == "GK":
        out = {"shot_stopping": int(round(min(99, max(1, 50 + 14 * z("sv"))))),
               "claiming": int(round(min(99, max(1, 50 + 12 * z("claim"))))),
               "sweeping": int(round(min(99, max(1, 50 + 12 * z("smo") - 6 * z("lb_share"))))),
               "distribution": int(round(min(99, max(1, 50 + 10 * z("pas_acc") - 4 * z("lb_share"))))),
               "stamina": 70}
        est = {k: round(1 - rel * 0.85, 2) for k in out}
    return out, est


def _positions(roles, n, side):
    """Multi-position ratings 0-100 from real starts (two seasons, recency-weighted) + role adjacency."""
    import sc_formation as FM
    fam = {}
    exp = min(1.0, (n or 0) / 12.0)
    for slot in ("GK", "CB", "FB", "WB", "DM", "CM", "AM", "W", "ST"):
        played = roles.get(slot, 0.0)
        adj = FM.best_fit(roles, slot)
        r = 100 * (0.55 * adj + 0.45 * min(1.0, played * 2.5)) * (0.85 + 0.15 * exp)
        if r >= 55:
            fam[slot] = int(round(r))
    return dict(sorted(fam.items(), key=lambda kv: -kv[1]))


INJ = C.SHARED / "roles_injuries.json"
LONG_OUT_DAYS = 21
RETURN_DAYS = 14


def track_injuries(inj_now):
    """inj_now: {espn id: name} injured right now. Players back after >= 21 days out get a 'returning' stamp for
    14 days (match sharpness: faster late fade). -> list of returning ids."""
    d = C.read_json(INJ, {}) or {}
    out_since = d.get("out_since") or {}
    returns = d.get("returns") or {}
    today = C.now_et().date()
    back = []
    for pid in inj_now:
        out_since.setdefault(pid, today.isoformat())
    for pid in list(out_since):
        if pid not in inj_now:
            days = (today - C.to_et(out_since[pid] + "T12:00:00").date()).days if out_since[pid] else 0
            if days >= LONG_OUT_DAYS:
                returns[pid] = today.isoformat(); back.append(pid)
            out_since.pop(pid)
    returns = {k: v for k, v in returns.items() if (today - C.to_et(v + "T12:00:00").date()).days <= RETURN_DAYS}
    C.write_json(INJ, {"updated": C.now_et().isoformat(), "out_since": out_since, "returns": returns}, indent=None)
    return back


_CACHE = {"mt": None, "d": {}, "by_name": {}}


def data():
    try:
        mt = OUT.stat().st_mtime
    except OSError:
        return {}
    if _CACHE["mt"] != mt:
        _CACHE["d"] = (C.read_json(OUT, {}) or {}).get("players") or {}
        _CACHE["by_name"] = {C.norm(v.get("name") or ""): k for k, v in _CACHE["d"].items()}
        _CACHE["mt"] = mt
    return _CACHE["d"]


def player(p):
    d = data()
    pid = str(p.get("espn_id") or p.get("espn_player_id") or p.get("id") or "")
    if pid and pid in d:
        return d[pid]
    k = _CACHE["by_name"].get(C.norm(p.get("name") or ""))
    return d.get(k) if k else None


def stale(days=STALE_DAYS["stats"]):
    """Health check: roles.json older than `days`, or players whose stats are older than that."""
    d = C.read_json(OUT, {}) or {}
    b = C.to_et(d.get("built")) if d.get("built") else None
    age = (C.now_et() - b).days if b else None
    return {"built_days": age, "stale": age is None or age > days, "players": len(d.get("players") or {})}


def main(argv):
    cmd = argv[0] if argv else "show"
    if cmd == "fetch":
        print(fetch_all()); print(fetch_ages())
    elif cmd == "build":
        print(build())
    elif cmd == "show":
        q = C.norm(" ".join(argv[1:]))
        for pid, r in data().items():
            if q and q in C.norm(r.get("name") or ""):
                print(pid, r)


if __name__ == "__main__":
    main(sys.argv[1:])
