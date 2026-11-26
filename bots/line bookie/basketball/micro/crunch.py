# -*- coding: utf-8 -*-
r"""
crunch.py - end-of-quarter / crunch-time behaviour for the jgame Monte Carlo (box prototype 2026-10-18).

What it adds (KALSHI_CRUNCH=0 turns all of it off):
  closing lineups   last 5:00 within 5 pts: the closing five (starters unless fouled out / benched)
                    replaces the rotation schedule (CLOSE_P of games; some coaches ride the bench unit)
  clutch shooting   per-player clutch FG% vs season FG% (relative to the league's clutch dip),
                    shrunk to sample (bb_roles.clutch_eff, cap +-6%), and clutch usage tilt
                    (clutch FGA/min vs season FGA/min, cap +-25%) for the closers
  fatigue           Q4 efficiency fade by distance run per minute (NBA tracking), x minutes load
  2-for-1           ~0:30-0:40 left in Q1-Q3: that side shoots quick, the other's trip is late-clock,
                    then the 2-for-1 side gets a short last trip (a heave if under 3 s)
  heaves            end-of-quarter shots from 40+ ft / beyond half court under 3 s, HEAVE_MAKE
  hold for last     tied (or trailing by 1-2) with the shot clock off: hold, worse shot, no reply
  intentional fouls last ~minute, trailing 1-8 with the leader in possession: foul, best FT shooter
                    shoots two, trailing side hunts threes (down 3+) or quick twos
  fouling up 3      off (P_FOUL_UP3 = 0): only the trailing team fouls intentionally
  leader runs out clock when shot clock > game clock
Totals stay calibrated: real team ratings already contain these trips, so CRUNCH_NORM offsets the
average efficiency cost and endgame trips replace (do not add to) the last regulation trips.
"""
import os

ON = os.environ.get("KALSHI_CRUNCH", "1") != "0"
CLUTCH_MIN = 5.0
CLUTCH_MARGIN = 5
CLOSE_P = 0.85
CLUTCH_LG = 0.99          # small league clutch dip beyond the FT/heave mechanics
FADE_K = 0.010            # Q4 make-prob per sd of distance/min x (minutes/36)
P_2FOR1 = 0.41            # side with the ball at ~0:30-0:40 goes 2-for-1
P_HEAVE_HOLD = 0.18       # after a held last shot, the other side gets it back under 3 s
QUICK = 0.97
END_CLOCK = 0.90
HOLD = 0.93
NEED3_EFF = 0.90
HUNT3_ADD = 0.22
ENDGAME_TRIPS = 2         # the last 2 regulation trip pairs (~1:00) are played as the endgame
FOUL_MAX = 8
FOUL_T = 60.0             # trailing side starts fouling inside this many seconds
P_FOUL_UP3 = 0.0          # off: intentional fouls only by the trailing team (2026-10-18)
MAX_INT_FOULS = 5         # per trailing side per game
CLOSE_RATE = 2.0          # best-case net points per trailing trip when fouling
HEAVE_MAKE = 0.02         # beyond-half-court / 40+ ft end-of-quarter heave (calibrated to ESPN pbp)
HEAVE_T = 3.0
OREB_FT_MISS = 0.13
CRUNCH_NORM = 0.992         # set by calibration (diag/crunch_calib.py)
COURT_NORM = 1.024            # single coached game (court.py), set by diag/court_crunch_calib.py
SEC_TRIP, SEC_QUICK, SEC_FOUL = 14.0, 7.0, 3.0


def tilt(L, mult):
    """Copy of a lineup plan with shooter weights x mult[name] (usage tilt). Cum lists rebuilt."""
    if not mult:
        return L

    def re(nn, cc):
        prev, w = 0.0, []
        for c in cc:
            w.append(c - prev); prev = c
        w = [x * mult.get(n, 1.0) for n, x in zip(nn, w)]
        t = sum(w) or 1.0
        out, acc = [], 0.0
        for x in w:
            acc += x / t
            out.append(acc)
        return out
    L2 = dict(L)
    if L.get("sh") and L["sh"][0]:
        L2["sh"] = (L["sh"][0], re(*L["sh"]))
    if L.get("pt_sh"):
        L2["pt_sh"] = {k: (nn, re(nn, cc)) for k, (nn, cc) in L["pt_sh"].items()}
    return L2


def with_mode(L, mode, cache):
    """Shot-selection variants: hunt3 (more threes), need3 (all threes)."""
    if mode not in ("hunt3", "need3"):
        return L
    key = (id(L), mode)
    if key not in cache:
        L2 = dict(L)
        tas = dict(L.get("tas") or {})
        for n in list(tas):
            tas[n] = 0.97 if mode == "need3" else min(0.9, tas[n] + HUNT3_ADD)
        L2["tas"] = tas
        cache[key] = L2
    return cache[key]


MODE_EFF = {"quick": QUICK, "end_clock": END_CLOCK, "hold": HOLD, "need3": NEED3_EFF}


def ft_shooter(L, rng, pick):
    """Leader inbounds to his best FT shooters: usage x ft%^6 among the five."""
    names, cum = L.get("sh") or (None, None)
    if not names:
        return None
    ftp = L.get("ft_pct") or {}
    prev, w = 0.0, []
    for c in cum:
        w.append(c - prev); prev = c
    w = [x * (ftp.get(n) or 0.75) ** 6 for n, x in zip(names, w)]
    t = sum(w) or 1.0
    r, acc = rng.random() * t, 0.0
    for n, x in zip(names, w):
        acc += x
        if r <= acc:
            return n
    return names[-1]


def foul_ok(d, T, n_fouls):
    """Trailing side (down d, T seconds left, n_fouls intentional fouls so far) fouls the leader?
    Only when it can realistically change the outcome:
      down 1-2  only once the shot clock is off (else the leader just runs it out)
      down 3-8  inside a window that scales with the deficit (14 + 6 s per point, max FOUL_T)
      never when the deficit can't be closed with the trips left (~1.6 net pts per trip, best case)
      capped at MAX_INT_FOULS per side per game."""
    if d < 1 or d > FOUL_MAX or n_fouls >= MAX_INT_FOULS:
        return False
    if d <= 2:
        return T <= 24.0
    if T > min(FOUL_T, 18.0 + 6.0 * d):
        return False
    trips = T / (SEC_QUICK + SEC_FOUL)
    return d <= CLOSE_RATE * trips + 1.5


def foul_ok_early(d, T, n_fouls):
    """Coach called 'foul_early': down 3-8 he starts at FOUL_T regardless of the deficit window.
    Same gates otherwise (deficit closable with the trips left, MAX_INT_FOULS cap, down 1-2 only
    with the shot clock off)."""
    if d < 1 or d > FOUL_MAX or n_fouls >= MAX_INT_FOULS or T > FOUL_T:
        return False
    if d <= 2:
        return T <= 24.0
    return d <= CLOSE_RATE * (T / (SEC_QUICK + SEC_FOUL)) + 1.5


def endgame(T, score, ball, shoot, ft2, foul_up3, rng, stats=None, plans=None):
    """Play out the last T seconds. score = {'h','a'}, ball = 'h'|'a'.
    shoot(side, mode) -> pts ; ft2(side) -> pts (side is fouled, 2 FTs) ;
    foul_up3(side) -> pts (trailing side fouled down 3: make-one, miss-one logic inside)."""
    st = stats if stats is not None else {}
    pl = plans or {}                                    # coach late-game calls per side (court.py): never_foul,
    nf = {"h": 0, "a": 0}                               # foul_early, no_hold
    used = False
    guard = 0
    while T > 0 and guard < 40:
        guard += 1
        oth = "a" if ball == "h" else "h"
        lead = score[ball] - score[oth]
        if lead > 0:
            po = pl.get(oth) or {}
            if not po.get("never_foul") and (foul_ok(lead, T, nf[oth]) or (po.get("foul_early") and foul_ok_early(lead, T, nf[oth]))):
                nf[oth] += 1
                st["int_fouls"] = st.get("int_fouls", 0) + 1
                if not used:
                    used = True; st["foul_games"] = st.get("foul_games", 0) + 1
                score[ball] += ft2(ball); T -= SEC_FOUL
            elif T <= 24.0:
                st["run_out"] = st.get("run_out", 0) + 1
                break
            else:
                score[ball] += shoot(ball, None); T -= SEC_TRIP
        elif lead < 0:
            d = -lead
            win = min(FOUL_T, 18.0 + 6.0 * d)
            if d == 3 and T <= 6.0 and rng.random() < P_FOUL_UP3:
                st["foul_up3"] = st.get("foul_up3", 0) + 1
                score[ball] += foul_up3(ball); T -= 2.0
            elif d == 3 and T <= 12.0:
                score[ball] += shoot(ball, "need3"); T -= SEC_QUICK
            elif 4 <= d <= FOUL_MAX + 3 and T <= win:
                score[ball] += shoot(ball, "hunt3"); T -= SEC_QUICK
            elif T <= 24.0 and not (pl.get(ball) or {}).get("no_hold"):
                st["hold"] = st.get("hold", 0) + 1
                score[ball] += shoot(ball, "hold"); T = 0
            else:
                score[ball] += shoot(ball, None); T -= SEC_TRIP
        else:
            if T <= 24.0 and not (pl.get(ball) or {}).get("no_hold"):
                st["hold"] = st.get("hold", 0) + 1
                score[ball] += shoot(ball, "hold"); T = 0
            else:
                score[ball] += shoot(ball, None); T -= SEC_TRIP
        ball = oth
    return score
