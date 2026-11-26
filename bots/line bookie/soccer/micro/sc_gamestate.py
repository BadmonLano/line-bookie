# -*- coding: utf-8 -*-
r"""
sc_gamestate.py - formation profiles, tactical subs, game-state modes and momentum (2026-10-18, formations 3-6).

Fitted on ESPN 2025-26 commentary (6 leagues, 6,108 team-matches with the side's formation; per-minute
game-state rates for 435k team-minutes) - see diag/formf_fit.py. Effects are relative, and the late-game
goal targets (late share, 1-0 holds, trailing-team goals, stoppage goals, goal-after-goal) are re-checked
by diag/formf_gamestate.py after every change.

  FORM_PROF         formation families. Only the back five beat noise (same team, team-demeaned):
                    own shots -12.8% (t -4.9), crosses -15%, headers -12%, outside shots -16%, corners -9%;
                    teams facing a back five cross +9% and head +14%. Back three: crosses/headers +2% (t~1).
                    Two strikers: shots against +1.3% (t 0.8). Shrunk by min(1, |t|/3); capped +-8%.
  MATCHUPS          back 3 v 2 strikers, 2 strikers v back 3, wingers v back 3: tested and NOT kept
                    (|t| < 2.5 or sign flips between the two directions of the same pairing = opponent mix).
  modes             park the bus (leader) / all-out attack (trailer). Intensity 0..1.5 rises 60' -> 85'
                    by margin (1 goal full, 2 goals 0.7 / 0.85, 3+ dead), stakes (knockout tie, live race,
                    derby; dead rubber lowers it), manager style (styles.json from his team's late shots
                    when leading / trailing vs the league) and coach levers / rules.
                    Real late signatures (76'+, vs the same team's whole-match rate):
                      leading by 1   shots x0.94, fewer crosses (0.156 v 0.196 share), cards 3.8 v 2.3 /90
                      trailing by 1  shots x1.32, crosses 0.264, headers 0.245, corners +26%, conv 0.077
  momentum          8 minutes after a goal: the conceding side pushes (shots up, quality down), the
                    scorer's chances are better (counters into space).
  tactics(side)     recomputed after every sub / shape change from the players on the pitch: target man
                    (striker header share) -> more crosses + headers; pace (wide players' fast-break share)
                    -> more counters; extra holding players / centre-backs vs the starting shape -> deeper
                    block (fewer shots for and against).
"""
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

STYLES = C.SHARED / "styles.json"
CAP = 0.08

# formation-family profile: multipliers (own shots, per-shot quality, header share, corners; opponent shots, opp headers)
FORM_PROF = {
    "b5": {"sh": 0.90, "q": 1.03, "head": 0.91, "corner": 0.93, "opp_sh": 1.01, "opp_head": 1.08},
    "b3": {"sh": 1.00, "q": 1.00, "head": 1.01, "corner": 1.00, "opp_sh": 1.00, "opp_head": 1.00},
    "st2": {"sh": 1.00, "q": 1.00, "head": 1.00, "corner": 1.00, "opp_sh": 1.004, "opp_head": 1.00},
}

# mode effects per unit of intensity
PARK = {"sh": -0.05, "q": 0.0, "opp_sh": 0.15, "opp_q": -0.08, "opp_head": 0.30, "opp_corner": 0.25,
        "fouls": 0.06, "cards": 0.55, "waste": 0.10}
ATTACK = {"sh": 0.15, "q": -0.07, "head": 0.32, "corner": 0.25, "opp_fast": 0.07, "opp_q": 0.05,
          "fouls": 0.08, "cards": 0.25}
MOM = {"min": 8, "conc_sh": 0.05, "conc_q": -0.06, "scorer_q": 0.05}
GK_UP = {"p": 0.30, "xg": 0.07, "empty_net": 0.08, "empty_xg": 0.55}


def family(form):
    try:
        p = [int(x) for x in str(form).split("-")]
    except ValueError:
        return set()
    if not p or sum(p) != 10:
        return set()
    out = set()
    if p[0] == 5:
        out.add("b5")
    elif p[0] == 3:
        out.add("b3")
    if p[-1] >= 2:
        out.add("st2")
    return out


def form_mult(form, key):
    m = 1.0
    for f in family(form):
        m *= FORM_PROF[f].get(key, 1.0)
    return min(1 + CAP, max(1 - CAP, m))


def label(slots_map, b5=False):
    """Formation label from the current slots (after subs / reshape). Wing-backs count in the back line in a back five."""
    v = [x for x in slots_map.values() if x != "GK"]
    back = v.count("CB") + v.count("FB") + (v.count("WB") if b5 else 0)
    st = v.count("ST")
    if not b5 and v.count("CB") == 3 and v.count("WB") == 2 and back == 3 and len(v) - back - st == 6 and st == 1:
        return "3-4-2-1"                            # wing-backs outside a back three: say it the way it's played
    return f"{back}-{len(v) - back - st}-{st}"


def label_key(form):
    """(back line, strikers) - a shape change means one of these moved."""
    try:
        p = [int(x) for x in str(form).split("-")]
        return (p[0], p[-1]) if p else None
    except ValueError:
        return None


# ── manager styles ───────────────────────────────────────────────────────────────────────
def build_styles():
    """Per team: late shots when leading / trailing vs the league (last two seasons of ESPN commentary)."""
    import sc_squad as Q
    acc = defaultdict(lambda: defaultdict(float))
    lg_acc = defaultdict(lambda: defaultdict(float))
    for lg in C.LEAGUE_ORDER:
        for s in Q.seasons(lg):
            for rec in Q.load_summaries(lg, s).values():
                H, A = rec.get("home"), rec.get("away")
                if not H or not A or not rec.get("ev"):
                    continue
                ix = Q.side_index(rec)
                names = {t: (sd, H["id"] if sd == "home" else A["id"]) for t, sd in ix.items()}
                ev = []
                for e in rec["ev"]:
                    try:
                        mn = str(e.get("min") or "").replace("'", "")
                        m = float(mn.split("+")[0]) + (0.5 if "+" in mn else 0)
                    except ValueError:
                        continue
                    ev.append((m, e))
                goals = [(m, names.get(e.get("team"), (None,))[0]) for m, e in ev if e["k"] == "shot" and e.get("res") == "goal"]
                tot = defaultdict(int)
                for m, e in ev:
                    if e["k"] == "shot" and e.get("team") in names:
                        tot[names[e["team"]][0]] += 1
                for side, tid in names.values():
                    rate = (tot[side] + 1) / 95.0
                    for m, e in ev:
                        pass
                    for st in ("lead", "trail"):
                        mins = sh = 0
                        for mi in range(76, 96):
                            gf = sum(1 for g, t in goals if g < mi and t == side); ga = sum(1 for g, t in goals if g < mi and t != side)
                            if (st == "lead" and gf - ga in (1, 2)) or (st == "trail" and ga - gf in (1, 2)):
                                mins += 1
                                sh += sum(1 for m, e in ev if e["k"] == "shot" and names.get(e.get("team"), (None,))[0] == side and mi - 1 < m <= mi)
                        if mins:
                            acc[(lg, tid)][st + "_sh"] += sh; acc[(lg, tid)][st + "_exp"] += mins * rate
                            lg_acc[lg][st + "_sh"] += sh; lg_acc[lg][st + "_exp"] += mins * rate
    out = {}
    for (lg, tid), a in acc.items():
        row = {}
        for st, key in (("lead", "park"), ("trail", "attack")):
            if a[st + "_exp"] <= 0 or lg_acc[lg][st + "_exp"] <= 0:
                continue
            team = a[st + "_sh"] / a[st + "_exp"]
            lgm = lg_acc[lg][st + "_sh"] / lg_acc[lg][st + "_exp"]
            k = a[st + "_exp"] / (a[st + "_exp"] + 6.0)          # shrink toward the league (about 6 expected shots)
            rel = 1 + k * (team / max(0.05, lgm) - 1)
            # park tendency is the inverse of shooting when ahead (sits deeper -> fewer shots)
            row[key] = round(min(1.5, max(0.6, (1 / rel) if key == "park" else rel)), 3)
        out[str(tid)] = row
    C.write_json(STYLES, {"built": C.now_et().isoformat(), "teams": out}, indent=None)
    _ST["mt"] = None
    return {"teams": len(out)}


_ST = {"mt": None, "d": {}}


def style(club):
    try:
        mt = STYLES.stat().st_mtime
    except OSError:
        return {}
    if _ST["mt"] != mt:
        _ST["d"] = (C.read_json(STYLES, {}) or {}).get("teams") or {}
        _ST["mt"] = mt
    return _ST["d"].get(str(club.get("espn_id"))) or {}


# ── intensity ────────────────────────────────────────────────────────────────────────────
def stakes(ctx, side_key):
    k = 1.0
    ctx = ctx or {}
    if ctx.get("first_leg") or ctx.get("knockout"):
        k *= 1.15
    if ctx.get("derby"):
        k *= 1.08
    ob = ((ctx.get("objectives") or {}).get(side_key) or {})
    if ob.get("live"):
        k *= 1.10
    if ((ctx.get("dead_rubber") or {}).get(side_key)):
        k *= 0.7
    return k


def modes(diff, minute, base_park=1.0, base_attack=1.0, force=None):
    """-> (park, attack) intensity for one side. diff = own - opponent (aggregate)."""
    ramp = min(1.0, max(0.0, (minute - 60.0) / 25.0))
    park = attack = 0.0
    if diff == 1:
        park = ramp
    elif diff == 2:
        park = 0.7 * ramp
    elif diff >= 3:
        park = 0.25 * ramp
    elif diff == -1:
        attack = ramp
    elif diff == -2:
        attack = 0.85 * ramp
    elif diff <= -3:
        attack = 0.35 * ramp
    park *= base_park
    attack *= base_attack
    if force == "park" and diff >= 0:
        park = max(park, 1.2)
    elif force == "attack" and diff <= 0:
        attack = max(attack, 1.2)
    return min(1.5, park), min(1.5, attack)


# ── tactics from the players on the pitch (subs shift the plan) ───────────────────────────
def tactics(s):
    """-> {"head": mult, "fast": mult, "block": n} from the side's current XI vs its starting shape."""
    slot = s.slot or {}
    on = [p for p in s.on if p["pos"] != "G"]
    sts = [p for p in on if slot.get(p["name"]) == "ST"]
    hs = [((s.pprof.get(p["name"]) or {}).get("head_share")) for p in sts]
    hs = [h for h in hs if h is not None]
    target = max(hs) if hs else 0.2
    head = min(1.12, max(0.93, 1 + 0.5 * (target - 0.22)))
    wide = [p for p in on if slot.get(p["name"]) in ("W", "ST", "WB")]
    fs = [((s.pprof.get(p["name"]) or {}).get("mix") or {}).get("fast", 0.05) for p in wide]
    pace = sum(fs) / len(fs) if fs else 0.05
    fast = min(1.6, max(0.7, 1 + 6 * (pace - 0.05)))
    deep = sum(1 for p in on if slot.get(p["name"]) in ("CB", "DM"))
    return {"head": head, "fast": fast, "deep": deep}


# ── roles phase: player roles / instructions / attributes on the pitch ───────────────────────
# Effects are measured against the club's TYPICAL XI (so league totals stay calibrated) and capped.
ROLE_K = {"fast": 0.006, "head": 0.004, "q": 0.003, "cover": 0.003, "flank": 0.004}
ROLE_CAP = {"fast": 0.12, "head": 0.06, "q": 0.04, "cover": 0.04, "flank": 0.06}
SWEEP = {"fast_q": 0.0025, "line": 0.0008, "lob": 0.0015}
INS_K = {"get_forward": 0.5, "stay_wide": 0.10, "creative": 0.05, "press": 0.04, "roam": 0.03, "attack_box": 0.4}
INS_CAP = 0.05


def _rv(rec, a, default=50.0):
    if not rec:
        return default
    return float((rec.get("attrs") or {}).get(a, default))


def _ins(rec, k, delta=0.0):
    if not rec:
        return 0.5 + delta
    i = (rec.get("instructions") or {}).get(k) or {}
    v = i.get("v", 0.5) + delta
    return min(i.get("hi", 1.0), max(i.get("lo", 0.0), v))


def role_vector(players, slot, rl, ins=None):
    """Team role summary for a set of outfield players: counter pace, crossing threat, creativity, cover, flank push."""
    ins = ins or {}
    def grp(names):
        return [p for p in players if slot.get(p["name"]) in names]
    fw = grp(("W", "ST", "AM"))
    wide = grp(("W", "FB", "WB"))
    mids = grp(("DM", "CM", "AM"))
    back = grp(("CB", "DM"))
    fbs = grp(("FB", "WB"))
    def mean(xs, d=50.0):
        return sum(xs) / len(xs) if xs else d
    r = lambda p: rl.get(p["name"])
    d = lambda p, k: (ins.get(p["name"]) or {}).get(k, 0.0)
    return {
        "pace": mean([_rv(r(p), "pace") for p in fw]),
        "cross": mean([_rv(r(p), "crossing") * (0.5 + _ins(r(p), "stay_wide", d(p, "stay_wide"))) for p in wide]),
        "create": mean([0.5 * _rv(r(p), "passing") + 50 * _ins(r(p), "creative", d(p, "creative")) for p in mids]),
        "cover": mean([_rv(r(p), "positioning") + (8 if (r(p) or {}).get("role", "").startswith("anchor") else 0) for p in back]),
        "flank": mean([100 * _ins(r(p), "get_forward", d(p, "get_forward")) for p in fbs], 50.0),
        "press": mean([100 * _ins(r(p), "press", d(p, "press")) for p in players], 50.0),
    }


def role_effects(cur, base):
    """-> multipliers from the current role vector vs the typical-XI baseline (capped)."""
    def m(key, k, cap, sign=1.0):
        return 1 + max(-cap, min(cap, sign * k * (cur[key] - base[key])))
    return {"fast": m("pace", ROLE_K["fast"], ROLE_CAP["fast"]),
            "head": m("cross", ROLE_K["head"], ROLE_CAP["head"]),
            "q": m("create", ROLE_K["q"], ROLE_CAP["q"]),
            "cover": m("cover", ROLE_K["cover"], ROLE_CAP["cover"], -1.0),       # opponent shot-rate mult
            "exposed": m("flank", ROLE_K["flank"], ROLE_CAP["flank"]),           # opponent counter (fast) mult
            "press": m("press", 0.002, 0.04, -1.0)}                              # opponent shot-rate mult


def stamina_k(rec):
    """Late-fade multiplier on the fatigue slope: 1.0 at stamina 62; 0.6..1.4."""
    if not rec:
        return 1.0
    k = 1 + (62 - _rv(rec, "stamina", 62)) / 60.0
    if rec.get("returning"):
        k += 0.15                                        # back from a long injury: not match-sharp yet
    return min(1.5, max(0.6, k))
