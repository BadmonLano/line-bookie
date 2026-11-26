# -*- coding: utf-8 -*-
r"""
form.py - game-to-game player form + a light within-game hot hand, so career nights,
40/50-point games and stinkers can happen at realistic rates.

WHY: every sim game used the same rates for a player, so his scoring only varied by
coin-flip noise around his average. Real players have nights: a star's single-game points
run a coefficient of variation ~0.30 (2025-26 game logs: 25+ ppg players CV 0.30, 8.6% of
games 40+, 1.2% 50+). Binomial noise alone gives ~0.2.

Per sim game, each player draws ONE form value z ~ N(0,1). It moves two things together:
  efficiency  his make rate x exp(EFF_SD * z')          (hot shooting night)
  usage       his shot share x exp(USG_SD * z')         (a hot player gets fed / hunts shots)
z' = z on the cold side; on the hot side z is stretched by (1 + TAIL_K x tail), where
tail grows with the player's ceiling (potential phi, blend.py) and usage, so a high-usage
star with real upside has the fattest right tail (that is where 50s and 60s come from).
Both multipliers are divided by their own mean, so a player's AVERAGE form is 1.0.
Hot hand: after consecutive makes (misses) a shooter's make rate moves +/- HOT_K per shot in
the streak, capped at +3 / -2. Symmetric and small (published hot-hand effects are ~1-2%).
Calibrated with diag fidelity runs (see REORG_PLAN.md); KALSHI_FORM=0 turns it all off.
"""
from __future__ import annotations

import json
import math
import os
from statistics import NormalDist

FORM_ON = os.environ.get("KALSHI_FORM", "1") != "0"
EFF_SD = float(os.environ.get("KALSHI_FORM_EFF_SD", "0.065"))
USG_SD = float(os.environ.get("KALSHI_FORM_USG_SD", "0.10"))
TAIL_K = float(os.environ.get("KALSHI_FORM_TAIL_K", "0.50"))
HOT_K = 0.01
STREAK_BOUNDS = (-2, 3)
FU_BOUNDS = (0.45, 2.2)
FE_BOUNDS = (0.70, 1.45)
_GRID = [NormalDist().inv_cdf((k + 0.5) / 400.0) for k in range(400)]


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def tail_scale(p):
    phi = float(((p.get("potential") or {}).get("phi")) or 1.0)
    usg = float(p.get("usg") or 0.2)
    return _clamp((phi - 1.0) / 0.2 + (usg - 0.20) / 0.10, 0.0, 2.0)


def _stretch(z, tail):
    return z if z <= 0 else z * max(0.5, 1.0 + TAIL_K * tail)


def _mean_exp(sd, tail, bounds):
    return sum(_clamp(math.exp(sd * _stretch(z, tail)), *bounds) for z in _GRID) / len(_GRID)


def _uniform():
    v = os.environ.get("KALSHI_FORM_UNIFORM")
    if not v:
        return None
    s, t = (float(x) for x in v.split(","))
    return s, t


# ---------------------------------------------------------------------------------------
# PER-PLAYER TAILS (2026-10-17 tune). Each player's nightly spread comes from his OWN game
# logs: CV and skew of points relative to his season mean (stats.nba.com leaguegamelog,
# 2023-24..2025-26, recency weighted, games under 40% of his average minutes dropped as
# injury exits), shrunk toward his scoring archetype (league pooled by ppg tier) when the
# logs are thin. Then (s, t) are solved so the SIM's game-to-game points land on that
# target: the engine already makes some spread by itself (minutes, shot luck), measured
# with form off as base CV^2 = BASE_A/m + BASE_B and base skew = SKB_A/sqrt(m) + SKB_B
# (m = expected points tonight). Form adds CV ~ C1 x s x (1 + CT x t) and skew
# ~ s^2 (SK_S + SK_T x t) (fitted from uniform-s/t calibration runs, diag tailcal).
TAILS_ON = os.environ.get("KALSHI_FORM_TAILS", "1") != "0"
TAILS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "priors",
                          "form_tails.json")
def _tail_seasons(now=None):
    """Last three COMPLETED seasons, weights 1.0 / 0.7 / 0.5, relative to today (season flips
    Oct 1, same as updater.current_season). Was a hardcoded 2025-26/2024-25/2023-24 dict, which
    would have dropped 2026-27 logs entirely once 2027-28 started. Same values in 2026-27."""
    from datetime import datetime as _dt
    now = now or _dt.now()
    y = (now.year if now.month >= 10 else now.year - 1) - 1      # start year of last completed
    return {f"{y - i}-{str(y - i + 1)[-2:]}": w for i, w in enumerate((1.0, 0.7, 0.5))}


TAIL_SEASONS = _tail_seasons()
TAIL_MIN_SHARE = 0.4
N_CV, N_SKEW = 50.0, 150.0
ARCH_BINS = [0, 8, 12, 16, 20, 25, 99]
BASE_A, BASE_B = 2.317, -0.0089
SKB_A, SKB_B = 1.595, -0.053
C1, CT = 0.135, 0.25
SK_S, SK_T = 0.05, 0.055
S_BOUNDS = (0.35, 1.8)
T_BOUNDS = (-1.0, 2.5)
_TAILS = None


def _tails():
    global _TAILS
    if _TAILS is None:
        try:
            with open(TAILS_FILE, encoding="utf-8") as f:
                _TAILS = json.load(f)
        except Exception:
            _TAILS = {}
    return _TAILS


def _arch(m, T):
    for a in T.get("archetypes") or []:
        if a["lo"] <= m < a["hi"]:
            return a
    return None


def expected_pts(p):
    ppg, fm, gm = p.get("ppg"), p.get("file_min"), p.get("gmin") or p.get("min")
    if ppg and fm and gm:
        return max(1.0, float(ppg) * float(gm) / float(fm))
    return max(1.0, 100.0 * float(p.get("usg") or 0.18) * float(gm or 20.0) / 48.0 * 1.1)


def target(p):
    """(cv, skew, weight on own logs) for this player."""
    T = _tails()
    m = expected_pts(p)
    a = _arch(m, T)
    if not a:
        return None
    own = (T.get("players") or {}).get(str(p.get("nba_id"))) if p.get("nba_id") else None
    if not own:
        return a["cv"], a["skew"], 0.0
    n = float(own["n"])
    wc, ws = n / (n + N_CV), n / (n + N_SKEW)
    return wc * own["cv"] + (1 - wc) * a["cv"], ws * own["skew"] + (1 - ws) * a["skew"], wc


def solve(m, cv_t, sk_t):
    add2 = cv_t * cv_t - max(0.0, BASE_A / m + BASE_B)
    add = math.sqrt(add2) if add2 > 0 else 0.0
    d = sk_t - (SKB_A / math.sqrt(m) + SKB_B)
    s = _clamp(add / C1, *S_BOUNDS); t = 0.0
    for _ in range(4):
        t = _clamp((d - SK_S * s * s) / (SK_T * s * s), *T_BOUNDS)
        s = _clamp(add / (C1 * (1.0 + CT * t)), *S_BOUNDS)
    return s, t


def player_params(p):
    """(s, t): sd scale and right-tail stretch for this player's nightly form."""
    u = _uniform()
    if u:
        return u
    if TAILS_ON:
        tg = target(p)
        if tg:
            return solve(expected_pts(p), tg[0], tg[1])
    return 1.0, tail_scale(p)


def build_tails(priors_dir=None):
    """Write data/priors/form_tails.json from gamelogs_<season>.json (PC fetch, stats.nba.com
    leaguegamelog). python form.py --build-tails"""
    import collections, statistics
    from datetime import datetime, timezone
    d0 = priors_dir or os.path.dirname(TAILS_FILE)
    P = collections.defaultdict(lambda: {"w": 0.0, "s2": 0.0, "s3": 0.0, "n": 0, "name": None, "ppg": {}})
    A = collections.defaultdict(lambda: [0, 0.0, 0.0])
    used = []
    seasons = dict(TAIL_SEASONS)
    _now = datetime.now()
    _y = _now.year if _now.month >= 10 else _now.year - 1
    _cur = f"{_y}-{str(_y + 1)[-2:]}"
    if _cur not in seasons:
        # in-season (updater gamelogs job): this season's logs join at full weight
        seasons = {_cur: 1.0, **seasons}
    for season, w in seasons.items():
        fp = os.path.join(d0, f"gamelogs_{season}.json")
        if not os.path.exists(fp):
            continue
        used.append(season)
        with open(fp, encoding="utf-8") as f:
            rows = json.load(f)["rows"]
        by = collections.defaultdict(list)
        for pid, nm, _tm, _dt, mn, pts in rows:
            by[pid].append((float(mn or 0), float(pts or 0), nm))
        for pid, g in by.items():
            am = statistics.mean(x[0] for x in g)
            q = [x for x in g if x[0] >= max(6.0, TAIL_MIN_SHARE * am)]
            if len(q) < 10:
                continue
            m = statistics.mean(x[1] for x in q)
            if m < 3:
                continue
            e = P[str(pid)]; e["name"] = q[0][2]; e["ppg"][season] = round(m, 1)
            bi = next(i for i in range(len(ARCH_BINS) - 1) if ARCH_BINS[i] <= m < ARCH_BINS[i + 1])
            for x in q:
                v = x[1] / m - 1.0
                e["w"] += w; e["s2"] += w * v * v; e["s3"] += w * v ** 3; e["n"] += 1
                A[bi][0] += 1; A[bi][1] += v * v; A[bi][2] += v ** 3
    arch = []
    for i in range(len(ARCH_BINS) - 1):
        n, s2, s3 = A[i]
        if n:
            var = s2 / n
            arch.append({"lo": ARCH_BINS[i], "hi": ARCH_BINS[i + 1], "cv": round(math.sqrt(var), 4),
                         "skew": round((s3 / n) / var ** 1.5, 4), "n": n})
    players = {}
    for pid, e in P.items():
        var = e["s2"] / e["w"]
        players[pid] = {"name": e["name"], "n": e["n"], "cv": round(math.sqrt(var), 4),
                        "skew": round((e["s3"] / e["w"]) / var ** 1.5, 4), "ppg": e["ppg"]}
    out = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seasons": used,
           "season_weights": TAIL_SEASONS, "min_share": TAIL_MIN_SHARE,
           "note": "points CV/skew relative to season mean; form.py per-player tails",
           "archetypes": arch, "players": players}
    with open(TAILS_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0)
    return len(players), arch


class GameForm:
    """One per side per simulate_game. draw(rng) at the start of every sim game."""

    def __init__(self, roster):
        self.on = FORM_ON
        self.par = {}
        for p in roster:
            s, t = player_params(p)
            self.par[p["name"]] = (s, t, _mean_exp(EFF_SD * s, t, FE_BOUNDS),
                                   _mean_exp(USG_SD * s, t, FU_BOUNDS))
        self.fe, self.fu, self.streak = {}, {}, {}

    def draw(self, rng):
        self.streak = {}
        if not self.on:
            self.fe, self.fu = {}, {}
            return
        for nm, (s, t, me, mu) in self.par.items():
            z = _stretch(rng.gauss(0.0, 1.0), t)
            self.fe[nm] = _clamp(math.exp(EFF_SD * s * z), *FE_BOUNDS) / me
            self.fu[nm] = _clamp(math.exp(USG_SD * s * z), *FU_BOUNDS) / mu

    def accept(self, five, shooter, rng):
        """Rejection step that tilts the shot share by tonight's usage form."""
        if not self.fu:
            return True
        top = max(self.fu.get(n, 1.0) for n in five) or 1.0
        return rng.random() * top <= self.fu.get(shooter, 1.0)

    def eff(self, shooter):
        if not self.on:
            return 1.0
        s = self.streak.get(shooter, 0)
        return self.fe.get(shooter, 1.0) * (1.0 + HOT_K * s)

    def result(self, shooter, made):
        if not self.on:
            return
        s = self.streak.get(shooter, 0)
        if made:
            s = s + 1 if s >= 0 else 1
        else:
            s = s - 1 if s <= 0 else -1
        self.streak[shooter] = int(_clamp(s, *STREAK_BOUNDS))


if __name__ == "__main__":
    import sys
    if "--build-tails" in sys.argv:
        n, arch = build_tails()
        print(f"form_tails.json: {n} players; archetypes " +
              ", ".join(f"{a['lo']}-{a['hi']} cv {a['cv']:.3f} skew {a['skew']:.2f}" for a in arch))
