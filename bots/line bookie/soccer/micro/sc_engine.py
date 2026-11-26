# -*- coding: utf-8 -*-
r"""
sc_engine.py - minute-by-minute soccer match engine (2026-10-17).

One match: 90 minutes + stoppage (two halves), xG-based chances, shots / on target, penalties,
own goals, corners, fouls, yellow / second yellow / straight red, game-state effects (trailing
sides push, leaders sit back), fatigue, 5 subs in 3 windows (half-time is free), in-match
injuries. League games can end level (3/1/0 points); knockout cup ties go to extra time
(30 min, a 6th sub) and then penalties.

Inputs come from sc_model (club ratings + XI), sc_narr (intensity), the coaches (dials + in-game
rules) and config\tunables.json (per-league knobs fitted by sc_calib).
"""
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_model as M
import sc_gamestate as G
import sc_realgame as RG

TUNABLES_FILE = C.CONFIG / "tunables.json"
KNOBS = {  # name: (default, min, max, max step per tune)
    "xg_scale": (1.0, 0.75, 1.3, 0.05), "goal_scale": (1.0, 0.75, 1.3, 0.05), "home_adv": (1.0, 0.4, 1.8, 0.1),
    "shot_scale": (1.0, 0.75, 1.3, 0.05), "sot_scale": (1.0, 0.75, 1.3, 0.05), "corner_scale": (1.0, 0.7, 1.4, 0.05),
    "foul_scale": (1.0, 0.7, 1.4, 0.05), "card_scale": (1.0, 0.6, 1.6, 0.08), "red_scale": (1.0, 0.4, 2.2, 0.15),
    "draw_pull": (0.0, -0.3, 0.5, 0.05), "stoppage": (1.0, 0.7, 1.4, 0.05),
}
PEN_XG = 0.78
XG_FLOOR = 0.012            # Phase 4d: no shot below ~1% (Understat's lowest shots are ~0.01); trims the sim's fat low tail
XG_SHAPE = 0.6            # per-shot xG dispersion (gamma shape); real shot xG CV ~1.3 -> shape ~0.6 (Phase 4b A4)
PEN_RATE = 0.125            # penalties per team per match (league-average side)
OG_RATE = 0.035             # own goals per team per match
INJ_RATE = 0.012            # in-match injury per player per match
PLAY_MIN = 100.0            # 90 + mean stoppage (~4 + ~6.5): per-match rates are spread over this
WINDOWS = ((64, 6), (74, 6), (85, 4))   # Phase 4d: real sub minutes (ESPN commentary, 6 leagues): 55-64 18%,
                                         # 65-74 26%, 75-84 28%, 85+ 17%, HT 8%, 46-54 1%; 0 HT subs in 75% of team-matches
STAR_SHARE = 0.75                        # minutes share that marks a first-choice star
DIAL_LIMITS = {"attack": (0.85, 1.15), "quality": (0.9, 1.1), "defend": (0.85, 1.15), "press": (-1.0, 1.0),
               "tempo": (0.9, 1.1), "set_pieces": (0.9, 1.2), "sub_shift": (-10, 10)}


def _mismatch_cfg():
    """config\\mismatch.json (hot reload via the loop); env SC_MISMATCH=0/1 overrides 'on' (backtests)."""
    import os
    d = {"on": False, "k": 0.6, "t": 0.25, "cap": 1.25, "mid_w": 0.5, "xi_w": 1.0, "shot_share": 0.6, "lead_esc": 0.15}
    try:
        d.update(C.read_json(C.CONFIG / "mismatch.json", {}) or {})
    except Exception:                              # noqa: BLE001
        pass
    if os.environ.get("SC_MISMATCH") in ("0", "1"):
        d["on"] = os.environ["SC_MISMATCH"] == "1"
    import json as _j
    if os.environ.get("SC_MISMATCH_KNOBS"):
        d.update(_j.loads(os.environ["SC_MISMATCH_KNOBS"]))
    d["cap"] = min(1.4, max(1.0, float(d["cap"])))
    return d


MISMATCH = _mismatch_cfg()


def tunables(league):
    if C.is_light(league):
        league = "epl"                                  # light tiers live in the EPL frame
    raw = (C.read_json(TUNABLES_FILE, {}) or {}).get("leagues", {}).get(league, {})
    out = {}
    for k, (d, lo, hi, _s) in KNOBS.items():
        v = raw.get(k, d)
        v = v.get("value", d) if isinstance(v, dict) else v
        try:
            out[k] = min(hi, max(lo, float(v)))
        except (TypeError, ValueError):
            out[k] = d
    return out


def clamp_dials(d):
    d = dict(d or {})
    out = {}
    for k, (lo, hi) in DIAL_LIMITS.items():
        v = d.get(k, 0.0 if k in ("press", "sub_shift") else 1.0)
        try:
            out[k] = min(hi, max(lo, float(v)))
        except (TypeError, ValueError):
            out[k] = 0.0 if k in ("press", "sub_shift") else 1.0
    out["feature"] = d.get("feature")            # player name to feed (shot share x1.25)
    out["rest"] = d.get("rest")                  # player name capped near 60'
    out["bench"] = d.get("bench")                # player name kept out of the XI
    out["formation"] = d.get("formation")        # formations step 6: coach's pre-match shape (feasible shapes only)
    out["mode"] = d.get("mode")                  # "park" / "attack" / "balanced": game-state lean (coach or default)
    out["instruct"] = d.get("instruct") or []    # roles phase: [{"player", "set": slider, "dir"}] within the player's range
    return out


# ── pre-match side expectations ──────────────────────────────────────────────────────────
def _xgps(p):
    return (p["xg90"] / p["sh90"]) if p["sh90"] > 0.05 else 0.06


def side_params(me, opp, home, lm, tune, ctx=None, dials=None, rest_days=None, travel_mi=0.0):
    lg = lm["lg"]
    tr, to = me["rating"] or {}, opp["rating"] or {}
    g = lambda r, k: float(r.get(k, 1.0) or 1.0)
    ha_x = math.sqrt(lg["xg_h"] / max(0.3, lg["xg_a"])) ** tune["home_adv"]
    ha_x = ha_x if home else 1.0 / ha_x
    if ctx and ctx.get("neutral"):                # Phase 4c: one-off final at a neutral venue
        ha_x = 1.0
    ha_s = ha_x ** 0.75
    ctx = ctx or {}
    dl = clamp_dials(dials)
    cong = 1.0
    if rest_days is not None and rest_days <= 3:
        cong = 0.975 if rest_days == 3 else 0.96
    trav = 1.0 - min(0.03, 0.01 * travel_mi / 1000.0) if not home else 1.0
    inten = float(ctx.get("intensity", 1.0) or 1.0)
    X = (lg["xg_team"] * g(tr, "att_xg") * g(to, "def_xg") * ha_x * tune["xg_scale"] * g(tr, "form_mult")
         * cong * trav * dl["attack"] * dl["quality"] / (clamp_dials(ctx.get("opp_dials")).get("defend", 1.0)))
    S = (lg["shots"] * g(tr, "att_sh") * g(to, "def_sh") * ha_s * tune["shot_scale"] * cong * trav * dl["attack"]
         * dl["tempo"] * (1 + 0.02 * dl["press"]) / clamp_dials(ctx.get("opp_dials")).get("defend", 1.0))
    Cn = lg["corners"] * g(tr, "att_c") * g(to, "def_c") * (ha_s ** 0.6) * tune["corner_scale"] * dl["set_pieces"] ** 0.5
    F = lg["fouls"] * g(tr, "fouls") * tune["foul_scale"] * (1 + 0.06 * dl["press"]) * inten ** 1.5
    ycpf = (lg["yc"] / max(1.0, lg["fouls"])) * g(tr, "yc") / max(0.6, g(tr, "fouls")) * tune["card_scale"] * inten ** 2
    rc_rate = lg["rc"] * RED_STRAIGHT_K * tune["red_scale"] * inten ** 2
    poss = 50.0 * g(tr, "poss")
    # MISMATCH (2026-10-30): front line far better than the other side's defence + midfield.
    # log-index from team ratings (own attack x opponent leakiness x midfield control); the XI part and
    # the capped boost are applied in make_side. 0 when off.
    mm = 0.0
    if MISMATCH.get("on"):
        try:
            mm = (math.log(max(0.3, g(tr, "att_xg"))) + math.log(max(0.3, g(to, "def_xg")))
                  + MISMATCH["mid_w"] * math.log(max(0.5, g(tr, "poss")) / max(0.5, g(to, "poss"))))
        except Exception:                          # noqa: BLE001
            mm = 0.0
    return {"mm": mm, "X": X, "S": S, "C": Cn, "F": F, "ycpf": ycpf, "rc": rc_rate, "poss": poss, "dials": dl,
            "finish": g(tr, "finish"), "keep": g(tr, "keep"), "cong": cong, "trav": trav, "set_pieces": dl["set_pieces"]}


# ── Phase 4b: context modules applied to the side params ─────────────────────────────────
SIT_XG = {"open": 0.96, "fast": 1.25, "corner": 1.15, "set": 1.22, "dfk": 0.55}   # relative per-shot xG by situation
# approved 2026-10-18: set-piece goal share toward real (ESPN commentary 2 seasons: corner+set = 16.9% of non-pen
# shot goals, a set-piece goal in 39% of matches; sim was 11-13% / 28%). Was open 1.0 fast 1.30 corner .85 set .90;
# open/fast trimmed so the mean per-shot xG is unchanged at the real shot mix.
FOUL_CONC = 1.6          # approved 2026-10-18: fouls concentrate on the usual foulers (weight = fouls/90 ** FOUL_CONC)
FD_CONC = 1.4            # same for fouls drawn (prop backtest: P(1+) was .65/.62 vs real .56/.54)
LG_SIT = {"fast": 0.05, "corner": 0.10, "set": 0.05, "dfk": 0.025}               # league fallback shot mix
DERBY_K = 0.12
CAP_EXTRAS = 0.08


def apply_extras(hp, ap, ctx, lm, tune):
    """Atmosphere, derby compression, objectives (dead rubber), new-manager bounce, weather, pitch,
    referee. Each side's total xG change is capped at +-8%. Records what was applied in pp['mods']."""
    ex = (ctx or {}).get("extras") or {}
    mods = {"home": {}, "away": {}}
    x0 = {"home": hp["X"], "away": ap["X"]}
    P = {"home": hp, "away": ap}
    at = ex.get("atmos") or {}
    if at:
        hm, am = at.get("home_mult", 1.0), at.get("away_mult", 1.0)
        hp["X"] *= hm; hp["S"] *= hm ** 0.75; ap["X"] *= am; ap["S"] *= am ** 0.75
        hp["ycpf"] *= at.get("card_home", 1.0); ap["ycpf"] *= at.get("card_away", 1.0)
        mods["home"]["atmos"] = hm; mods["away"]["atmos"] = am
        mods["home"]["ref_crowd"] = at.get("card_home", 1.0); mods["away"]["ref_crowd"] = at.get("card_away", 1.0)
    if (ctx or {}).get("derby"):
        g = math.sqrt(hp["X"] * ap["X"])
        for k_, pp in P.items():
            new = pp["X"] ** (1 - DERBY_K) * g ** DERBY_K
            mods[k_]["derby"] = round(new / pp["X"], 4)
            pp["X"] = new
    for k_, dr in ((ctx or {}).get("dead_rubber") or {}).items():
        if dr:
            P[k_]["X"] *= 0.98; mods[k_]["dead_rubber"] = 0.98
    for k_, mg in (ex.get("mgr") or {}).items():
        P[k_]["X"] *= mg["bounce"]; mods[k_]["new_manager"] = mg["bounce"]
    try:                                                 # rules audit 2026-10-19: cooling breaks need WBGT >= 32 C
        raw = (ex.get("wx") or {}).get("wx") or {}
        if raw.get("temp") is not None and raw.get("rh") is not None:
            T, RH = float(raw["temp"]), float(raw["rh"])
            e = RH / 100.0 * 6.105 * math.exp(17.27 * T / (237.7 + T))
            wb = 0.567 * T + 0.393 * e + 3.94                # BoM simplified WBGT (shade)
            for pp in P.values():
                pp["wbgt"] = round(wb, 1)
    except Exception:                                    # noqa: BLE001
        pass
    w = (ex.get("wx") or {}).get("fx") or {}
    if w and w.get("flags"):
        for k_, pp in P.items():
            f = w.get("goals", 1.0) * w.get("quality", 1.0) ** 0.5
            pp["X"] *= f; pp["F"] *= w.get("foul", 1.0)
            pp["wx_fatigue"] = w.get("fatigue", 0.0); pp["wx_var"] = w.get("var", 0.0); pp["late_press"] = w.get("late_press", 1.0)
            mods[k_]["weather"] = round(f, 4)
    pt = ex.get("pitch") or {}
    if pt:
        if pt.get("surface") == "turf" and pt.get("away_surface") != "turf":
            hp["X"] *= 1.01; ap["X"] *= 0.99; ap["turf_fatigue"] = 0.005
            mods["home"]["turf"] = 1.01; mods["away"]["turf"] = 0.99
        dims = pt.get("dims") or (105, 68)
        if dims[0] * dims[1] <= 101 * 66:
            for k_, pp in P.items():
                pp["X"] *= 0.99; mods[k_]["small_pitch"] = 0.99
    rf = ex.get("ref") or {}
    if rf:
        for k_, pp in P.items():
            pp["ycpf"] *= rf.get("cards", 1.0); pp["F"] *= rf.get("fouls", 1.0); pp["pen_mult"] = rf.get("pens", 1.0)
            mods[k_]["referee"] = rf.get("name")
    for k_, pp in P.items():
        lo, hi = x0[k_] * (1 - CAP_EXTRAS), x0[k_] * (1 + CAP_EXTRAS)
        pp["X"] = min(hi, max(lo, pp["X"]))
        pp["mods"] = mods[k_]
    return mods


def _team_prof(club):
    try:
        import sc_profiles as PR
        return PR.team(club["league"], club["espn_id"]) or {}
    except Exception:                               # noqa: BLE001
        return {}


def _player_prof(club, name):
    try:
        import sc_profiles as PR
        return PR.player(club["league"], name) or {}
    except Exception:                               # noqa: BLE001
        return {}


class Side:
    __slots__ = ("key", "club", "pp", "xi", "bench", "on", "box", "goals", "stats", "subs_left", "windows_left",
                 "red", "base_w", "xgps_k", "pen_taker", "form", "plan", "rules", "formation", "fatigue0", "slot",
                 "tprof", "pprof", "sit_p", "dfk_taker", "gk_stop", "opp_def", "carry", "sub_budget", "rot_f",
                 "form_cur", "b5", "tac", "deep0", "style", "md", "mom", "fx", "done", "rl", "ins", "rbase", "reff", "gk_sweep", "pr", "f0rest", "mm_boost", "mm_idx", "xi_source", "agents", "audit", "policy_state")


OUT_A = 1.0          # props: outside-the-box goal share scale (fit to ESPN commentary, sc_props targets)
OUT_XG0 = 0.13       # shots below this xG are the long-range ones


def _p_out(xg, league):
    """P(goal came from outside the box | foot, open/fast/set play, xG)."""
    import sc_props as PRP
    a = OUT_A * PRP.cal_mult(league, "out")
    return max(0.0, min(0.92, a * (OUT_XG0 - xg) / OUT_XG0 * 1.6))


def _save(o):
    gk = next((q for q in o.on if q["pos"] == "G"), None)
    if gk is not None:
        o.box[gk["name"]]["sv"] += 1


def _pick_i(rng, w):
    t = sum(w) * rng.random()
    for i, x in enumerate(w):
        t -= x
        if t <= 0:
            return i
    return len(w) - 1


def _props_after(s, o, rng, league, end_min, boxes=None, own_stats=None, opp_stats=None):
    """props: tackles / interceptions / offsides per player from real per-90 rates x minutes (tackles and
    interceptions scale with the opponent's possession, offsides with own shots). Team totals are calibrated to
    ESPN 2026-27 via sc_props cal (props_cal.json)."""
    import sc_props as PRP
    box = boxes if boxes is not None else s.box
    ost = own_stats if own_stats is not None else s.stats
    sst = opp_stats if opp_stats is not None else o.stats
    po = max(20.0, min(80.0, sst["poss_sum"] / max(1, sst["poss_n"])))
    k_def = (po / 50.0) ** 0.8
    k_off = max(0.3, ost.get("shots", 0) / 13.5) ** 0.5
    ct, ci, co = PRP.cal_mult(league, "tkl"), PRP.cal_mult(league, "int"), PRP.cal_mult(league, "off")
    for p in list(s.xi) + list(s.bench):
        row = box.get(p["name"])
        if not row or row["on"] is None:
            continue
        on = float(row["on"]); off = float(row["off"]) if row["off"] is not None else float(end_min)
        mins = max(0.0, min(end_min, off) - on)
        if mins <= 0 or p["pos"] == "G":
            continue
        r = s.pr.get(p["name"]) or {}
        row["tkl"] += _poisson(rng, r.get("tkl", 1.4) * mins / 90.0 * k_def * ct)
        row["int"] += _poisson(rng, r.get("int", 0.8) * mins / 90.0 * k_def * ci)
        row["offs"] += _poisson(rng, r.get("off", 0.15) * mins / 90.0 * k_off * co)


def _inj_h(p, single=False):
    h = p.get("inj90")
    if h is None:
        h = INJ_RATE * 95.0 / 90.0                      # old flat rate when no model value
    if p.get("load"):
        h *= p["load"].get("inj_mult", 1.0)             # fatigue: heavy 14-day load (small, capped)
    if single:
        import sc_injury as INJ
        h = min(h * INJ.SINGLE_SCALE, INJ.SINGLE_CAP90)
    return h


def _box_row(p, started):
    return {"name": p["name"], "pos": p["pos"], "start": started, "min": 0.0, "on": 0 if started else None, "off": None,
            "g": 0, "a": 0, "sh": 0, "sot": 0, "kp": 0, "xg": 0.0, "yc": 0, "rc": 0, "og": 0,
            "fc": 0, "fd": 0, "tkl": 0, "int": 0, "offs": 0, "sv": 0}      # props (2026-10-18)


ROT_EFFECT = (0.20, 0.10, 0.25)   # Phase 4d: per unit of first-choice share rested -> own shots -20%, own shot
                                  # quality -10%, opponent shots +25% (rotated XIs: weaker, less coordinated). Sized so
                                  # big-club v lower-tier cup ties land near the strength model, which is calibrated
                                  # on 288 real 2025-26 domestic cup ties (rotation included)


_BENCH_LOGGED = set()


def _bench_log(club, name, ok, why):
    """coach bench calls (2026-10-18, approved): one line per club/player/outcome -> logs\\coach_calls.log."""
    k = (club.get("name") or club.get("club"), name, ok, why)
    if k in _BENCH_LOGGED:
        return
    _BENCH_LOGGED.add(k)
    try:
        C.log(f"bench {name} ({k[0]}): {'APPLIED' if ok else 'REJECTED'} - {why}", "coach_calls.log")
    except Exception:                             # noqa: BLE001
        pass


def _apply_bench(club, xi, bench, name):
    """A coach 'bench P' call: P leaves the XI for a like-for-like player. A benched keeper is replaced by a real
    backup keeper (matchday bench first, then the squad, never injured/suspended, never an outfielder); with no
    backup keeper the call is rejected so the GK slot is never empty."""
    b = next((p for p in xi if C.norm(p["name"]) == C.norm(name)), None)
    if not b:
        _bench_log(club, name, False, "not in the starting XI"); return xi, bench
    if b["pos"] == "G":
        # the club's real No. 2: most minutes this season (+30% of last season's), bench copy first, else the squad
        xin = {C.norm(p["name"]) for p in xi}
        pool = [q for q in (club.get("players") or []) if q.get("pos") == "G" and not q.get("out")
                and C.norm(q.get("name", "")) not in xin]
        best = max(pool, key=lambda q: (q.get("cur_min") or 0) + 0.3 * (q.get("prior_min") or 0), default=None)
        rep = None
        if best:
            rep = next((q for q in bench if C.norm(q["name"]) == C.norm(best["name"])), None)
            if not rep:
                rep = best; bench = list(bench) + [rep]
        if not rep:
            rep = next((q for q in bench if q["pos"] == "G"), None)
        if not rep:
            _bench_log(club, name, False, "no fit backup keeper in the squad"); return xi, bench
        why = f"keeper swap, {rep['name']} starts"
    else:
        rep = next((q for q in bench if q["pos"] == b["pos"]), None) or next((q for q in bench if q["pos"] != "G"), None)
        if not rep:
            _bench_log(club, name, False, "no outfield replacement on the bench"); return xi, bench
        why = f"{rep['name']} starts"
    xi = [rep if p is b else p for p in xi]
    bench = [q for q in bench if q is not rep] + [b]
    _bench_log(club, name, True, why)
    return xi, bench


def make_side(key, club, pp, rng, lineup=None, rest_days=None, typical=None, rotate=0.0):
    s = Side()
    s.key, s.club, s.pp = key, club, pp
    dl = pp["dials"]
    cf = dl.get("formation")
    xi, bench, form = M.pick_xi(dict(club, formation=cf) if cf and not lineup else club, rng, rest_days, lineup, rotate)
    if dl.get("bench"):
        xi, bench = _apply_bench(club, xi, bench, dl["bench"])
    s.xi, s.bench, s.formation = xi, list(bench), form
    if lineup and lineup.get("xi"):
        s.xi_source = "confirmed_lineup"
    elif any(str((p.get("_learned_xi") or {}).get("method") or "").startswith(("learned", "shrinkage")) for p in xi):
        s.xi_source = "learned_dated_rates"
    else:
        s.xi_source = "fallback_not_learned"
    try:                                          # formations step 2: each starter's slot (GK CB FB WB DM CM AM W ST)
        import sc_formation as FM
        s.slot = FM.assign_slots(xi, form if FM._shape(form) else (club.get("formation") or FM.DEFAULT_FORMATION),
                                 (lineup or {}).get("codes") if lineup else None)
    except Exception:                             # noqa: BLE001
        s.slot = {}
    if cf and cf != s.formation and s.slot:       # coach shape over a confirmed XI: same players, new slots
        try:
            s.slot = FM.assign_slots(xi, cf, None); s.formation = cf
        except Exception:                         # noqa: BLE001
            pass
    s.on = list(xi)
    s.box = {p["name"]: _box_row(p, True) for p in xi}
    try:                                            # props: per-90 tackles / interceptions / fouls / offsides
        import sc_props as PRP
        s.pr = {p["name"]: PRP.rates(p["name"], p["pos"]) for p in list(xi) + list(bench)}
    except Exception:                               # noqa: BLE001
        s.pr = {}
    for p in bench:
        s.box[p["name"]] = _box_row(p, False)
    s.goals = 0
    s.carry = 0                                   # Phase 4c: first-leg goals (two-legged ties, aggregate)
    s.stats = {"shots": 0, "sot": 0, "xg": 0.0, "corners": 0, "fouls": 0, "yc": 0, "rc": 0, "poss_sum": 0.0,
               "poss_n": 0, "pens": 0, "og_for": 0}
    s.subs_left, s.windows_left = 5, 3
    s.sub_budget = 5                              # Phase 4d: planned changes this match (sim_match samples it)
    s.red = 0
    s.form = {p["name"]: math.exp(rng.gauss(0, 0.18)) * p.get("mood", 1.0) for p in xi + bench}   # form draw x mood
    # per-shot xG normalisation against the club's typical XI
    typ = typical or xi
    w_typ = sum(p["xg90"] for p in typ if p["pos"] != "G") / max(0.1, sum(p["sh90"] for p in typ if p["pos"] != "G"))
    s.xgps_k = (pp["X"] - PEN_RATE * PEN_XG) / max(0.5, pp["S"]) / max(0.02, w_typ)
    sh_typ = sum(p["sh90"] for p in typ if p["pos"] != "G")
    sh_now = sum(p["sh90"] for p in xi if p["pos"] != "G")
    s.base_w = (sh_now / max(0.5, sh_typ)) ** 0.5
    # rotation: share of the typical XI's minutes that is resting today
    names = {p["name"] for p in xi}
    tot_sh = sum(p["share"] for p in typ) or 1.0
    s.rot_f = min(1.0, sum(p["share"] for p in typ if p["name"] not in names) / tot_sh) if rotate else 0.0
    if s.rot_f:
        s.base_w *= 1 - ROT_EFFECT[0] * s.rot_f
        s.xgps_k *= 1 - ROT_EFFECT[1] * s.rot_f
    # MISMATCH boost (capped, dynamic): team index + this XI's front line vs the club's typical one
    s.mm_boost = 1.0
    s.mm_idx = 0.0
    if MISMATCH.get("on") and pp.get("mm") is not None:
        att = lambda L: sum(p["xg90"] for p in L if p["pos"] in ("F", "M"))
        fl = att(xi) / max(0.1, att(typ))
        idx = float(pp.get("mm") or 0.0) + MISMATCH["xi_w"] * math.log(max(0.5, min(1.5, fl)))
        s.mm_idx = idx
        boost = min(MISMATCH["cap"], math.exp(MISMATCH["k"] * max(0.0, idx - MISMATCH["t"])))
        s.mm_boost = boost
        s.base_w *= boost ** MISMATCH["shot_share"]
        s.xgps_k *= boost ** (1.0 - MISMATCH["shot_share"])
    allp = xi + bench
    s.pen_taker = max(allp, key=lambda p: (p["pen"], p["xg90"]))["name"] if allp else None
    s.plan = None
    s.rules = []
    s.fatigue0 = 0.0 if rest_days is None or rest_days > 3 else (0.03 if rest_days == 3 else 0.05)
    s.f0rest = s.fatigue0                         # fatigue 2026-10-18: team rest part, replaced per player when load is on
    s.fatigue0 += pp.get("wx_fatigue", 0.0) + pp.get("turf_fatigue", 0.0)
    if pp.get("wx_var"):
        z = rng.gauss(0, pp["wx_var"])
        s.xgps_k *= math.exp(z - pp["wx_var"] ** 2 / 2)
    # Phase 4b profiles: shot situations, takers, keeper
    tp = _team_prof(club)
    s.tprof = tp
    s.pprof = {p["name"]: _player_prof(club, p["name"]) for p in allp}
    sh = max(1.0, (tp.get("matches") or 0) * 12.0)
    sp = (tp.get("sp_sh_f") or 0) * (tp.get("matches") or 0) / sh if tp else None
    dfk = (tp.get("dfk_sh") or 0) / sh if tp else None
    s.sit_p = dict(LG_SIT)
    if tp and (tp.get("matches") or 0) >= 8:
        dfk_r = min(0.06, max(0.0, dfk or 0))
        spr = min(0.30, max(0.05, sp or 0.15))
        s.sit_p.update({"dfk": dfk_r, "corner": max(0.0, (spr - dfk_r)) * 0.65, "set": max(0.0, (spr - dfk_r)) * 0.35})
    pens = [n for n, _c in (tp.get("pen_takers") or [])]
    on_names = {p["name"] for p in allp}
    for n in pens:
        if n in on_names:
            s.pen_taker = n
            break
    s.dfk_taker = next((n for n, _c in (tp.get("dfk_takers") or []) if n in on_names), None)
    gk = next((p for p in xi if p["pos"] == "G"), None)
    s.gk_stop = 1.0
    if gk is not None:
        try:
            import sc_profiles as PR
            kp = PR.keeper(club["league"], gk["name"])
            if kp:
                s.gk_stop = min(1.12, max(0.9, kp["stop"]))
        except Exception:                               # noqa: BLE001
            pass
    s.opp_def = 1.0
    # formations 3-6: shape, tactics from the players on the pitch, manager style, modes, momentum
    s.form_cur = s.formation
    s.b5 = str(s.formation or "").startswith("5")
    try:
        s.tac = G.tactics(s)
    except Exception:                               # noqa: BLE001
        s.tac = {"head": 1.0, "fast": 1.0, "deep": 0}
    s.deep0 = s.tac["deep"]
    s.style = G.style(club) if MODES_ON else {}
    s.md = (0.0, 0.0)
    s.mom = {"conc": -99, "scored": -99}
    s.fx = {"head": 1.0, "fast": 0.0}
    s.done = set()
    # roles phase: role records, coach instructions (deltas), typical-XI role baseline, sweeper keeper
    s.rl, s.ins, s.rbase, s.reff, s.gk_sweep = {}, {}, None, None, 0.0
    if ROLES_ON:
        try:
            import sc_roles as R
            for p in allp + list(typ):
                if p["name"] not in s.rl:
                    s.rl[p["name"]] = R.player(p)
            for it in dl.get("instruct") or []:
                nm = next((p["name"] for p in allp if C.norm(p["name"]) == C.norm(it.get("player") or "")), None)
                if nm:
                    s.ins.setdefault(nm, {})[it["set"]] = 0.2 if it.get("dir") != "down" else -0.2
            import sc_formation as FM
            tslot = FM.assign_slots(typ, club.get("formation") or s.formation or FM.DEFAULT_FORMATION, None)
            s.rbase = G.role_vector([p for p in typ if p["pos"] != "G"], tslot, s.rl)
            gk = next((p for p in xi if p["pos"] == "G"), None)
            kr = s.rl.get(gk["name"]) if gk else None
            s.gk_sweep = ((kr or {}).get("attrs") or {}).get("sweeping", 50) - 50 if kr else 0.0
            _role_refresh(s)
        except Exception:                           # noqa: BLE001
            s.rbase = None
    if cf and s.slot:                              # a shape the squad can't really play costs a little (capped)
        try:
            fits = [FM.best_fit(p.get("roles") or {FM.DEFAULT_ROLE.get(p["pos"], "CM"): 1.0}, s.slot.get(p["name"], "CM"))
                    for p in xi if p["pos"] != "G"]
            avg = sum(fits) / max(1, len(fits))
            if avg < 0.8:
                s.xgps_k *= 1 - min(0.05, (0.8 - avg) * 0.25)
        except Exception:                           # noqa: BLE001
            pass
    RG.attach(s)
    return s


def _pick(rng, items, weights):
    tot = sum(weights)
    if tot <= 0:
        return items[int(rng.random() * len(items))] if items else None
    r = rng.random() * tot
    for it, w in zip(items, weights):
        r -= w
        if r <= 0:
            return it
    return items[-1]


# fatigue build 2026-10-18 (approved): flags set per sim_match from ctx (sc_fatigue switches)
FX = {"legs": False, "subs": False}
LEGS_SH = 0.8            # opponent shot rate x (1 + LEGS_SH * tired legs of my D/M)   (~+4% at 85')
LEGS_Q = 0.6             # opponent chance quality x (1 + LEGS_Q * ...)
LEGS_F = 1.0             # my fouls x (1 + LEGS_F * my outfield tired legs)
LEGS_OG = 2.0            # own goals / errors x (1 + LEGS_OG * ...)
SUB_FAT = 300            # sub choice: + SUB_FAT x (late fade + starting fatigue)


def _ik(p):
    """role intensity from running data (km/90 vs position, 0.85..1.2); 1.0 without it."""
    k = p.get("_ik")
    if k is None:
        try:
            import sc_fatigue as FT
            k = FT.intensity(p)
        except Exception:                           # noqa: BLE001
            k = 1.0
        p["_ik"] = k
    return k


def _late(s, p, minute):
    """late-game fade only (0 before 55' on the pitch) x stamina x role intensity."""
    row = s.box[p["name"]]
    played = minute - (row["on"] or 0)
    sk = G.stamina_k((s.rl or {}).get(p["name"])) if ROLES_ON else 1.0
    return 0.0018 * sk * _ik(p) * max(0.0, played - 55)


METER_FULL = 0.25        # fatigue meter 0-100: 100 = the engine floor (output -25%)


def meter(s, p, minute):
    """per-player fatigue meter 0-100 (2026-10-18): pre-match carry-over (load vs own norm, minus rest
    recovery) + in-match fill (minutes x stamina x role intensity). The fade / defending / press / foul effects
    are the same quantity, so the meter is what the engine uses, not a separate display number."""
    li = p.get("load_info")
    f0 = (s.fatigue0 - (s.f0rest or 0.0) + li["f0"]) if li else _f0(s, p)
    return int(min(100, round(100 * (f0 + _late(s, p, minute)) / METER_FULL)))


def _f0(s, p):
    ld = p.get("load")
    return (s.fatigue0 - (s.f0rest or 0.0) + ld["f0"]) if ld else s.fatigue0


def _legs(s, minute, poss=("D", "M")):
    xs = [_late(s, p, minute) + 0.5 * (_f0(s, p) - s.fatigue0 + (s.f0rest or 0.0)) for p in s.on if p["pos"] in poss]
    return sum(xs) / len(xs) if xs else 0.0


def _eff(s, p, minute):
    row = s.box[p["name"]]
    played = minute - (row["on"] or 0)
    sk = G.stamina_k((s.rl or {}).get(p["name"])) if ROLES_ON else 1.0      # roles phase: stamina -> late fade
    return max(0.75, 1.0 - 0.0018 * sk * max(0.0, played - 55) - _f0(s, p))


def _rule_mult(s, opp, minute):
    """In-game rules from the coach: list of {when, act}. Returns (shot mult, opp shot mult, quality mult)."""
    m_sh = m_op = m_q = 1.0
    diff = _d(s, opp)
    for r in s.rules:
        when, act, at = r.get("when"), r.get("act"), float(r.get("min", 0) or 0)
        hit = ((when == "trailing" and diff < 0) or (when == "leading" and diff > 0) or
               (when == "level" and diff == 0) or (when == "red_card" and s.red > 0) or
               (when == "opp_red" and opp.red > 0) or when == "always")
        if not hit or minute < at:
            continue
        if act in ("all_out", "low_block", "park_bus") and MODES_ON:
            continue                                     # formations 3-6: these force a game-state mode instead
        if act == "all_out":
            m_sh *= 1.18; m_op *= 1.12
        elif act == "push":
            m_sh *= 1.08; m_op *= 1.04
        elif act in ("low_block", "park_bus"):
            m_sh *= 0.80; m_op *= 0.93; m_q *= 0.95
        elif act == "keep_ball":
            m_sh *= 0.9; m_op *= 0.88
        elif act == "counter":
            m_sh *= 0.92; m_q *= 1.08; m_op *= 0.97
    return m_sh, m_op, m_q


LATE_RAMP = 0.22                        # formations 3-6: was 0.30 (modes now carry part of the late surge)
LATE_NORM = 1.0345
RED_PUSH = 1.40
# formations 3-6 (sc_gamestate): late-game modes replace the old fixed late increments
MODES_ON = True
TRAIL_BASE, LEAD_BASE = 1.10, 0.93      # whole-match game-state lean; the late build-up comes from the modes
TRAIL_CORNER = 1.06                     # trailing side's corner lean before the attack mode adds its share
AUTO_SHAPE = 0.05                       # per-minute chance of an automatic shape change at full intensity (80'+)
ROLES_ON = True                          # roles phase (sc_roles): role / attribute / instruction effects, capped
# cards calibration 2026-10-18 (approved by the owner): booked players get cautious, coach park/attack card effects are
# capped so a forced mode cannot stack with the late ramp, per-team soft cap on bookings, second yellows escalate less
BOOKED_FOUL_W = 0.45                    # a booked player's share of his team's fouls (was 0.6)
BOOKED_CARD = 0.45                      # a booked player's card chance per foul (was 0.8)
MODE_CARD_CAP = 1.25                    # max card multiplier from park/attack (forced park used to give 1.66)
TEAM_YC_SOFT = 3                        # team bookings beyond this are damped x TEAM_YC_DAMP each
TEAM_YC_DAMP = 0.80
SECOND_YC_REPEAT = 0.35                 # after one second-yellow dismissal a team's next one is this much rarer
RED_STRAIGHT_K = 0.57
COOLING_WBGT = 32.0          # FIFA heat protocol: cooling breaks (~3 min each half, added on) only at WBGT >= 32 C
COOLING_MIN = 3
HEAD_SHARE = 0.07            # share of in-match injuries that are suspected concussions
# competitions using IFAB additional permanent concussion substitutes (Protocol B: opponent gets one extra too).
# Override with settings.json "concussion_sub_leagues".
CONCUSSION_LEAGUES = {"epl", "mls", "ligue_1", "serie_a", "ucl", "uel", "uecl"}


def _concussion_on(league):
    try:
        import sc_common as _C
        lst = _C.settings().get("concussion_sub_leagues")
        return league in (set(lst) if lst is not None else CONCUSSION_LEAGUES)
    except Exception:                                    # noqa: BLE001
        return league in CONCUSSION_LEAGUES
CARD_NORM = 1.04                        # keeps total cards on target with the mode card effects


def _d(s, o):
    """Goal difference for game state: aggregate in a second leg (no away-goals rule)."""
    return (s.goals + s.carry) - (o.goals + o.carry)


def _state_mult(s, opp, minute, tune):
    diff = _d(s, opp)
    m = 1.0
    if diff < 0:
        m *= TRAIL_BASE + ((0.06 if minute > 60 else 0) + (0.08 if minute > 75 else 0) if not MODES_ON else 0)
    elif diff > 0:
        m *= LEAD_BASE - ((0.04 if minute > 75 else 0) if not MODES_ON else 0)
        # MISMATCH escalation: a far-superior side that leads keeps attacking a side that has opened up
        if getattr(s, "mm_boost", 1.0) > 1.0:
            m *= 1.0 + MISMATCH["lead_esc"] * (s.mm_boost - 1.0) / max(0.01, MISMATCH["cap"] - 1.0) * min(diff, 2)
    elif minute > 75:
        m *= 1.0 - tune["draw_pull"]
    # late-game surge: 2025-26 ESPN commentary (4 leagues) puts 26.2% of goals after 75' vs 21.9% in sim -> ramp 70'..90'
    # (divided by LATE_NORM so the 90-minute total is unchanged and the Phase 4 tunables still hold)
    m *= (1.0 + LATE_RAMP * min(1.0, max(0.0, (minute - 70) / 20.0))) / LATE_NORM
    # 10 v 11: real goal ratio 0.74 (10-man) / 1.70 (11-man) vs 0.72 / 1.18 in sim; 11-man push raised halfway (small sample)
    if s.red > opp.red:
        m *= 0.70
    elif opp.red > s.red:
        m *= RED_PUSH
    return m


def _do_sub(s, out_p, in_p, minute, events, why="tactical"):
    s.on = [in_p if p is out_p else p for p in s.on]
    if hasattr(s,'agents'):
        s.agents[out_p['name']].active = False
        s.agents[in_p['name']].active = True
    s.bench = [p for p in s.bench if p is not in_p]
    s.box[out_p["name"]]["off"] = minute
    s.box[in_p["name"]]["on"] = minute
    events.append({"min": minute, "t": "sub", "side": s.key, "off": out_p["name"], "on": in_p["name"], "why": why})
    if s.slot is not None:
        s.slot.pop(out_p["name"], None)
    _reshape(s, minute, events, why)


def _role_refresh(s):
    """roles phase: role effects of the players on the pitch vs the typical XI."""
    if not ROLES_ON or s.rbase is None:
        s.reff = None
        return
    cur = G.role_vector([p for p in s.on if p["pos"] != "G"], s.slot or {}, s.rl, s.ins)
    s.reff = G.role_effects(cur, s.rbase)
    # coach instructions: capped direct effects (shot share is handled per player in _shot)
    if s.ins:
        k = 1.0
        for nm, d in s.ins.items():
            if any(p["name"] == nm for p in s.on):
                k += G.INS_K["roam"] * d.get("roam", 0.0) + G.INS_K["creative"] * d.get("creative", 0.0)
        s.reff["q"] *= min(1 + G.INS_CAP, max(1 - G.INS_CAP, k))


def _realistic(smap, n_out):
    """Playable back line + attack from the slots: a back four (2 CB + 2 FB), a back three (3 CB, wing-backs or
    wide mids outside), or a back five (3 CB + 2 WB); 1-3 strikers. A lopsided 3 (2 CB + 1 FB, the 3-6-1 after a
    full-back went off for a midfielder) or no striker is not. Short-handed sides get one spare."""
    v = [x for x in smap.values() if x != "GK"]
    cb, fb, wb, st = v.count("CB"), v.count("FB"), v.count("WB"), v.count("ST")
    ok_back = (cb == 2 and fb == 2) or (cb == 3 and fb == 0) or (cb == 3 and wb == 2) or (cb == 4 and fb == 0 and wb == 0)
    if n_out < 10:
        ok_back = ok_back or ((cb + fb) in (3, 4) and cb >= 2)
    return ok_back and (1 <= st <= 3 or (n_out <= 8 and st == 0))


def _fix_line(s):
    """Refill the back line from the players on the pitch: most defensive non-backs drop into it until it has 4
    (or 3 + wing-backs in a back five), the rest keep their slots."""
    if not s.slot:
        return
    v = {p["name"]: s.slot.get(p["name"], "CM") for p in s.on if p["pos"] != "G"}
    back = [n for n, sl in v.items() if sl in ("CB", "FB") or (s.b5 and sl == "WB")]
    need = (5 if s.b5 else 4) - len(back)
    if need > 0:
        cand = sorted([p for p in s.on if p["pos"] != "G" and v[p["name"]] not in ("CB", "FB", "ST")],
                      key=lambda p: (p["pos"] != "D", v[p["name"]] not in ("WB", "DM"), p["xg90"]))
        for p in cand[:need]:
            s.slot[p["name"]] = "FB" if sum(1 for x in v.values() if x == "CB") >= 2 else "CB"
    elif need < 0:
        extra = sorted([p for p in s.on if v.get(p["name"]) in ("FB", "CB")], key=lambda p: (p["pos"] == "D", -p["xg90"]))
        for p in extra[:-need]:
            s.slot[p["name"]] = "DM"
    v = {p["name"]: s.slot.get(p["name"], "CM") for p in s.on if p["pos"] != "G"}
    if list(v.values()).count("ST") == 0:
        fw = sorted([p for p in s.on if p["pos"] != "G" and v[p["name"]] in ("AM", "W", "CM")], key=lambda p: -p["xg90"])
        if fw:
            s.slot[fw[0]["name"]] = "ST"


def _reshape(s, minute, events, why):
    """Recompute tactics and the shape label from the players on the pitch (subs / coach / auto)."""
    _role_refresh(s)
    if s.tac is None:
        return
    try:
        s.tac = G.tactics(s)
    except Exception:                               # noqa: BLE001
        return
    smap = {p["name"]: (s.slot or {}).get(p["name"], "CM") for p in s.on}
    new = G.label(smap, s.b5)
    if not _realistic(smap, len([p for p in s.on if p["pos"] != "G"])):
        # e.g. 3-6-1 after a full-back goes off for a midfielder: put the newcomer in the vacated back-line slot instead
        _fix_line(s)
        smap = {p["name"]: (s.slot or {}).get(p["name"], "CM") for p in s.on}
        new = G.label(smap, s.b5)
        if not _realistic(smap, len([p for p in s.on if p["pos"] != "G"])):
            return                                  # keep the named shape rather than show an unplayable one
    if G.label_key(new) == G.label_key(s.form_cur):
        return                                      # same back line and strikers: keep the named shape
    if new != s.form_cur:
        events.append({"min": minute, "t": "shape", "side": s.key, "from": s.form_cur, "to": new, "why": why})
        s.form_cur = new


def _rule_force(s, o, minute):
    """Coach rule that forces a mode right now: 'park' / 'attack' / None."""
    diff = _d(s, o)
    for r in s.rules:
        when, act, at = r.get("when"), r.get("act"), float(r.get("min", 0) or 0)
        hit = ((when == "trailing" and diff < 0) or (when == "leading" and diff > 0) or (when == "level" and diff == 0)
               or (when == "red_card" and s.red > 0) or (when == "opp_red" and o.red > 0) or when == "always")
        if hit and minute >= at:
            if act in ("park_bus", "low_block"):
                return "park"
            if act == "all_out":
                return "attack"
    return None


def _to_back_five(s, minute, events, why):
    if s.b5 or not s.slot:
        return False
    v = {p["name"]: s.slot.get(p["name"]) for p in s.on if p["pos"] != "G"}
    if list(v.values()).count("CB") < 3:
        cand = sorted([p for p in s.on if v.get(p["name"]) in ("DM", "CM", "W", "AM")],
                      key=lambda p: (v[p["name"]] not in ("DM",), p["pos"] != "D", p["xg90"]))
        if not cand:
            return False
        s.slot[cand[0]["name"]] = "CB"
    for n, sl in list(s.slot.items()):
        if sl == "FB" and n in v:
            s.slot[n] = "WB"
    s.b5 = True
    _reshape(s, minute, events, why)
    return True


def _two_up(s, minute, events, why):
    if not s.slot:
        return False
    on = [p for p in s.on if p["pos"] != "G"]
    if sum(1 for p in on if s.slot.get(p["name"]) == "ST") >= 2:
        return False
    cand = [p for p in on if s.slot.get(p["name"]) in ("AM", "W", "CM")]
    if not cand:
        return False
    s.slot[max(cand, key=lambda p: p["xg90"])["name"]] = "ST"
    if s.b5:
        s.b5 = False
        for n, sl in list(s.slot.items()):
            if sl == "WB":
                s.slot[n] = "FB"
    _reshape(s, minute, events, why)
    return True


def _tactical_sub(s, o, minute, kind, rng, events):
    """Coach-ordered sub: target man / pace / protect. Uses a window."""
    if s.subs_left <= 0 or not s.bench or s.windows_left <= 0:
        return False
    import sc_formation as FM
    pool = [b for b in s.bench if b["pos"] != "G"]
    if not pool:
        return False
    def prof(b):
        return s.pprof.get(b["name"]) or {}
    if kind == "sub_target":
        in_p = max(pool, key=lambda b: (b["pos"] == "F") + 2 * (prof(b).get("head_share") or 0.1))
        out_c, slot = ("AM", "W", "CM"), "ST"
    elif kind == "sub_pace":
        in_p = max(pool, key=lambda b: (b["pos"] == "F") + 8 * ((prof(b).get("mix") or {}).get("fast") or 0.04))
        out_c, slot = ("AM", "W", "CM"), "W"
    else:
        in_p = max(pool, key=lambda b: FM.best_fit(b.get("roles") or {FM.DEFAULT_ROLE.get(b["pos"], "CM"): 1.0}, "DM")
                   + (b["pos"] == "D") * 0.5)
        out_c, slot = ("W", "AM", "ST"), "DM"
    outs = [p for p in s.on if p["pos"] != "G" and (s.slot or {}).get(p["name"]) in out_c]
    if not outs:
        return False
    out_p = max(outs, key=lambda p: minute - (s.box[p["name"]]["on"] or 0) - 40 * p["share"] + rng.gauss(0, 5))
    if s.slot is not None:
        s.slot[in_p["name"]] = slot
    _do_sub(s, out_p, in_p, minute, events, kind.replace("sub_", ""))
    s.subs_left -= 1; s.sub_budget -= 1; s.windows_left -= 1
    return True


def _rule_once(s, o, minute, rng, events):
    """Shape / sub orders from coach rules - each fires once when its condition first holds."""
    diff = _d(s, o)
    for i, r in enumerate(s.rules):
        act = r.get("act")
        if i in s.done or act not in ("park_bus", "back_five", "two_up", "sub_target", "sub_pace", "sub_protect"):
            continue
        when, at = r.get("when"), float(r.get("min", 0) or 0)
        hit = ((when == "trailing" and diff < 0) or (when == "leading" and diff > 0) or (when == "level" and diff == 0)
               or (when == "red_card" and s.red > 0) or (when == "opp_red" and o.red > 0) or when == "always")
        if not hit or minute < at:
            continue
        s.done.add(i)
        if act in ("park_bus", "back_five"):
            _to_back_five(s, minute, events, "coach")
        elif act == "two_up":
            _two_up(s, minute, events, "coach")
        else:
            _tactical_sub(s, o, minute, act, rng, events)


def _mode_mult(s, o, m, start, end):
    """-> (shot-rate mult, per-shot quality mult) from modes, shapes, tactics and momentum."""
    P, A = s.md
    Po, Ao = o.md
    k = (1 + G.PARK["sh"] * P + G.ATTACK["sh"] * A) * (1 + G.PARK["opp_sh"] * Po)
    k *= G.form_mult(s.form_cur, "sh") * G.form_mult(o.form_cur, "opp_sh")
    k *= min(1.12, max(0.88, 1 - 0.04 * (s.tac["deep"] - s.deep0)))
    k *= min(1.10, max(0.90, 1 - 0.03 * (o.tac["deep"] - o.deep0)))
    q = (1 + G.PARK["q"] * P) * (1 + G.ATTACK["q"] * A) * (1 + G.PARK["opp_q"] * Po) * (1 + G.ATTACK["opp_q"] * Ao)
    q *= G.form_mult(s.form_cur, "q")
    if 0 <= m - s.mom["conc"] < G.MOM["min"]:
        k *= 1 + G.MOM["conc_sh"]; q *= 1 + G.MOM["conc_q"]
    if 0 <= m - s.mom["scored"] < G.MOM["min"]:
        q *= 1 + G.MOM["scorer_q"]
    if m > end and start == 46:
        k *= 1 - G.PARK["waste"] * max(P, Po)                  # time-wasting in stoppage time
    if o.reff:
        k *= o.reff["cover"] * o.reff["press"]                  # their reading of the game / press cut our chances
    if s.reff:
        q *= s.reff["q"]
    if o.gk_sweep:
        k *= 1 - G.SWEEP["line"] * o.gk_sweep                   # sweeper-keeper: their line can sit higher
    return k, q


def _sub_window(s, opp, minute, n, rng, events, force=None):
    if s.subs_left <= 0 or (s.windows_left <= 0 and force is None and minute < 200):
        return
    if force is None:
        n = min(n, max(0, s.sub_budget))
        if n <= 0:
            return
    used = 0
    diff = _d(s, opp)
    outfield = [p for p in s.on if p["pos"] != "G"]
    if force is not None:
        cands = [force]
    else:
        dead = abs(diff) >= 3
        def tired(p):
            row = s.box[p["name"]]
            played = minute - (row["on"] or 0)
            sc = played * (1.3 - 0.4 * p["share"]) + 25 * row["yc"]
            if FX["subs"]:
                sc += SUB_FAT * (_late(s, p, minute) + _f0(s, p))   # fatigue 2026-10-18: legs going -> off first
            if s.pp["dials"].get("rest") and C.norm(p["name"]) == C.norm(s.pp["dials"]["rest"]):
                sc += 80
            if p.get("min_mult", 1.0) < 1.0 and played >= 90 * p["min_mult"] - 8:
                sc += 45                                # status player (doubtful / questionable): planned early exit
            if row["on"] and row["on"] > 0:
                sc -= 60                                # a sub is not subbed again (bar injury)
            if p["share"] >= STAR_SHARE and not row["yc"]:
                if minute < 70 and not dead:
                    sc -= 45                            # Phase 4d: stars stay on unless dead game / yellow / injury
                elif minute >= 75 and diff >= 2:
                    sc += 15                            # rested late when the game is won
            return sc + rng.gauss(0, 8)
        cands = sorted(outfield, key=tired, reverse=True)
    for out_p in cands:
        if used >= n or s.subs_left <= 0 or not s.bench:
            break
        want = out_p["pos"]
        slot = (s.slot or {}).get(out_p["name"])
        if force is None and minute >= 65:
            cur = [(s.slot or {}).get(p["name"]) for p in s.on]
            if diff < 0 and want == "D":
                want = "F"
                back_n = cur.count("CB") + cur.count("FB") + (cur.count("WB") if s.b5 else 0)
                if back_n < 4:
                    want = "D"                          # a back three keeps its three (like for like)
                else:
                    slot = "ST" if slot == "CB" else "W" if slot in ("FB", "WB") else slot
            elif diff > 0 and want == "F":
                want = "M" if rng.random() < 0.5 else "D"
                if MODES_ON and s.md[0] >= 0.8 and not s.b5 and slot in ("ST", "W", "AM"):
                    want = "D"                          # parking: a centre-back on, full-backs become wing-backs
                if slot == "ST" and cur.count("ST") <= 1:
                    want = "F"                          # the last striker is replaced like for like
                elif slot in ("ST", "W", "AM"):
                    slot = "DM" if want == "M" else "CB"
                    if slot == "CB" and (s.b5 or cur.count("CB") >= 3):
                        slot, want = "DM", "M"          # never more than a back five
            elif diff < 0 and MODES_ON and s.b5 and slot in ("CB", "WB", "DM"):
                want = "F"; slot = "ST"
        if out_p["pos"] == "G":
            pool = [b for b in s.bench if b["pos"] == "G"]
            if not pool:
                continue
            in_p = max(pool, key=lambda b: b["share"] + rng.gauss(0, 0.05))
        elif slot and s.slot is not None:
            # formations step 2: fill the slot - minutes share plus fit for the role (like-for-like by fine role)
            import sc_formation as FM
            pool = [b for b in s.bench if b["pos"] != "G"]
            if not pool:
                continue
            in_p = max(pool, key=lambda b: b["share"] - FM.FIT_PENALTY * (1 - FM.best_fit(b.get("roles") or {FM.DEFAULT_ROLE.get(b["pos"], "CM"): 1.0}, slot))
                       + (0.25 if b["pos"] == want else 0.0) + rng.gauss(0, 0.05))
        else:
            pool = [b for b in s.bench if b["pos"] == want and b["pos"] != "G"] or \
                   [b for b in s.bench if b["pos"] != "G"]
            if not pool:
                continue
            in_p = max(pool, key=lambda b: b["share"] + rng.gauss(0, 0.05))
        if s.slot is not None and slot:
            s.slot[in_p["name"]] = slot
        _do_sub(s, out_p, in_p, minute, events, "injury" if force is not None else "tactical")
        if MODES_ON and s.slot and not s.b5 and list((s.slot.get(p["name"]) for p in s.on)).count("CB") >= 3 and s.md[0] >= 0.8:
            _to_back_five(s, minute, events, "protect")
        s.subs_left -= 1
        s.sub_budget -= 1
        used += 1
    if used and minute < 200 and not (45.0 <= minute <= 46.0):
        s.windows_left -= 1


def sim_match(H, A, lm, tune, rng=None, knockout=False, lineups=None, rest=None, ctx=None, typical=None,
              rules=None, want_events=True):
    """H/A: (club, side params). Returns a result dict."""
    rng = rng or random.Random()
    lineups, rest, rules, typical = lineups or {}, rest or {}, rules or {}, typical or {}
    rot = (ctx or {}).get("rotation") or {}
    single = bool((ctx or {}).get("single"))
    FX["legs"] = bool((ctx or {}).get("fat_legs")); FX["subs"] = bool((ctx or {}).get("fat_subs"))
    hs = make_side("home", H[0], H[1], rng, lineups.get("home"), rest.get("home"), typical.get("home"), rot.get("home", 0.0))
    as_ = make_side("away", A[0], A[1], rng, lineups.get("away"), rest.get("away"), typical.get("away"), rot.get("away", 0.0))
    hs.rules, as_.rules = list(rules.get("home") or []), list(rules.get("away") or [])
    agg = (ctx or {}).get("first_leg") or {}
    hs.carry, as_.carry = int(agg.get("home", 0) or 0), int(agg.get("away", 0) or 0)
    sides = (hs, as_)
    opp = {hs: as_, as_: hs}
    events = []
    lg = lm["lg"]
    shift = {s: int(s.pp["dials"]["sub_shift"]) for s in sides}
    try:                                                 # manager sub habits (first-sub minute vs league)
        import sc_profiles as PR
        lmn = PR.league_means(H[0]["league"])
        for s in sides:
            fs = (s.tprof or {}).get("first_sub")
            if fs and lmn.get("first_sub"):
                shift[s] += int(round(max(-8.0, min(8.0, (fs - lmn["first_sub"]) * 0.7))))
    except Exception:                                    # noqa: BLE001
        pass
    # Phase 4d: realistic plan. Total changes from the manager's subs/match (ESPN commentary), windows at
    # 55+ (half-time changes only via the half-time rule), each window after the previous; coach sub_shift
    # moves the plan by at most +-8 minutes in total.
    try:
        import sc_profiles as PR
        spm_lg = (PR.league_means(H[0]["league"]) or {}).get("subs_pm") or 4.4
    except Exception:                                    # noqa: BLE001
        spm_lg = 4.4
    plan, counts_s = {}, {}
    for s in sides:
        sh = max(-8, min(8, shift[s]))
        spm = (s.tprof or {}).get("subs_pm") or spm_lg
        s.sub_budget = max(2, min(5, int(round(rng.gauss(spm + 0.35, 0.8)))))
        w1 = max(55, int(rng.gauss(WINDOWS[0][0] + sh, WINDOWS[0][1])))
        w2 = max(w1 + 5, int(rng.gauss(WINDOWS[1][0] + 0.7 * sh, WINDOWS[1][1])))
        w3 = min(93, max(w2 + 4, int(rng.gauss(WINDOWS[2][0] + 0.4 * sh, WINDOWS[2][1]))))
        plan[s] = [w1, w2, w3]
        counts_s[s] = (1 + (rng.random() < 0.40), 1 + (rng.random() < 0.55), 2)
    st1 = int(round((2 + _poisson(rng, 1.8)) * tune["stoppage"]))
    cool = max(float(hs.pp.get("wbgt") or 0), float(as_.pp.get("wbgt") or 0)) >= COOLING_WBGT
    if cool:
        st1 += COOLING_MIN
        events.append({"min": 30, "disp": "30'", "t": "cooling_break", "side": None, "why": f"WBGT {hs.pp.get('wbgt')} C"})
    periods = [(1, 45, st1), (46, 90, None)]
    if knockout:
        periods += [(91, 105, 1), (106, 120, None)]
    minute_played = 0
    ht_score = None
    reg_snap = None                                  # 2026-10-28: regulation (90'+stoppage) snapshot when ET is played
    for pi, (start, end, st) in enumerate(periods):
        if start == 91:
            if _d(hs, as_) != 0:
                break
            reg_snap = snapshot_regulation(hs, as_, sides, minute_played)
            for s in sides:
                s.subs_left += 1; s.windows_left += 1
        if st is None:
            st = int(round((4 + _poisson(rng, 2.3) + 0.4 * len([e for e in events if e["t"] in ("goal", "sub", "red") and e["min"] > start])) * tune["stoppage"])) if start == 46 else 2
            if cool and start == 46:
                st += COOLING_MIN
                events.append({"min": 75, "disp": "75'", "t": "cooling_break", "side": None, "why": "heat"})
        if start == 46:
            ht_score = (hs.goals, as_.goals)
        if start == 46:                              # half-time: free changes (no window used)
            for s in sides:
                d = _d(s, opp[s])
                pr = 0.14 if d == 0 else 0.30 if d == -1 else 0.50 if d <= -2 else 0.10
                if any(s.box[p["name"]]["yc"] and p["pos"] in ("D", "M") for p in s.on):
                    pr += 0.12
                if s.pp["dials"].get("sub_shift", 0) <= -8:
                    pr += 0.08                          # coach wants early changes
                if rng.random() < pr:
                    k = 1 + (rng.random() < (0.45 if d <= -2 else 0.18)) + (d <= -2 and rng.random() < 0.15)
                    _sub_window(s, opp[s], 45.5, k, rng, events)
        last = end + st
        m = start - 1
        while m < last:
            m += 1
            mm = m if m <= end else end + (m - end) / 100.0   # 45+2 stored as 45.02
            disp = f"{end}+{m - end}'" if m > end else f"{m}'"
            et_mult = 0.88 if start >= 91 else 1.0
            g0 = {s: s.goals for s in sides}
            for ss in sides:
                RG.observe_and_decide(ss,opp[ss],m,mm,rng,events,sys.modules[__name__],enabled=bool(rules),disabled_calls=(ctx or {}).get("disabled_realgame_calls"))
            if MODES_ON:
                for s in sides:
                    o = opp[s]
                    stk = G.stakes(ctx, s.key)
                    bp, ba = s.style.get("park", 1.0), s.style.get("attack", 1.0)
                    lean = s.pp["dials"].get("mode")
                    if lean == "park":
                        bp *= 1.3; ba *= 0.8
                    elif lean == "attack":
                        ba *= 1.3; bp *= 0.75
                    s.md = G.modes(_d(s, o), m, bp * stk, ba * stk, _rule_force(s, o, m))
                    if s.rules:
                        _rule_once(s, o, mm, rng, events)
                    if m >= 80 and start == 46:              # automatic shape changes at the death
                        if s.md[0] >= 1.0 and not s.b5 and rng.random() < AUTO_SHAPE:
                            _to_back_five(s, mm, events, "auto")
                        elif s.md[1] >= 1.0 and rng.random() < AUTO_SHAPE:
                            _two_up(s, mm, events, "auto")
                if m == end and start == 46 and max(x.md[0] for x in sides) >= 0.8 and rng.random() < 0.5:
                    last += 1                                # time-wasting adds a minute
            for s in sides:
                o = opp[s]
                for wi, wm in enumerate(plan[s]):
                    if m == wm and start < 91:
                        _sub_window(s, o, m if m <= end else end + (m - end) / 100.0, counts_s[s][wi], rng, events)
                if start >= 91 and m == 100 and _d(s, o) <= 0:
                    _sub_window(s, o, m, 1, rng, events)
                pp = s.pp
                rm_s, rm_o_self, rm_q = _rule_mult(s, o, m)
                _r, rm_o, _q = _rule_mult(o, s, m)
                eff = sum(_eff(s, p, m) for p in s.on if p["pos"] != "G") / max(1, len([p for p in s.on if p["pos"] != "G"]))
                lam = (pp["S"] / PLAY_MIN) * _state_mult(s, o, m, tune) * rm_s * rm_o * eff * s.base_w * et_mult \
                    * (1 + ROT_EFFECT[2] * o.rot_f)
                o_legs = _legs(o, m) if FX["legs"] else 0.0          # fatigue: their tired D/M concede more and better chances
                s_legs = _legs(s, m, ("D", "M", "F")) if FX["legs"] else 0.0
                if o_legs:
                    lam *= 1 + LEGS_SH * o_legs; rm_q *= 1 + LEGS_Q * o_legs
                if MODES_ON:
                    k_m, q_m = _mode_mult(s, o, m, start, end)
                    lam *= k_m; rm_q *= q_m
                    P, A = s.md
                    s.fx = {"head": (1 + G.ATTACK["head"] * A) * (1 + G.PARK["opp_head"] * o.md[0]) * G.form_mult(s.form_cur, "head")
                            * G.form_mult(o.form_cur, "opp_head") * s.tac["head"],
                            "fast": G.ATTACK["opp_fast"] * o.md[1] + 0.05 * (s.tac["fast"] - 1)
                            + (0.05 * ((s.reff["fast"] if s.reff else 1.0) * (o.reff["exposed"] if o.reff else 1.0) - 1) if ROLES_ON else 0.0)}
                    if s.reff:
                        s.fx["head"] *= s.reff["head"]
                else:
                    P = A = 0.0
                # possession tally
                ps = pp["poss"] - o.pp["poss"]
                pos_h = 50 + ps / 2 + (1.0 if s.key == "home" else -1.0) + (4 if _d(s, o) < 0 else -3 if _d(s, o) > 0 else 0) \
                    + 3 * pp["dials"]["press"] - 8 * s.red + 8 * o.red
                s.stats["poss_sum"] += pos_h; s.stats["poss_n"] += 1
                # shots (open play)
                if rng.random() < lam:
                    _shot(s, o, m, disp, rng, lg, tune, rm_q, events)
                # penalty
                if rng.random() < (PEN_RATE / PLAY_MIN) * (pp["X"] / max(0.4, lg["xg_team"])) ** 0.5 * et_mult * pp.get("pen_mult", 1.0):
                    _penalty(s, o, m, disp, rng, lg, tune, events)
                # own goal (credited to s)
                if rng.random() < OG_RATE / PLAY_MIN * (1 + LEGS_OG * o_legs):
                    dfs = [p for p in o.on if p["pos"] in ("D", "M")]
                    if dfs:
                        p = dfs[int(rng.random() * len(dfs))]
                        o.box[p["name"]]["og"] += 1
                        s.goals += 1; _credit_pm(s, o); s.stats["og_for"] += 1
                        events.append({"min": mm, "disp": disp, "t": "goal", "side": s.key, "player": p["name"], "og": True})
                # corners
                c_m = (1 + G.ATTACK["corner"] * A) * (1 + G.PARK["opp_corner"] * o.md[0]) * G.form_mult(s.form_cur, "corner") \
                    if MODES_ON else 1.0
                if rng.random() < (pp["C"] / PLAY_MIN) * ((TRAIL_CORNER if MODES_ON else 1.15) if _d(s, o) < 0 else 1.0) * c_m \
                        * (0.75 if s.red > o.red else 1.0):
                    s.stats["corners"] += 1
                    if MODES_ON and m > end and start == 46 and _d(s, o) == -1 and A >= 0.8:
                        _keeper_up(s, o, m, mm, disp, rng, lg, tune, events)
                # fouls / cards
                if rng.random() < (pp["F"] / PLAY_MIN) * (1 + G.PARK["fouls"] * P + G.ATTACK["fouls"] * A) \
                        * ((1 + LEGS_F * s_legs) * (pp.get("late_press", 1.0) if m > 60 else 1.0) if FX["legs"] else 1.0):
                    s.stats["fouls"] += 1
                    outf = [p for p in s.on if p["pos"] != "G"]
                    if outf:
                        # props: the fouler by his real fouls/90; card chance by his cards-per-foul, normalised over
                        # the players on the pitch so the team's yellow rate is unchanged
                        fcw = [((s.pr.get(p["name"]) or {}).get("fc", 1.1) + 0.05) ** FOUL_CONC * (BOOKED_FOUL_W if s.box[p["name"]]["yc"] else 1.0) for p in outf]
                        cr = [(p["yc90"] + 0.03) / ((s.pr.get(p["name"]) or {}).get("fc", 1.1) + 0.3) for p in outf]
                        mean_cr = sum(w_ * c_ for w_, c_ in zip(fcw, cr)) / max(1e-9, sum(fcw))
                        fi = _pick_i(rng, fcw)
                        f = outf[fi]
                        s.box[f["name"]]["fc"] += 1
                        vic = [q for q in o.on if q["pos"] != "G"]
                        if vic:
                            v_ = _pick(rng, vic, [((o.pr.get(q["name"]) or {}).get("fd", 1.1) + 0.05) ** FD_CONC for q in vic])
                            o.box[v_["name"]]["fd"] += 1
                        late = 0.7 + 0.6 * min(1.0, m / 90.0)
                        if rng.random() < pp["ycpf"] * late * (BOOKED_CARD * (SECOND_YC_REPEAT if s.stats.get("y2", 0) else 1.0) if s.box[f["name"]]["yc"] else 1.0) \
                                * (cr[fi] / mean_cr if mean_cr > 0 else 1.0) \
                                * min(MODE_CARD_CAP, 1 + G.PARK["cards"] * P + G.ATTACK["cards"] * A) \
                                * (TEAM_YC_DAMP ** max(0, s.stats["yc"] - TEAM_YC_SOFT + 1)) / CARD_NORM:
                            row = s.box[f["name"]]
                            row["yc"] += 1; s.stats["yc"] += 1
                            if row["yc"] >= 2:
                                s.stats["y2"] = s.stats.get("y2", 0) + 1
                                _send_off(s, f, mm, disp, events, "second yellow")
                            elif want_events:
                                events.append({"min": mm, "disp": disp, "t": "yellow", "side": s.key, "player": f["name"]})
                if rng.random() < pp["rc"] / PLAY_MIN * (0.5 ** s.red):
                    outf = [p for p in s.on if p["pos"] != "G"]
                    if outf:
                        f = _pick(rng, outf, [p["rc90"] + 0.004 for p in outf])
                        _send_off(s, f, mm, disp, events, "straight red")
                # injuries (box build 2026-10-18): per-player hazard from sc_injury (per 90 on the pitch); the single
                # coached game halves it and caps each player so a star's exit stays rare
                hz = [_inj_h(p, single) for p in s.on]
                if rng.random() < sum(hz) / 90.0:
                    hurt = s.on[_pick_i(rng, hz)]
                    s.box[hurt["name"]]["inj"] = 1
                    if want_events:
                        events.append({"min": mm, "disp": disp, "t": "injury", "side": s.key, "player": hurt["name"]})
                    head = rng.random() < HEAD_SHARE and not s.stats.get("conc_sub") and (_concussion_on(str((ctx or {}).get("comp_label") or "").lower()) or _concussion_on(H[0]["league"]))
                    if head and s.bench:
                        s.stats["conc_sub"] = 1
                        s.subs_left += 1; s.windows_left += 1   # concussion sub: not counted (sub or window)
                        o.subs_left += 1                        # Protocol B: opponent gets one extra sub
                        if want_events:
                            events[-1]["kind"] = "concussion"
                        _sub_window(s, o, m, 1, rng, events, force=hurt)
                    elif s.subs_left > 0 and s.bench and s.windows_left > 0:
                        _sub_window(s, o, m, 1, rng, events, force=hurt)
                    elif hurt in s.on and hurt["pos"] != "G":
                        s.on = [q for q in s.on if q is not hurt]      # no sub left: he goes off, no replacement
                        s.box[hurt["name"]]["off"] = mm
                        if want_events:
                            events.append({"min": mm, "disp": disp, "t": "down_to_10", "side": s.key, "player": hurt["name"]})
            for s in sides:
                if s.goals > g0[s]:
                    s.mom["scored"] = m; opp[s].mom["conc"] = m
            minute_played = m
    # minutes
    end_min = 120 if minute_played > 100 else 90
    for s in sides:
        for row in s.box.values():
            if row["on"] is None:
                continue
            on = float(row["on"]); off = float(row["off"]) if row["off"] is not None else float(end_min)
            row["min"] = max(0.0, min(end_min, off) - on)
    anc_ok = None
    league_name = lg.get("league") or H[0]["league"]
    for s in sides:
        try:
            _props_after(s, opp[s], rng, league_name, end_min)
        except Exception:                            # noqa: BLE001
            pass
    if reg_snap:
        try:
            for s in sides:
                o = opp[s]
                _props_after(s, o, rng, league_name, reg_snap["end_min"],
                             boxes=reg_snap["boxes"][s.key],
                             own_stats=reg_snap["stats"][s.key],
                             opp_stats=reg_snap["stats"][o.key])
            anc_ok = True
        except Exception:                            # noqa: BLE001
            anc_ok = False
            for boxes in (reg_snap.get("boxes") or {}).values():
                for row in boxes.values():
                    for k in ("tkl", "int", "offs"):
                        row.pop(k, None)
    if want_events:                                  # fatigue meter at each player's exit (cards / packets)
        for s in sides:
            for p in list(s.xi) + list(s.bench):
                row = s.box.get(p["name"])
                if row and row.get("on") is not None:
                    try:
                        ex = float(row["off"]) if row.get("off") is not None else float(end_min)
                        row["fat"] = meter(s, p, ex)
                    except Exception:                # noqa: BLE001
                        pass
    res = {"decision_log": hs.audit+as_.audit, "policy_version": RG.VERSION,
           "profile_completeness": {ss.key:[a.evidence() for a in ss.agents.values()] for ss in sides},
           "home": _side_out(hs), "away": _side_out(as_), "events": events if want_events else [],
           "ht": list(ht_score) if ht_score else None,
           "glog": [{k: e.get(k) for k in ("min", "side", "player", "assist", "kind", "loc", "og", "pen", "sit", "body")}
                    for e in events if e.get("t") == "goal"],
           "et": minute_played > 100, "pens": None, "stoppage": [st1]}
    if reg_snap:                                     # Kalshi game/total/props settle on regulation, not ET
        res["reg"] = reg_snap["score"]
        res["reg_stats"] = reg_snap["stats"]
        res["reg_boxes"] = reg_snap["boxes"]
        res["reg_end_min"] = reg_snap["end_min"]
        res["box_scope_full"] = "includes_extra_time"
        res["ancillary_settlement_scope"] = "regulation" if anc_ok else "unavailable_et_exclude_from_regulation"
    if knockout and _d(hs, as_) == 0:
        res["pens"] = _shootout(hs, as_, rng)
    hg, ag = hs.goals, as_.goals
    if hs.carry or as_.carry:
        res["agg"] = {"home": hg + hs.carry, "away": ag + as_.carry}
    if res["pens"]:
        res["winner"] = "home" if res["pens"]["home"] > res["pens"]["away"] else "away"
    elif knockout and (hs.carry or as_.carry):
        res["winner"] = "home" if _d(hs, as_) > 0 else "away"
    else:
        res["winner"] = "home" if hg > ag else "away" if ag > hg else "draw"
    return res


def _poisson(rng, lam):
    L, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= L:
            return k
        k += 1


def _sit_draw(s, rng):
    r = rng.random()
    for k_, v in s.sit_p.items():
        r -= v
        if r <= 0:
            return k_
    return "open"


def _shot(s, o, m, disp, rng, lg, tune, rm_q, events):
    outf = [p for p in s.on if p["pos"] != "G"]
    if not outf:
        return
    feat = s.pp["dials"].get("feature")
    sit = _sit_draw(s, rng)
    fe = (s.fx or {}).get("fast", 0.0)
    if fe > 0 and sit == "open" and rng.random() < fe:
        sit = "fast"                                     # counters into the space a chasing side leaves
    elif fe < 0 and sit == "fast" and rng.random() < min(1.0, -fe / 0.05):
        sit = "open"
    p = None
    if sit == "dfk" and s.dfk_taker and any(q["name"] == s.dfk_taker for q in outf) and rng.random() < 0.8:
        p = next(q for q in outf if q["name"] == s.dfk_taker)
    if p is None:
        def w_of(q):
            base = q["sh90"] * s.form[q["name"]] * _eff(s, q, m) * (1.25 if feat and C.norm(feat) == C.norm(q["name"]) else 1.0)
            pr = s.pprof.get(q["name"]) or {}
            if sit in ("corner", "set"):                     # header threats on dead balls
                hs = pr.get("head_share")
                base *= 0.6 + 2.5 * (hs if hs is not None else (0.35 if q["pos"] == "D" else 0.15))
            elif sit == "fast":
                base *= 1.3 if q["pos"] == "F" else 1.0
            if ROLES_ON and s.rl:
                r_ = s.rl.get(q["name"])
                if r_:
                    if sit == "fast":
                        base *= (G._rv(r_, "pace") / 60.0)                 # pace: counters run through the quick men
                    elif sit in ("corner", "set"):
                        base *= (G._rv(r_, "aerial") / 55.0) ** 0.5
                d_ = (s.ins.get(q["name"]) or {})
                if d_:
                    base *= 1 + G.INS_K["get_forward"] * d_.get("get_forward", 0.0) * 0.5 + G.INS_K["attack_box"] * d_.get("attack_box", 0.0) * (0.5 if sit in ("corner", "set") else 0.2)
            return s.agents[q["name"]].shot_weight(base)
        p = _pick(rng, outf, [w_of(q) for q in outf])
    pr = s.pprof.get(p["name"]) or {}
    # expected situation multiplier for normalisation (team mean xG per shot stays as fitted)
    norm = sum(SIT_XG.get(k_, 1.0) * v for k_, v in s.sit_p.items()) + SIT_XG["open"] * max(0.0, 1 - sum(s.sit_p.values()))
    base = _xgps(p) * s.xgps_k * rm_q * SIT_XG.get(sit, 1.0) / max(0.5, norm)
    if ROLES_ON and sit == "fast" and o.gk_sweep:
        base *= 1 - G.SWEEP["fast_q"] * o.gk_sweep              # sweeper-keeper claims the through ball
    xg = min(0.92, max(XG_FLOOR, base * rng.gammavariate(XG_SHAPE, 1 / XG_SHAPE)))
    if ROLES_ON and sit == "fast" and o.gk_sweep > 0 and rng.random() < G.SWEEP["lob"] * o.gk_sweep:
        xg = max(xg, 0.45)                                      # ...and now and then gets caught out / lobbed
    # body: header / strong / weak foot
    hs = pr.get("head_share")
    p_head = (hs if hs is not None else 0.12) * (2.2 if sit in ("corner", "set") else 0.8) * (s.fx or {}).get("head", 1.0)
    body = "H" if (sit != "dfk" and rng.random() < min(0.75, p_head)) else "F"
    weak_mult = 1.0
    if body == "F":
        ws = pr.get("weak_share")
        if ws is not None:
            one_footed = max(0.0, 0.35 - ws) / 0.35            # 0 = two-footed, 1 = never uses the weak foot
            d_q = max(0.0, 1.0 - float((o.club.get("rating") or {}).get("def_xg", 1.0) or 1.0))   # good defence > 0
            p_weak = min(0.45, ws + 0.25 * d_q * one_footed)      # good defenders show him onto the weak side
            if rng.random() < p_weak:
                body = "W"
                weak_mult = 1.0 - 0.10 * one_footed
    conv = (lg["goals_per_xg"] * tune["goal_scale"] * math.sqrt(p["finish"]) * math.sqrt(s.pp["finish"]) * math.sqrt(o.pp["keep"])
            * p.get("mood", 1.0) * weak_mult / math.sqrt(o.gk_stop))
    gp = min(0.95, xg * conv)
    psot = min(0.95, max(gp + 0.02, p["sot"] * tune["sot_scale"] * (0.85 + 0.5 * min(1.0, xg / 0.25))))
    row = s.box[p["name"]]
    row["sh"] += 1; row["xg"] += xg
    s.stats["shots"] += 1; s.stats["xg"] += xg
    s.stats.setdefault("sit", {}); s.stats["sit"][sit] = s.stats["sit"].get(sit, 0) + 1
    passer = None
    if sit != "dfk" and rng.random() < 0.72:
        mates = [q for q in s.on if q is not p]
        if mates:
            if sit == "corner":
                ct = [n for n, _c in (s.tprof.get("corner_takers") or [])]
                cand = [q for q in mates if q["name"] in ct]
                passer = cand[0] if cand and rng.random() < 0.8 else _pick(rng, mates, [q["kp90"] + 0.03 for q in mates])
            else:
                passer = _pick(rng, mates, [q["kp90"] + 0.03 for q in mates])
            s.box[passer["name"]]["kp"] += 1
    if rng.random() < psot:
        row["sot"] += 1; s.stats["sot"] += 1
        if rng.random() >= gp / psot:
            _save(o)
        else:
            row["g"] += 1; s.goals += 1; _credit_pm(s, o)
            ast = None
            if passer is not None and rng.random() < 0.95:
                s.box[passer["name"]]["a"] += 1; ast = passer["name"]
            kind = "header" if body == "H" else "DFK" if sit == "dfk" else ("corner" if sit == "corner" else None)
            loc = "out" if sit == "dfk" or (body != "H" and sit not in ("corner",) and rng.random() < _p_out(xg, s.club.get("league") or "")) else "box"
            events.append({"min": m, "disp": disp, "t": "goal", "side": s.key, "player": p["name"], "assist": ast, "loc": loc,
                           "xg": round(xg, 2), "sit": sit, "body": body, "kind": kind,
                           "assist_type": ("set piece" if sit in ("corner", "set") else "cross" if body == "H" else None) if ast else None})


def _keeper_up(s, o, m, mm, disp, rng, lg, tune, events):
    """Trailing by one in stoppage time: the keeper goes up for the corner (header chance; empty net behind)."""
    gk = next((p for p in s.on if p["pos"] == "G"), None)
    if gk is None or rng.random() >= G.GK_UP["p"]:
        return
    events.append({"min": mm, "disp": disp, "t": "gk_up", "side": s.key, "player": gk["name"]})
    row = s.box[gk["name"]]
    xg = G.GK_UP["xg"]
    row["sh"] += 1; row["xg"] += xg; s.stats["shots"] += 1; s.stats["xg"] += xg
    if rng.random() < xg:
        row["g"] += 1; row["sot"] += 1; s.stats["sot"] += 1; s.goals += 1; _credit_pm(s, o)
        events.append({"min": mm, "disp": disp, "t": "goal", "side": s.key, "player": gk["name"], "xg": xg,
                       "sit": "corner", "body": "H", "kind": "header"})
        return
    if rng.random() < G.GK_UP["empty_net"]:
        outf = [p for p in o.on if p["pos"] != "G"]
        if outf:
            p = max(outf, key=lambda q: q["xg90"] + rng.random() * 0.2)
            r2 = o.box[p["name"]]
            r2["sh"] += 1; r2["xg"] += G.GK_UP["empty_xg"]; o.stats["shots"] += 1; o.stats["xg"] += G.GK_UP["empty_xg"]
            if rng.random() < G.GK_UP["empty_xg"]:
                r2["g"] += 1; r2["sot"] += 1; o.stats["sot"] += 1; o.goals += 1; _credit_pm(o, s)
                events.append({"min": mm, "disp": disp, "t": "goal", "side": o.key, "player": p["name"],
                               "xg": G.GK_UP["empty_xg"], "sit": "fast", "body": "F", "kind": "empty net"})


def _credit_pm(s,o):
    for p in s.on:
        s.box[p['name']]['pm'] = s.box[p['name']].get('pm',0)+1
    for p in o.on:
        o.box[p['name']]['pm'] = o.box[p['name']].get('pm',0)-1


def _penalty(s, o, m, disp, rng, lg, tune, events):
    names = {p["name"]: p for p in s.on}
    tk = names.get(s.pen_taker) or max([p for p in s.on if p["pos"] != "G"] or s.on, key=lambda p: p["xg90"])
    row = s.box[tk["name"]]
    row["sh"] += 1; row["xg"] += PEN_XG
    s.stats["shots"] += 1; s.stats["xg"] += PEN_XG; s.stats["pens"] += 1
    if rng.random() < 0.86:
        row["sot"] += 1; s.stats["sot"] += 1
        if rng.random() < (PEN_XG * tune["goal_scale"] ** 0.5 * math.sqrt(tk["finish"]) / o.gk_stop ** 0.25) / 0.86:
            row["g"] += 1; s.goals += 1; _credit_pm(s, o)
            events.append({"min": m, "disp": disp, "t": "goal", "side": s.key, "player": tk["name"], "pen": True, "xg": PEN_XG, "kind": "P", "loc": "box"})
            return
        _save(o)
    events.append({"min": m, "disp": disp, "t": "pen_miss", "side": s.key, "player": tk["name"]})


def _send_off(s, p, mm, disp, events, why):
    if p not in s.on:
        return
    s.box[p["name"]]["rc"] += 1
    s.box[p["name"]]["off"] = mm
    s.stats["rc"] += 1
    s.on = [q for q in s.on if q is not p]
    s.red += 1
    events.append({"min": mm, "disp": disp, "t": "red", "side": s.key, "player": p["name"], "why": why})


def _shootout(hs, as_, rng):
    score = {"home": 0, "away": 0}
    takers = {}
    for s in (hs, as_):
        takers[s.key] = sorted([p for p in s.on if p["pos"] != "G"], key=lambda p: -(p["xg90"] + p["pen"] * 0.05)) or s.on
    log = []
    for rnd in range(30):
        for s in (hs, as_):
            t = takers[s.key][rnd % len(takers[s.key])]
            ok = rng.random() < 0.76 * min(1.1, max(0.9, t["finish"]))
            score[s.key] += ok
            log.append((s.key, t["name"], bool(ok)))
        if rnd == 4 or rnd > 4:
            if rnd >= 4 and score["home"] != score["away"]:
                break
        if rnd < 4:
            left = 4 - rnd
            if score["home"] > score["away"] + left or score["away"] > score["home"] + left:
                break
    return {"home": score["home"], "away": score["away"], "log": log}


def snapshot_regulation(hs, as_, sides, minute_played):
    """Freeze team scores/stats and player boxes at the end of regulation, before extra time."""
    end_min = float(minute_played) if minute_played else 90.0
    boxes = {}
    for s in sides:
        snap = {}
        for name, row in s.box.items():
            rr = dict(row)
            if rr.get("on") is not None:
                on = float(rr["on"])
                off = float(rr["off"]) if rr["off"] is not None else end_min
                rr["min"] = max(0.0, min(end_min, off) - on)
            snap[name] = rr
        boxes[s.key] = snap
    return {"score": [hs.goals, as_.goals],
            "stats": {s.key: dict(s.stats, goals=s.goals) for s in sides},
            "boxes": boxes, "end_min": end_min}


def _side_out(s):
    st = dict(s.stats)
    st["poss"] = st.pop("poss_sum") / max(1, st.pop("poss_n"))
    st["goals"] = s.goals
    return {"club": s.club["club"], "abbr": s.club["abbr"], "name": s.club["name"], "formation": s.formation,
            "formation_end": s.form_cur,
            "goals": s.goals, "stats": st, "box": list(s.box.values()), "subs_used": sum(1 for r in s.box.values() if not r["start"] and r["on"] is not None)}


def normalise_poss(res):
    h, a = res["home"]["stats"]["poss"], res["away"]["stats"]["poss"]
    tot = h + a
    res["home"]["stats"]["poss"] = round(100 * h / tot, 1) if tot else 50.0
    res["away"]["stats"]["poss"] = round(100 - res["home"]["stats"]["poss"], 1)
    return res
