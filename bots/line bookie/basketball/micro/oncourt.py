# -*- coding: utf-8 -*-
r"""
oncourt.py - five-on-the-floor possession model for the basketball sim.

WHY: the old engine anchored each team's points per possession to its season offensive
rating and only used players to split the shots. Take Luka out and the Lakers still scored
like the Lakers, because the team number did not know he was gone. Now the five on the
court decide the possession:

  shot selection   usage share among the five (x coach usage dial x home/road tilt)
  shooting         each shooter's own true shooting vs league, his 3/2 split, FT rate/FT%
  creation         the five's combined assist rate lifts/lowers everyone's make rate a bit
  turnovers        usage-weighted TOV% of the five, nudged by the defenders' steal rate
  rebounds         offense five's OREB% vs defense five's DREB% (log5); an offensive
                   board is a real second shot (putback), not just a box-score credit
  defense          the five defenders: their own DRtg (shrunk) + rim protection (blk/36)

Team ratings are only a LIGHT PRIOR: a geometric blend with weight W_OFF / W_DEF.
At full strength, team PPP = model^(1-W) x rating^W, so a team that played better than its
players' stats keeps a little of that, but a missing star costs what HIS minutes were worth.

One global constant K maps model points to real points so the league average matches the
league's real offensive rating. It is solved from all 30 teams at full strength.
"""
from __future__ import annotations

import statistics

W_OFF = 0.30            # team offensive rating weight (light prior)
W_DEF = 0.30            # team defensive (Synergy def ppp) weight (light prior)
CREATE_K = 0.06         # five's assist rate vs league -> +/- make rate (bounded below)
CREATE_BOUNDS = (0.95, 1.05)
EFF_BOUNDS = (0.78, 1.25)   # one shooter's TS / league TS, clamped
DEF_SHRINK = 0.5        # individual DRtg is half team context; keep half of the gap
RIM_K = 0.010           # each blk/36 above league = 1.0% lower opponent make rate
DEF_BOUNDS = (0.93, 1.07)   # one defender's factor
STL_TOV_K = 0.25        # defenders' steal rate elasticity on turnovers
TOV_BOUNDS = (0.07, 0.22)
OREB_CAP = 0.45
PUTBACK_MAX = 3
AND1 = 0.25             # must match jgame.AND1_SHARE
# CALIBRATION (30-team round, 1,000 sims each, vs 2025-26 league: 11.4 OREB, ORtg = ratings).
# OREB_SCALE: uncorrected, the five-vs-five board rate gave ~13.9 OREB a team (real 11.4),
# so the league offensive-board rate is scaled down to land near the real number.
# K_EMPIRICAL: the analytic "average five" used to solve K runs ~2% under what real lineups
# score (stars' minutes cluster, creation/eff are not linear), so K gets one fixed trim.
OREB_SCALE = 0.86
K_EMPIRICAL = 1.000   # 2026-10-17 tune: 1.007 -> 1.000 after per-player form tails + crowd squeeze (+0.8 total)
# Penalty model (jgame.PENALTY_MODEL): bonus FT trips add ~1.5-2 to the league total on top of the
# shot model, so K gives that back. KALSHI_PENALTY=0 restores the old engine and the old K.
K_PENALTY_ADJ = float(__import__("os").environ.get("KALSHI_K_PENALTY", "0.990"))
if __import__("os").environ.get("KALSHI_PENALTY", "1") != "0":
    K_EMPIRICAL *= K_PENALTY_ADJ
ESTIMATED_DEF = 0.01    # no DRtg on file (rookie / estimated): a touch below average
# USAGE LOAD. Someone has to take the shots. A five whose combined usage is below a normal
# five's has to push role players past their usual load, and they get less efficient doing
# it (the usage/efficiency trade-off); a five with a true creator is a bit better than the
# sum of its parts. Factor = (five's usage sum / league five)^UE_K, bounded. This is where
# "that person ain't no Luka" lives beyond plain shooting: the backup takes Luka's shots at
# his own level AND the whole five loses some shot quality.
UE_K = 0.35
import os as _os2
PLAYTYPES_ON = _os2.environ.get("KALSHI_PLAYTYPES", "1") != "0"
# PLAY-TYPE TENDENCIES (2026-10-17). NBA.com Synergy play types per player (note_card.
# play_types: poss_pct = how often a play of his is that type, ppp = his points/poss on it)
# act as his tendencies: the team still picks the play (its own Synergy mix), then the shooter
# is drawn from the five by usage x his tendency for THAT play (iso -> the iso guy, P&R roll
# -> the roll man), and he shoots at his own efficiency on that play type relative to his
# average. Putbacks (second shots after an offensive board) are the OffRebound play. Usage
# marginals are held: a few rounds of iterative scaling keep each player's overall shot share
# equal to his usage share in that five, so tendencies move WHICH shots he gets, not how many.
PT_SHRINK_POSS = 60.0       # tendency prior weight (possessions) toward the league mix
PT_EFF_SHRINK = 40.0        # per-play efficiency sample shrink (possessions)
PT_EFF_BOUNDS = (0.85, 1.15)
PT_IPF_ROUNDS = 4
PUTBACK_PLAY = "OffRebound"
PUTBACK_SHARE = 0.11        # putbacks / shot events (2025-26: ~11.4 OREB on ~89 FGA)
import os as _os
USAGE_GAMMA = float(_os.environ.get("KALSHI_USAGE_GAMMA", "1.15"))
UE_BOUNDS = (0.95, 1.02)


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def per36(p, key):
    pg = _f(p.get(f"{key}_pg"))
    m = _f(p.get("file_min")) or _f(p.get("min"))
    if pg is None or not m or m <= 0:
        return None
    return pg / m * 36.0


# ---- league norms + calibration ------------------------------------------------------
def league_norms(rotations, team_ratings, base):
    """rotations: {team: [rows with gmin]} at full strength. team_ratings: {team: ortg/100}.
    base: dict(two=, three=, tov=, oreb=, cap=). Returns norms incl. K."""
    acc = {k: [] for k in ("ts", "tov", "oreb", "dreb", "ast", "drtg", "blk", "stl")}
    for rows in rotations.values():
        for p in rows:
            g = p.get("gmin") or 0.0
            if g <= 0:
                continue
            u = (p.get("usg") or 0.0) * g
            if p.get("ts"):
                acc["ts"].append((p["ts"], u))
            if p.get("tov") is not None:
                acc["tov"].append((p["tov"], u))
            if p.get("oreb") is not None:
                acc["oreb"].append((p["oreb"], g))
            if p.get("dreb") is not None:
                acc["dreb"].append((p["dreb"], g))
            acc["ast"].append(((p.get("ast") or 0.0), g))
            if _f(p.get("drtg")):
                acc["drtg"].append((_f(p["drtg"]), g))
            b, s = per36(p, "blk"), per36(p, "stl")
            if b is not None:
                acc["blk"].append((b, g))
            if s is not None:
                acc["stl"].append((s, g))

    def wm(xs, d):
        w = sum(b for _, b in xs)
        return sum(a * b for a, b in xs) / w if w > 0 else d
    usg = []
    for rows in rotations.values():
        for p in rows:
            if (p.get("gmin") or 0) > 0 and p.get("usg"):
                usg.append((p["usg"], p["gmin"]))
    n = {"usg5": 5.0 * wm(usg, 0.2), "ts": wm(acc["ts"], 0.575), "tov": wm(acc["tov"], 0.13), "oreb": wm(acc["oreb"], 0.08),
         "dreb": wm(acc["dreb"], 0.17), "ast": wm(acc["ast"], 0.15), "drtg": wm(acc["drtg"], 115.0),
         "blk": wm(acc["blk"], 0.9), "stl": wm(acc["stl"], 1.1)}
    n["base"] = dict(base)
    n["pt_lg"], n["pt_ppp_lg"] = pt_league(rotations) if PLAYTYPES_ON else ({}, {})
    n["K"] = 1.0
    model, real = [], []
    for t, rows in rotations.items():
        if t in team_ratings and rows:
            model.append(team_average_ppp(rows, n))
            real.append(team_ratings[t])
    if model:
        n["K"] = statistics.mean(real) / statistics.mean(model) * K_EMPIRICAL
        n["K_analytic"] = statistics.mean(real) / statistics.mean(model)
        n["lg_ortg"] = statistics.mean(real) * 100.0
    n["teams"] = len(model)
    return n


# ---- one five ---------------------------------------------------------------------------
def usage_weight(p):
    """Shot-share weight. USAGE_GAMMA > 1: when five players' usage has to be shared, the
    high-usage player keeps more of his (stars' usage holds up when paired, role players'
    shrinks). Calibrated on the 2025-26 sim-vs-real per-36 table (fidelity.py)."""
    return max(0.01, float(p.get("usg") or 0.01)) ** USAGE_GAMMA


def pt_league(rotations):
    """League play-type mix (usage x minutes weighted) and league PPP by play type."""
    fw, pw = {}, {}
    for rows in rotations.values():
        for p in rows:
            g = (p.get("gmin") or 0.0) * (p.get("usg") or 0.0)
            for t, f in (p.get("pt_freq") or {}).items():
                fw.setdefault(t, [0.0, 0.0])
                fw[t][0] += f * g; fw[t][1] += g
            for t, v in (p.get("pt_ppp") or {}).items():
                n_ = (p.get("pt_n") or {}).get(t) or 0.0
                pw.setdefault(t, [0.0, 0.0])
                pw[t][0] += v * n_; pw[t][1] += n_
    tot_w = max((w for _, w in fw.values()), default=0.0)
    lam = {t: a / tot_w for t, (a, w) in fw.items()} if tot_w > 0 else {}
    s = sum(lam.values()) or 1.0
    lam = {t: v / s for t, v in lam.items()}
    lppp = {t: a / w for t, (a, w) in pw.items() if w > 0}
    return lam, lppp


def tendency(p, lam):
    """Shrunk play-type mix for one player (sums to 1 over lam's play types)."""
    f = p.get("pt_freq") or {}
    N = float(p.get("pt_total") or 0.0)
    out = {}
    for t, l in lam.items():
        out[t] = (N * float(f.get(t) or 0.0) + PT_SHRINK_POSS * l) / (N + PT_SHRINK_POSS)
    s = sum(out.values()) or 1.0
    return {t: v / s for t, v in out.items()}


def play_eff(p, tend):
    """Per-play efficiency relative to the player's own average, shrunk, mean 1 at his mix."""
    pp, nn = p.get("pt_ppp") or {}, p.get("pt_n") or {}
    if not pp:
        return {}
    tot = sum(float(nn.get(t) or 0.0) for t in pp)
    avg = (sum(float(pp[t]) * float(nn.get(t) or 0.0) for t in pp) / tot) if tot > 0 else None
    if not avg or avg <= 0:
        return {}
    rel = {}
    for t in tend:
        if t in pp and nn.get(t):
            w = nn[t] / (nn[t] + PT_EFF_SHRINK)
            rel[t] = _clamp(1.0 + w * (float(pp[t]) / avg - 1.0), *PT_EFF_BOUNDS)
        else:
            rel[t] = 1.0
    m = sum(tend[t] * rel[t] for t in tend) or 1.0
    return {t: v / m for t, v in rel.items()}


def play_shooters(rows, share, plays, n):
    """{play: (names, cum)} shooter pickers by play, usage marginals preserved (IPF), and
    {play: {name: rel_eff}}. plays: {play: prob} including PUTBACK_PLAY."""
    lam = n.get("pt_lg") or {}
    if not lam or not plays:
        return None, None
    tend = {p["name"]: tendency(p, lam) for p in rows}
    eff = {p["name"]: play_eff(p, tend[p["name"]]) for p in rows}
    names = [p["name"] for p in rows]
    adj = {nm: 1.0 for nm in names}
    cond = {}
    for _ in range(PT_IPF_ROUNDS):
        cond = {}
        for t in plays:
            l = lam.get(t) or 1e-6
            w = {nm: share[nm] * adj[nm] * (tend[nm].get(t, l) / l) for nm in names}
            s = sum(w.values()) or 1.0
            cond[t] = {nm: v / s for nm, v in w.items()}
        marg = {nm: sum(plays[t] * cond[t][nm] for t in plays) for nm in names}
        for nm in names:
            if marg[nm] > 0:
                adj[nm] *= share[nm] / marg[nm]
    out = {}
    for t, d in cond.items():
        acc, nn, cc = 0.0, [], []
        for nm in names:
            acc += d[nm]; nn.append(nm); cc.append(acc)
        out[t] = (nn, cc)
    rel = {t: {nm: (eff[nm].get(t, 1.0) if eff[nm] else 1.0) for nm in names} for t in plays}
    return out, rel


def pick_play_shooter(L, putback, rng, form=None):
    """With form (form.GameForm): the shooter is re-drawn (same play) until tonight's usage
    form accepts him - his share tilts by his form multiplier."""
    play, sh, rel = _pick_play_shooter(L, putback, rng)
    if form is not None and form.fu:
        five = L["sh"][0]
        for _ in range(12):
            if form.accept(five, sh, rng):
                break
            sh, rel = _repick(L, play, rng)
    return play, sh, rel


def _repick(L, play, rng):
    import jgame as _J
    if L.get("pt_sh") and play in L["pt_sh"]:
        nn, cc = L["pt_sh"][play]
        sh = _J._pick(nn, cc, rng.random())
        return sh, L["pt_rel"][play].get(sh, 1.0)
    return _J._pick(L["sh"][0], L["sh"][1], rng.random()), 1.0


def _pick_play_shooter(L, putback, rng):
    """(play, shooter, rel_eff). putback=True -> the OffRebound play."""
    import jgame as _J
    if L.get("pt_sh"):
        if putback and PUTBACK_PLAY in L["pt_sh"]:
            play = PUTBACK_PLAY
        else:
            play = _J._pick(L["pt0"], L["pc0"], rng.random()) if L.get("pt0") else None
        if play in L["pt_sh"]:
            nn, cc = L["pt_sh"][play]
            sh = _J._pick(nn, cc, rng.random())
            return play, sh, L["pt_rel"][play].get(sh, 1.0)
    play = _J._pick(L["pt"], L["pc"], rng.random()) if L.get("pt") else None
    return play, _J._pick(L["sh"][0], L["sh"][1], rng.random()), 1.0


def _share(rows, usage_w):
    w = {p["name"]: max(1e-6, usage_w(p)) for p in rows}
    tot = sum(w.values()) or 1.0
    return {k: v / tot for k, v in w.items()}


def eff_abs(p, n):
    ts = p.get("ts")
    if not ts:
        return 1.0
    return _clamp(ts / n["ts"], *EFF_BOUNDS)


def usage_load(rows, n):
    s = sum((p.get("usg") or 0.0) for p in rows)
    if not rows or not n.get("usg5") or s <= 0:
        return 1.0
    s *= 5.0 / len(rows)
    return _clamp((s / n["usg5"]) ** UE_K, *UE_BOUNDS)


def create_mult(rows, n):
    tot = sum((p.get("ast") or 0.0) for p in rows)
    ratio = tot / (len(rows) * n["ast"]) if rows and n["ast"] else 1.0
    return _clamp(1.0 + CREATE_K * (ratio - 1.0), *CREATE_BOUNDS)


def defender_factor(p, n):
    """>1 = this defender lets the shooter convert more often."""
    d = _f(p.get("drtg"))
    x = DEF_SHRINK * (d - n["drtg"]) / n["drtg"] if d else ESTIMATED_DEF
    b = per36(p, "blk")
    if b is not None:
        x -= RIM_K * (b - n["blk"])
    return _clamp(1.0 + x, *DEF_BOUNDS)


def def_factor(rows, n):
    if not rows:
        return 1.0
    return sum(defender_factor(p, n) for p in rows) / len(rows)


# ASSIST CREDIT (2026-10-17 tune). Old: every made FG was assisted at a flat ASSIST_RATE and
# the passer drawn in proportion to raw AST%, so a lineup of 4 non-passers still split the
# same assist count and an elite creator kept only his share of a fixed pie (Jokic 11.1 ast
# per 36 -> 7.1, Haliburton 9.9 -> 6.3). AST% is literally "share of teammate FGs he
# assisted while on court", so now:
#   P(assisted) = ASSIST_RATE x shooter idx x (S / ASSIST_S_REF) ^ ASSIST_SUM_BETA
#   S = sum of the OTHER four's AST%. BETA < 1 keeps the sharing effect: two creators on
#   the floor together make more assists than one, but each gets fewer than alone.
#   passer weight = AST% ^ ASSIST_GAMMA x (1 + ASSIST_PNR_K x (creation freq - lg)), creation
#   = Synergy PRBallHandler + Postup + Isolation/2 (Jokic's hub post-ups count, not just P&R),
#   so the primary creator keeps the ball in his hands.
# ASSIST_S_REF is the league make-weighted mean of S (keeps league AST/FGM at 0.637).
ASSIST_GAMMA = float(_os.environ.get("KALSHI_AST_GAMMA", "1.0"))
ASSIST_PNR_K = float(_os.environ.get("KALSHI_AST_PNR_K", "0.5"))
ASSIST_SUM_BETA = float(_os.environ.get("KALSHI_AST_BETA", "0.8"))
ASSIST_S_REF = float(_os.environ.get("KALSHI_AST_SREF", "0.69"))
PNR_LG = 0.15                  # league-typical creation freq (P&R handler + post-up + iso/2)
ASSIST_ON = _os.environ.get("KALSHI_AST_MODEL", "1") != "0"


def assist_weight(p):
    a = p.get("ast") or 0.001
    if not ASSIST_ON:
        return a
    pf = p.get("pt_freq") or {}
    f = (pf.get("PRBallHandler", 0.0) + pf.get("Postup", 0.0) + 0.5 * pf.get("Isolation", 0.0)
         if pf else PNR_LG)
    m = 1.0 + ASSIST_PNR_K * (f - PNR_LG)
    return (a ** ASSIST_GAMMA) * max(0.5, m)


def assist_scale(as_w, shooter):
    """Lineup creation scale on the chance a make is assisted (1.0 when the model is off)."""
    if not ASSIST_ON or not as_w:
        return 1.0
    s = sum(v for k, v in as_w.items() if k != shooter)
    return (s / ASSIST_S_REF) ** ASSIST_SUM_BETA if s > 0 else 1.0


def lineup_tov(rows, share, n, def_rows=None):
    num = sum(share[p["name"]] * (p["tov"] if p.get("tov") is not None else n["tov"]) for p in rows)
    t = n["base"]["tov"] * (num / n["tov"] if n["tov"] else 1.0)
    if def_rows:
        st = [per36(p, "stl") for p in def_rows]
        st = [s for s in st if s is not None]
        if st and n["stl"]:
            t *= (statistics.mean(st) / n["stl"]) ** STL_TOV_K
    return _clamp(t, *TOV_BOUNDS)


def oreb_prob(off_rows, def_rows, n):
    base = n["base"]["oreb"] * OREB_SCALE
    o = [p["oreb"] for p in off_rows if p.get("oreb") is not None]
    d = [p["dreb"] for p in (def_rows or []) if p.get("dreb") is not None]
    ro = (statistics.mean(o) / n["oreb"]) if o and n["oreb"] else 1.0
    rd = (statistics.mean(d) / n["dreb"]) if d and n["dreb"] else 1.0
    a, b = base * ro, (1 - base) * rd
    return min(OREB_CAP, a / (a + b)) if (a + b) > 0 else base


def expected(rows, share, make2, make3, eff, m2, m3, tas, ft_rate, ft_pct, cap):
    """Expected points per shot attempt and the chance the trip ends in a live miss."""
    E = miss = 0.0
    for p in rows:
        nm = p["name"]
        s = share[nm]
        t3 = tas.get(nm, 0.39)
        p3 = min(cap, make3 * m3.get(nm, 1.0) * eff.get(nm, 1.0))
        p2 = min(cap, make2 * m2.get(nm, 1.0) * eff.get(nm, 1.0))
        e = t3 * 3 * p3 + (1 - t3) * 2 * p2
        r = ft_rate.get(nm)
        ftp = ft_pct.get(nm) or 0.78
        import jgame as _J
        f2, f3 = _J.foul_prob(r, t3) if r else (0.0, 0.0)
        lm = 0.0                     # live-miss chance (no foul, no make), same math as _apply_shot
        for share3, pts, pmk, f in ((t3, 3, p3, f3), (1 - t3, 2, p2, f2)):
            if f <= 0:
                lm += share3 * (1 - pmk)
                continue
            ef = AND1 * (pts + ftp) + (1 - AND1) * pts * ftp
            Ez = pts * pmk
            ff = min(f, Ez / ef) if ef > 0 else 0.0
            qz = (Ez - ff * ef) / ((1 - ff) * pts) if ff < 1 else 0.0
            lm += share3 * (1 - ff) * (1 - qz)
        E += s * e
        miss += s * lm
    return E, miss


def ppp(E, miss, tov, oreb):
    """(1 - tov) x E x putback multiplier. Putbacks skip the turnover roll (as the sim does)."""
    q = miss * oreb
    mult = sum(q ** k for k in range(PUTBACK_MAX + 1))
    return (1 - tov) * E * mult


def team_average_ppp(rows, n, def_mult=1.0):
    """Full-strength model PPP: the game's man-minutes as one 'average five' vs a league-average
    defense. Used for K and for the team prior. Weights = minutes x usage."""
    rows = [p for p in rows if (p.get("gmin") or 0) > 0]
    if not rows:
        return 1.0
    share = _share(rows, lambda p: usage_weight(p) * p["gmin"])
    eff = {p["name"]: eff_abs(p, n) for p in rows}
    m2 = {p["name"]: float(p.get("split2") or 1.0) for p in rows}
    m3 = {p["name"]: float(p.get("split3") or 1.0) for p in rows}
    tas = {p["name"]: min(0.95, p["tas"] if p.get("tas") is not None else 0.39) for p in rows}  # 0.0 = non-shooter
    fr = {p["name"]: p.get("ft_rate") for p in rows}
    b = n["base"]
    # minutes-weighted "average five" for creation / tov / rebounding
    gsum = sum(p["gmin"] for p in rows)
    avg_ast = sum((p.get("ast") or 0.0) * p["gmin"] for p in rows) / gsum
    cm = _clamp(1.0 + CREATE_K * (avg_ast / n["ast"] - 1.0), *CREATE_BOUNDS) if n["ast"] else 1.0
    k = n.get("K", 1.0)
    E, miss = expected(rows, share, b["two"] * k * cm * def_mult, b["three"] * k * cm * def_mult,
                       eff, m2, m3, tas, fr, {}, b["cap"])
    tov = _clamp(b["tov"] * (sum(share[p["name"]] * (p["tov"] if p.get("tov") is not None else n["tov"])
                                 for p in rows) / n["tov"]), *TOV_BOUNDS)
    o = [(p["oreb"], p["gmin"]) for p in rows if p.get("oreb") is not None]
    ro = (sum(a * w for a, w in o) / sum(w for _, w in o) / n["oreb"]) if o else 1.0
    ob = b["oreb"] * OREB_SCALE
    a_, b_ = ob * ro, (1 - ob)
    oreb = min(OREB_CAP, a_ / (a_ + b_))
    return ppp(E, miss, tov, oreb)


def team_average_def(rows, n):
    rows = [p for p in rows if (p.get("gmin") or 0) > 0]
    g = sum(p["gmin"] for p in rows)
    if not rows or g <= 0:
        return 1.0
    return sum(defender_factor(p, n) * p["gmin"] for p in rows) / g


# ---- per-game side model -----------------------------------------------------------
class SideModel:
    """Built once per side per game from jgame.build_side output. lineup(off_names, def_names)
    returns an O-like dict that jgame._apply_shot can use directly, cached by the two fives."""

    def __init__(self, O, opp_O, n, *, off_scale, off_prior, def_prior_opp, usage_w, tov_mult,
                 oreb_mult):
        self.O, self.opp, self.n = O, opp_O, n
        self.by = {p["name"]: p for p in O["roster"]}
        self.opp_by = {p["name"]: p for p in opp_O["roster"]}
        self.off_scale = off_scale          # K x context x home x dials x prior (offense)
        self.def_prior_opp = def_prior_opp  # light prior on the OPPONENT's defense
        self.usage_w = usage_w
        self.tov_mult, self.oreb_mult = tov_mult, oreb_mult
        # LOAD (bb_load, 2026-10-19): fatigue meter -> up to -2%; load_eff is 1.0 unless fatigue.load is on.
        # Lineup level only, NOT team_average_ppp, so the team prior does not re-anchor it away.
        self.eff = {nm: eff_abs(p, n) * float(p.get("load_eff") or 1.0) for nm, p in self.by.items()}
        self.cache = {}

    def lineup(self, off_names, def_names):
        key = (off_names, def_names)
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        rows = [self.by[x] for x in off_names if x in self.by]
        drows = [self.opp_by[x] for x in def_names if x in self.opp_by]
        n, O = self.n, self.O
        share = _share(rows, self.usage_w)
        dm = def_factor(drows, n) * self.def_prior_opp
        cm = create_mult(rows, n) * usage_load(rows, n)
        b = n["base"]
        make2 = b["two"] * self.off_scale * cm * dm
        make3 = b["three"] * self.off_scale * cm * dm
        tov = min(0.30, lineup_tov(rows, share, n, drows) * self.tov_mult)
        oreb = min(OREB_CAP, oreb_prob(rows, drows, n) * self.oreb_mult)
        names = [p["name"] for p in rows]
        cum, acc = [], 0.0
        for nm in names:
            acc += share[nm]; cum.append(acc)
        def _c(w):
            pairs = [(p["name"], w(p)) for p in rows]
            pairs = [(a, x) for a, x in pairs if x and x > 0]
            tot = sum(x for _, x in pairs)
            if tot <= 0:
                return (None, None)
            nn, cc, s = [], [], 0.0
            for a, x in pairs:
                s += x / tot; nn.append(a); cc.append(s)
            return (nn, cc)
        L = dict(O)
        pt_sh = pt_rel = pt0 = pc0 = None
        if n.get("pt_lg") and O.get("pt"):
            probs, prev = {}, 0.0
            for t, c in zip(O["pt"], O["pc"]):
                probs[t] = c - prev; prev = c
            first = {t: v for t, v in probs.items() if t != PUTBACK_PLAY and t in n["pt_lg"]}
            fs = sum(first.values())
            if fs > 0:
                first = {t: v / fs for t, v in first.items()}
                plays = {t: v * (1 - PUTBACK_SHARE) for t, v in first.items()}
                if PUTBACK_PLAY in n["pt_lg"]:
                    plays[PUTBACK_PLAY] = PUTBACK_SHARE
                pt_sh, pt_rel = play_shooters(rows, share, plays, n)
                acc, pt0, pc0 = 0.0, [], []
                for t, v in first.items():
                    acc += v; pt0.append(t); pc0.append(acc)
        L.update({
            "pt_sh": pt_sh, "pt_rel": pt_rel, "pt0": pt0, "pc0": pc0,
            "make2": make2, "make3": make3, "tov": tov, "oreb": oreb, "eff": self.eff,
            "sh": (names, cum),
            "as": _c(assist_weight),
            "as_w": {p["name"]: (p.get("ast") or 0.0) for p in rows},
            "orb": _c(lambda p: p.get("oreb")),
            "rb": _c(lambda p: (p.get("reb") or 0.0) + 0.05),
            "to": _c(lambda p: (p.get("usg") or 0.0) * (p.get("tov") or 0.0)),
            "drb_def": None,
            "create": cm, "def_mult": dm,
        })
        self.cache[key] = L
        return L

    def def_board(self, def_names):
        """Defensive rebound picker over the five defenders (this side defending)."""
        key = ("drb", def_names)
        hit = self.cache.get(key)
        if hit is not None:
            return hit
        rows = [self.by[x] for x in def_names if x in self.by]
        pairs = [(p["name"], ((p["dreb"] if p.get("dreb") is not None else (p.get("reb") or 0.0)) + 0.05))
                 for p in rows]
        tot = sum(x for _, x in pairs) or 1.0
        nn, cc, s = [], [], 0.0
        for a, x in pairs:
            s += x / tot; nn.append(a); cc.append(s)
        self.cache[key] = (nn, cc)
        return nn, cc
