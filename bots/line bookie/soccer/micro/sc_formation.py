# -*- coding: utf-8 -*-
r"""
sc_formation.py - real formations and fine positions (2026-10-18, formations step 1-2).

  fetch(key)     ESPN match summaries -> per side: formation + every player's slot code (CD-L, LM, AM-R, CF-L, ...)
                 and formationPlace. key = a club league (current season) or "cups" (UEFA + domestic cups).
                 Stored compactly in _shared/lineups_<key>_<season>.json (incremental, throttled by C.http).
  build()        _shared/formations.json:
                   teams[team_id]   usual formation = most common in the last 8 matches (all comps; ties -> the
                                    latest game), reset to matches since a new manager (sc_news.manager_change)
                   players[id]      fine role counts from starts: GK CB FB WB DM CM AM W ST (+ side L/C/R)
  role(form, code)  ESPN slot codes are relative to the formation (LM/RM are the double pivot in a 4-2-3-1, the
                 wing-backs in a 3-4-2-1 and wide midfielders in a 4-4-2), so codes map through the formation.
  slots(form)    outfield slot roles for a formation, e.g. 4-2-3-1 -> FB CB CB FB DM DM W AM W ST
  player_role(p) fine role for a squad player: ESPN starts (current, then prior season) -> Understat position
                 -> ESPN roster position (G/D/M/F), with a generic default per group
  team_formation(league, club)  usual formation (or None)

    python sc_formation.py fetch [key|all] | build | show <league> <club>
"""
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D

OUT = C.SHARED / "formations.json"
ROLES = ("GK", "CB", "FB", "WB", "DM", "CM", "AM", "W", "ST")
GROUP = {"GK": "G", "CB": "D", "FB": "D", "WB": "D", "DM": "M", "CM": "M", "AM": "M", "W": "F", "ST": "F"}
DEFAULT_ROLE = {"G": "GK", "D": "CB", "M": "CM", "F": "ST"}
DEFAULT_FORMATION = "4-2-3-1"           # most common in every league we hold (EPL 72%, La Liga 38% of 2026-27 XIs)
LAST_N = 8

# role compatibility (fit of a player whose role is row, in a slot of role col)
FIT = {
    "CB": {"CB": 1.0, "FB": 0.55, "WB": 0.5, "DM": 0.6, "CM": 0.35},
    "FB": {"FB": 1.0, "WB": 0.95, "CB": 0.65, "W": 0.5, "CM": 0.4, "DM": 0.45},
    "WB": {"WB": 1.0, "FB": 0.9, "W": 0.7, "CB": 0.45, "CM": 0.45},
    "DM": {"DM": 1.0, "CM": 0.9, "CB": 0.65, "AM": 0.5},
    "CM": {"CM": 1.0, "DM": 0.85, "AM": 0.85, "W": 0.55, "WB": 0.4},
    "AM": {"AM": 1.0, "CM": 0.8, "W": 0.85, "ST": 0.7, "DM": 0.45},
    "W": {"W": 1.0, "AM": 0.85, "WB": 0.6, "ST": 0.7, "FB": 0.45, "CM": 0.5},
    "ST": {"ST": 1.0, "AM": 0.6, "W": 0.65},
    "GK": {"GK": 1.0},
}


def fit(role, slot):
    return FIT.get(role, {}).get(slot, 0.2)


def _shape(form):
    try:
        parts = [int(x) for x in str(form).split("-")]
        return parts if sum(parts) == 10 and len(parts) >= 3 else None
    except ValueError:
        return None


def slots(form):
    """Outfield slot roles for a formation (10), back line first."""
    p = _shape(form) or [4, 2, 3, 1]
    back, rest = p[0], p[1:]
    out = []
    if back == 3:
        out += ["CB"] * 3
    elif back == 5:
        out += ["WB", "CB", "CB", "CB", "WB"]
    else:
        out += ["FB"] + ["CB"] * (back - 2) + ["FB"]
    if len(rest) == 2:                       # x-mid-fwd  (4-4-2, 4-3-3, 3-5-2, 5-3-2, 3-4-3, 5-4-1)
        mid, fwd = rest
        wide_mid = back == 3                 # 3-at-the-back: outermost mids are wing-backs
        if wide_mid:
            out += ["WB"] + ["CM"] * (mid - 2) + ["WB"] if mid >= 4 else ["CM"] * mid
            if mid == 5:
                out[-4] = "DM"               # 3-5-2: middle of the five sits
        elif mid == 4:
            out += ["W", "CM", "CM", "W"]
        elif mid == 3:
            out += ["DM", "CM", "CM"] if fwd == 3 else ["CM", "DM", "CM"]
        elif mid == 5:
            out += ["W", "CM", "DM", "CM", "W"]
        else:
            out += ["CM"] * mid
        if fwd == 3:
            out += ["W", "ST", "W"]
        else:
            out += ["ST"] * fwd
    elif len(rest) == 3:                     # 4-2-3-1, 4-1-4-1, 3-4-2-1, 4-4-1-1, 4-3-2-1, 4-2-2-2, 3-4-1-2
        a, b, c = rest
        if back == 3 and a == 4:
            out += ["WB", "CM", "CM", "WB"]
        elif back == 3 and a == 1 and b == 4:          # 3-1-4-2
            out += ["DM"]; b = -4
        elif a == 1:
            out += ["DM"]
        elif a == 2:
            out += ["DM", "DM"]
        elif a == 4:
            out += ["W", "CM", "CM", "W"]
        else:
            out += ["CM"] * a
        if b == -4:
            out += ["WB", "CM", "CM", "WB"]
        elif b == 3:
            out += ["W", "AM", "W"]
        elif b == 4:
            out += ["W", "CM", "CM", "W"]
        elif b == 2:
            out += ["AM", "AM"] if c == 1 else ["W", "W"] if c == 2 else ["AM", "AM"]
        else:
            out += ["AM"] * b
        out += ["ST"] * c
    else:                                    # 4 lines e.g. 4-1-2-1-2 / 3-4-1-1-1
        out += ["DM"] * rest[0] + ["CM"] * rest[1] + ["AM"] * sum(rest[2:-1]) + ["ST"] * rest[-1]
    out = (out + ["CM"] * 10)[:10]
    return out


def role(form, code):
    """Fine role from an ESPN slot code, read through the formation. -> (role, side)"""
    c = str(code or "").upper()
    if not c or c == "SUB":
        return None, None
    side = "L" if c.endswith("-L") or c[:1] == "L" and c not in ("LM",) and len(c) <= 3 and c != "LB" else None
    side = "L" if c in ("LB", "LWB", "LM", "LW", "LF", "AM-L", "CD-L", "CM-L", "CF-L", "DM-L") else \
           "R" if c in ("RB", "RWB", "RM", "RW", "RF", "AM-R", "CD-R", "CM-R", "CF-R", "DM-R") else "C"
    base = c.split("-")[0]
    p = _shape(form) or [4, 2, 3, 1]
    back, rest = p[0], p[1:]
    if base in ("G", "GK"):
        return "GK", "C"
    if base in ("CD", "CB", "SW"):
        return "CB", side
    if base in ("LB", "RB"):
        return ("WB" if back == 5 else "FB"), side
    if base in ("LWB", "RWB"):
        return "WB", side
    if base in ("DM", "CDM"):
        return "DM", side
    if base in ("LW", "RW", "LF", "RF"):
        return "W", side
    if base in ("F", "ST", "CF") and c not in ("CF-L", "CF-R"):
        return "ST", side
    if c in ("CF-L", "CF-R"):
        # 3-4-2-1 / 4-3-2-1: the "2" behind a lone striker are attacking mids; two-striker shapes: strikers
        return ("AM" if (rest[-1] == 1 and len(rest) == 3) else "ST"), side
    if base == "AM":
        if c in ("AM-L", "AM-R"):
            return ("W" if (len(rest) == 3 and rest[1] == 3) else "AM"), side
        return "AM", side
    if base in ("LM", "RM"):
        if back == 3:
            return "WB", side
        if len(rest) == 3 and rest[0] == 2:          # 4-2-3-1 / 4-2-2-2: LM/RM are the double pivot
            return "DM", side
        if len(rest) == 2 and rest[0] == 3:          # 4-3-3 / 5-3-2: the two shuttlers either side of the 6
            return "CM", side
        return "W", side                              # 4-4-2, 4-1-4-1, 5-4-1: wide midfielders
    if base in ("CM", "M"):
        if len(rest) == 2 and rest[0] == 3 and c == "CM":
            return "DM", side                         # 4-3-3: the lone "CM" (place 4) is the holding 6
        if len(rest) == 2 and rest[0] == 5 and c == "CM":
            return "DM", side
        return "CM", side
    return None, None


# ── fetch ────────────────────────────────────────────────────────────────────────────────
def lu_file(key, season):
    return C.SHARED / f"lineups_{key}_{season}.json"


def _compact(d, ev_id, date, slug):
    rec = {"id": str(ev_id), "date": date, "slug": slug}
    for r in d.get("rosters") or []:
        side = r.get("homeAway")
        if side not in ("home", "away"):
            continue
        form = r.get("formation")
        pl = []
        for p in r.get("roster") or []:
            a = p.get("athlete") or {}
            code = (p.get("position") or {}).get("abbreviation")
            pl.append([str(a.get("id") or ""), a.get("displayName"), code, str(p.get("formationPlace") or ""),
                       1 if p.get("starter") else 0, 1 if p.get("subbedIn") else 0])
        rec[side] = {"id": str((r.get("team") or {}).get("id")), "formation": form, "pl": pl}
    return rec


def _targets(key, prior=False):
    if key == "cups":
        return [(f["id"], f["date"], f["slug"]) for f in D.cup_fixtures() if f.get("completed") and f.get("slug")], "2026-27"
    import sc_model as M
    cur = M.season_pair(key)[0 if prior else 1]
    slug = C.LEAGUES[key]["espn"]
    return [(m["id"], m["date"], slug) for m in D.load_matches(key, cur) if m.get("completed")], cur


def fetch(key, max_new=1500, prior=False, pause=0.0):
    """prior=True: last season's lineups (roles phase: two seasons of real positions). pause: polite gap (s)."""
    import time
    rows, season = _targets(key, prior and key != "cups")
    f = lu_file(key, season)
    have = C.read_json(f, {}) or {}
    todo = [r for r in rows if str(r[0]) not in have][:max_new]
    n = err = 0
    for ev, date, slug in todo:
        try:
            have[str(ev)] = _compact(D.summary(slug, ev), ev, date, slug)
            n += 1
        except Exception:                               # noqa: BLE001
            err += 1
        if pause:
            time.sleep(pause)
        if n and n % 100 == 0:
            C.write_json(f, have, indent=None)
    C.write_json(f, have, indent=None)
    return {"key": key, "season": season, "new": n, "errors": err, "total": len(have)}


def fetch_all():
    return [fetch(k) for k in list(C.LEAGUE_ORDER) + ["cups"]]


# ── build ────────────────────────────────────────────────────────────────────────────────
def _all_lineups():
    for p in sorted(C.SHARED.glob("lineups_*.json")):
        for rec in (C.read_json(p, {}) or {}).values():
            yield rec


def _team_index():
    """team id -> (league, club) over every tier."""
    out = {}
    for lg in C.club_leagues():
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            if tj.get("espn_team_id"):
                out[str(tj["espn_team_id"])] = (lg, club)
    return out


def build():
    try:
        import sc_news as NW
    except Exception:                                   # noqa: BLE001
        NW = None
    tix = _team_index()
    games = defaultdict(list)                           # team id -> [(date, formation, event)]
    proles = defaultdict(lambda: defaultdict(float))    # player id -> role -> weight
    psides = defaultdict(Counter)
    pstarts = Counter()
    pname = {}
    recs = sorted(_all_lineups(), key=lambda r: r.get("date") or "")
    now = C.now_et()
    for rec in recs:
        age_d = max(0.0, (now - (C.to_et(rec.get("date")) or now)).days)
        w = 0.5 ** (age_d / 120.0)                      # recency weight (half-life 4 months)
        for side in ("home", "away"):
            t = rec.get(side)
            if not t or not _shape(t.get("formation")):
                continue
            games[t["id"]].append((rec.get("date") or "", t["formation"], rec["id"]))
            for pid, nm, code, place, st, _sin in t["pl"]:
                if not st or not pid:
                    continue
                r, sd = role(t["formation"], code)
                if r:
                    proles[pid][r] += w
                    pstarts[pid] += 1
                    psides[pid][sd] += 1
                    pname[pid] = nm
    teams = {}
    for tid, g in games.items():
        g.sort()
        lc = tix.get(tid)
        since = None
        if lc and NW:
            try:
                mc = NW.manager_change(lc[0], lc[1])
                since = (mc or {}).get("date")
            except Exception:                           # noqa: BLE001
                since = None
        pool = [x for x in g if since and x[0] >= str(since)[:10]] if since else []
        reset = bool(pool)
        last = (pool or g)[-LAST_N:]
        cnt = Counter(x[1] for x in last)
        top = max(cnt.values())
        tied = {f for f, n in cnt.items() if n == top}
        usual = next(x[1] for x in reversed(last) if x[1] in tied)
        teams[tid] = {"usual": usual, "last": [x[1] for x in last], "n": len(last), "latest": last[-1][1],
                      "latest_date": last[-1][0][:10], "club": "/".join(lc) if lc else None,
                      "manager_reset": since if reset else None, "share": round(top / len(last), 2)}
    players = {}
    for pid, rs in proles.items():
        tot = sum(rs.values())
        best = max(rs.items(), key=lambda kv: kv[1])[0]
        players[pid] = {"role": best, "roles": {k: round(v / tot, 2) for k, v in sorted(rs.items(), key=lambda kv: -kv[1])},
                        "side": psides[pid].most_common(1)[0][0] if psides[pid] else "C", "name": pname.get(pid),
                        "n": pstarts[pid]}
    C.write_json(OUT, {"built": now.isoformat(), "teams": teams, "players": players}, indent=None)
    _CACHE["mt"] = None
    return {"teams": len(teams), "players": len(players), "lineups": len(recs)}


_CACHE = {"mt": None, "d": {}}


def data():
    try:
        mt = OUT.stat().st_mtime
    except OSError:
        return {"teams": {}, "players": {}}
    if _CACHE["mt"] != mt:
        _CACHE["d"] = C.read_json(OUT, {}) or {}
        _CACHE["mt"] = mt
    return _CACHE["d"]


def team_formation(club):
    t = (data().get("teams") or {}).get(str(club.get("espn_id")))
    return t["usual"] if t else None


def team_info(club):
    return (data().get("teams") or {}).get(str(club.get("espn_id")))


_US = {}


def _us_pos(name, league):
    us = (C.LEAGUES.get(league) or {}).get("us")
    if not us:
        return None
    if league not in _US:
        import sc_model as M
        cur = M.season_pair(league)[1]
        d = {}
        for yr in (int(cur[:4]), int(cur[:4]) - 1):
            for p in (C.read_json(D.us_file(us, yr), {}) or {}).get("players") or []:
                d.setdefault(C.norm(p.get("name")), p.get("pos"))
        _US[league] = d
    return _US[league].get(C.norm(name))


def player_role(p, league=None):
    """-> (role, roles{role: share}, side, source)."""
    pid = str(p.get("espn_player_id") or p.get("id") or "")
    r = (data().get("players") or {}).get(pid) if pid else None
    if r and (r.get("n") or 0) >= MIN_STARTS:
        return r["role"], r["roles"], r.get("side") or "C", "espn"
    fb = _fallback(p, league)
    if r:                                               # few starts: blend with the position-group fallback
        k = (r.get("n") or 1) / MIN_STARTS
        mix = defaultdict(float)
        for rl, sh in r["roles"].items():
            mix[rl] += k * sh
        for rl, sh in fb[1].items():
            mix[rl] += (1 - k) * sh
        best = max(mix.items(), key=lambda kv: kv[1])[0]
        return best, {a: round(b, 2) for a, b in sorted(mix.items(), key=lambda kv: -kv[1])}, r.get("side") or "C", "espn+" + fb[3]
    return fb


MIN_STARTS = 3


def _fallback(p, league):
    g = p.get("pos") or "M"
    u = _us_pos(p.get("name"), league) if league else None
    if u:
        toks = str(u).split()
        if "GK" in toks:
            return "GK", {"GK": 1.0}, "C", "understat"
        if toks[:1] == ["D"] and "M" in toks:
            return "FB", {"FB": 0.6, "WB": 0.4}, "C", "understat"
        if toks[:1] == ["F"] and "M" in toks:
            return "W", {"W": 0.6, "AM": 0.4}, "C", "understat"
        if toks[:1] == ["M"] and "F" in toks:
            return "AM", {"AM": 0.6, "W": 0.4}, "C", "understat"
        if toks[:1] == ["M"] and "D" in toks:
            return "DM", {"DM": 0.6, "CM": 0.4}, "C", "understat"
    dr = DEFAULT_ROLE.get(g, "CM")
    return dr, {dr: 1.0}, "C", "default"


def best_fit(roles, slot):
    """Fit of a player with role shares `roles` in `slot` (best of his roles, weighted toward his main one)."""
    if not roles:
        return 0.3
    return max(fit(r, slot) * (0.75 + 0.25 * sh) for r, sh in roles.items())


def main(argv):
    cmd = argv[0] if argv else "build"
    if cmd == "fetch":
        k = argv[1] if len(argv) > 1 else "all"
        print(fetch_all() if k == "all" else fetch(k))
    elif cmd == "build":
        print(build())
    elif cmd == "show":
        import sc_model as M
        c = M._load_club(argv[1], argv[2]) if hasattr(M, "_load_club") else None
        print(team_info(c) if c else None)


if __name__ == "__main__":
    main(sys.argv[1:])


# ── XI / slot helpers (sc_model.pick_xi, sc_engine subs) ─────────────────────────────────
FIT_PENALTY = 0.55          # selection score lost by a player fully out of position (score scale: minutes share 0..1)


def pick(players, form, score):
    """Fill GK + the formation's 10 outfield slots. players: available squad; score: {id(p): value}.
    -> (xi ordered GK + slots, {name: slot})"""
    sl = slots(form)
    gks = sorted([p for p in players if p["pos"] == "G"], key=lambda p: -score[id(p)])
    outf = [p for p in players if p["pos"] != "G"]
    pairs = []
    for p in outf:
        rs = p.get("roles") or {DEFAULT_ROLE.get(p["pos"], "CM"): 1.0}
        for i, s in enumerate(sl):
            pairs.append((score[id(p)] - FIT_PENALTY * (1.0 - best_fit(rs, s)), i, id(p), p))
    pairs.sort(key=lambda x: -x[0])
    took, filled = set(), {}
    for v, i, pid, p in pairs:
        if i in filled or pid in took:
            continue
        filled[i] = p
        took.add(pid)
        if len(filled) == len(sl):
            break
    xi = gks[:1] + [filled[i] for i in sorted(filled)]
    smap = {p["name"]: sl[i] for i, p in filled.items()}
    if gks:
        smap[gks[0]["name"]] = "GK"
    # short squads: fill any gap with the best remaining outfielders
    for p in sorted(outf, key=lambda p: -score[id(p)]):
        if len(xi) >= 11:
            break
        if id(p) not in took:
            xi.append(p); took.add(id(p)); smap[p["name"]] = p.get("role") or DEFAULT_ROLE.get(p["pos"], "CM")
    return xi, smap


TRY_SHAPES = ("4-2-3-1", "4-3-3", "4-4-2", "4-1-4-1", "3-4-2-1", "3-5-2", "3-4-3", "5-3-2", "5-4-1", "4-3-1-2")
FEASIBLE_FIT = 0.80         # step 6: a shape is playable if the best XI for it averages >= 0.80 role fit


def feasible(players, usual=None):
    """Shapes this squad can field: [(form, avg_fit)], best first; the usual shape is always included."""
    av = [p for p in players if not p.get("out")]
    score = {id(p): p.get("share", 0.5) for p in av}
    out = []
    for f in dict.fromkeys(([usual] if usual else []) + list(TRY_SHAPES)):
        if not _shape(f):
            continue
        xi, smap = pick(av, f, score)
        fits = [best_fit(p.get("roles") or {DEFAULT_ROLE.get(p["pos"], "CM"): 1.0}, smap.get(p["name"], "CM"))
                for p in xi if p["pos"] != "G"]
        avg = sum(fits) / max(1, len(fits))
        if avg >= FEASIBLE_FIT or f == usual:
            out.append((f, round(avg, 2)))
    return sorted(out, key=lambda x: (x[0] != usual, -x[1]))


COARSE = ("G", "GK", "D", "M", "F")
# confirmed line -> slots it may take (Valverde listed "D" plays full-back, not the pivot)
LINE_SLOTS = {"D": ("FB", "CB", "WB"), "M": ("DM", "CM", "AM", "W", "WB"), "F": ("ST", "W", "AM"), "G": ("GK",), "GK": ("GK",)}


def assign_slots(xi, form, codes=None):
    """{name: slot} for an XI already chosen (confirmed lineup or legacy pick). codes: {name: ESPN slot code}."""
    out, line = {}, {}
    if codes:
        for p in xi:
            c = str(codes.get(p["name"]) or "").upper()
            if c in COARSE:                          # pre-match ESPN rosters give only G / D / M / F: a line, not a slot
                line[p["name"]] = c
                if c in ("G", "GK"):
                    out[p["name"]] = "GK"
                continue
            r, _sd = role(form, c)
            if r:
                out[p["name"]] = r
        if len(out) >= 10:
            return out
    sl = slots(form)
    rest = [p for p in xi if p["name"] not in out]
    for p in rest:
        if p["pos"] == "G" and "GK" not in out.values():
            out[p["name"]] = "GK"
    free = list(sl)
    for v in out.values():
        if v in free:
            free.remove(v)
    rest = [p for p in rest if p["name"] not in out]
    pairs = sorted(((best_fit(p.get("roles") or {DEFAULT_ROLE.get(p["pos"], "CM"): 1.0}, s)
                     - (0 if s in LINE_SLOTS.get(line.get(p["name"]), (s,)) else 5.0), j, p["name"])
                    for p in rest for j, s in enumerate(free)), reverse=True)
    used_j = set()
    for f_, j, nm in pairs:
        if nm in out or j in used_j:
            continue
        out[nm] = free[j]; used_j.add(j)
    for p in xi:
        out.setdefault(p["name"], p.get("role") or DEFAULT_ROLE.get(p["pos"], "CM"))
    return out


def formation_of(smap):
    """Label from a {name: slot} map, e.g. after subs (CB/FB/WB backs - DM/CM/W/AM - ST)."""
    v = [s for s in smap.values() if s != "GK"]
    back = sum(1 for s in v if s in ("CB", "FB")) + sum(1 for s in v if s == "WB" and sum(1 for x in v if x == "CB") >= 3 and False)
    st = sum(1 for s in v if s == "ST")
    return f"{back}-{len(v) - back - st}-{st}"
