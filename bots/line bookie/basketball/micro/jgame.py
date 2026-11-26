#!/usr/bin/env python3
"""
jgame.py — POSSESSION ENGINE (Be-the-Coach core). Brain 1 as a play-by-play box-score simulator.

Plays a game possession-by-possession from real data, Monte Carlos into distributions + full
stat lines: PTS, REB, AST, STL, BLK, TO, FGM-FGA, 3PM-3PA, FTM-FTA, OR, FL. TO/FT/OR come from tov_pct, ft_rate, and oreb_pct. STL/BLK/FL come from the per-game averages stl, blk, and pf, divided by that player's own possessions (minutes/48 * pace) or by his minutes if pace is missing. No league rate. They are counted on defensive possessions (blocks on shot attempts) and do not change points. No average on the file: that cell stays blank.

v3 fixes (from the Finals forward-backtest, which came in +23.5 on totals):
  1. PLAYOFF DEFLATION — regular-season off_ratings overshoot playoff scoring. `playoff=True`
     applies the historical playoff average (NOT fit to any one series).
  2. ROTATION + MINUTES NORMALIZATION — season minutes across a 15-man roster sum to far more
     than 240, which diluted every player's usage share and leaked points to guys who don't play.
     Now: cap to a rotation (playoff ~9), normalize their minutes to the real 240, then weight.

The COACH (Brain 2) is a different policy dict handed to policy_home/policy_away. READ-ONLY.
Default head coaches on every projection: Grok (home, xai:grok) and Gork (away, xai:gork),
plus that team's assistant list from coaches/assistant_*.json. No API key: dials fail closed
to neutral and the summary still names grok and gork. Heuristic is explicit only.

Usage:
  python jgame.py --diag <team> [--roster current|historical]
  python jgame.py --game <home> <away> [--sims 10000] [--playoff] [--cup] [--rotation N|full]
                    [--roster current|historical] [--date YYYY-MM-DD] [--pre-tip]
  --cup is NBA Cup: half the playoff gap (pace 0.99, eff 0.9875), rotation cap 10.
  Rotation defaults: regular 10, cup 10, playoff 9. --rotation N overrides any mode;
  --rotation 0 (or full / all) plays the whole roster.
  Regular season is the default. Cup is opt-in unless the stored schedule row
  for that date already says NBA Cup / Emirates / in-season tournament.
  --pre-tip runs two light status checks (hour-before slot, then immediate) for
  these two teams and then the sim. It does not leave a process running.
  Default roster is current: the synced team.json list. historical keeps the
  2025-26 minutes roster (season_only stay, off_roster stay out).
"""

import os
import sys
import random
import statistics
from pathlib import Path

import jengine as sim
import narrative
import lineup_rest as LR
import oncourt as OC
import crunch as CR
import bb_roles as BR
import form as FORM
import blend as BL
import roster_adjust as RA
import style as STY
BLEND_ON = os.environ.get("KALSHI_BLEND", "1") != "0"

PLAY_TYPES = ["Transition", "Isolation", "PRBallHandler", "PRRollman", "Postup", "Spotup",
              "Handoff", "Cut", "OffScreen", "OffRebound", "Misc"]

TOV_RATE = 0.14                # 2026-10-25: was 0.13. Real 2025-26 = 14.5 TOV / 99.4 poss = 0.146 (BBRef). 0.13 left ~1 extra shot a team (FGA drifted to 89.3 vs tuner 88.1). 0.14 keeps REB on target
ASSIST_RATE = 0.637             # 2025-26: 26.7 AST / 42.0 FGM a team (NBA.com league dash)
AND1_SHARE = 0.25               # share of shooting fouls that come on a make (and-one)
FOUL_CAP = 0.40
THREE_FOUL_REL = 0.12           # a three is fouled ~1/8 as often as a two (3-shot fouls are rare)
TEAM_REB_SHARE = 0.092          # ~9% of defensive boards are TEAM rebounds (not credited
                                # to a player): 2025-26 DREB 32.4 of (47.1 opp misses - 11.4 OREB)
OREB_RATE = 0.27
LG_THREE_ATT = 0.39
TWO_PCT = 0.535
THREE_PCT = 0.365
MAKE_CAP = 0.72
FALLBACK_PACE = 99.5
FALLBACK_ORTG = 114.0

# Playoff deflation — historical average (~4.5% lower scoring), deliberately NOT fit to one
# series: Spurs-Knicks wanted ~0.91, Thunder-Spurs wanted ~0.99. 0.98 * 0.975 = 0.9555.
PLAYOFF_PACE_MULT = 0.98
PLAYOFF_EFF_MULT = 0.975
HOME_COURT_PTS = 2.6            # league-standard home edge (split +/- across the two teams)
TEAM_MINUTES = 240.0            # 5 players x 48 minutes
PLAYOFF_ROTATION = 9            # playoff rotations shorten to ~8-10
# NBA Cup is half the playoff gap from 1.0. Playoff 0.98 / 0.975 are unchanged.
# pace 1 - (1-0.98)/2 = 0.99; eff 1 - (1-0.975)/2 = 0.9875.
CUP_PACE_MULT = 1.0 - (1.0 - PLAYOFF_PACE_MULT) / 2.0
CUP_EFF_MULT = 1.0 - (1.0 - PLAYOFF_EFF_MULT) / 2.0
# Playoff caps at 9. Cup is one seat looser (10), not the uncapped regular rotation.
CUP_ROTATION = 10
# Regular season caps at 10 too (top 10 by minutes, rescaled to 240). Uncapped, every body
# on the roster drew floor time and stars ran ~4-6 min light. --rotation 0 / full = whole roster.
REGULAR_ROTATION = 10
# Starter/star minutes weighting (build_rotation). Top STAR_CORE real-data players play
# their own season MPG; regular + cup cap 38, playoff mpg x 1.06 capped 42. Bench absorbs.
STAR_WEIGHTING = os.environ.get("KALSHI_STAR_WEIGHTING", "1") != "0"
STAR_CORE = 5
DEPTH_STARTER_MIN = 24.0         # a depth-chart starter plays at least starter-ish minutes
REGULAR_MAX_MIN = 38.0
CROWD_SQUEEZE = os.environ.get("KALSHI_CROWD_SQUEEZE", "1") != "0"
DEEP_ROTATION = 12         # explicit rotation this deep = preseason-style spread
PRESEASON_ROTATION = 14    # gameflow default for Preseason games (real boxes: 13.1 men >=8 min, 14.9 played)
DEEP_MAX_MIN = 28.0
STARTER_FLEX = float(os.environ.get("KALSHI_STARTER_FLEX", "0.6"))   # starters' share of the squeeze
ROT_FLOOR = float(os.environ.get("KALSHI_ROT_FLOOR", "10"))           # under this, a bench man is cut
ROT_MIN_PLAYERS = 8
STAR_PROTECT_LO = float(os.environ.get("KALSHI_STAR_PROTECT_LO", "28"))
STAR_PROTECT_HI = float(os.environ.get("KALSHI_STAR_PROTECT_HI", "34"))
STAR_FLEX_FLOOR = float(os.environ.get("KALSHI_STAR_FLEX_FLOOR", "0"))  # >0: stars give a little too (cuts star tails; grid 2026-10-17)
PLAYOFF_MAX_MIN = 42.0
PLAYOFF_STAR_BUMP = 1.06
# On-court engine (oncourt.py): the five on the floor drive each possession; team ratings
# are a light prior. KALSHI_ONCOURT=0 falls back to the old team-anchored engine.
ONCOURT = os.environ.get("KALSHI_ONCOURT", "1") != "0"

# FOUL-OUTS + TEAM-FOUL PENALTY (2026-10-17, NBA rules). On-court engine (MC) and court.py.
#  - 6 personal fouls: the player is out for the game; the next man at his spot (nearest size
#    rank on the bench, then minutes) takes his trips.
#  - Penalty: from the 5th team foul of a quarter (4th in an OT period), or the 2nd team foul in
#    the last 2:00 of a period if not already there, a non-shooting defensive foul is 2 FTs.
#  - A player's FTA/FGA already contains his bonus trips, so shooting fouls give back
#    BONUS_FT_CARVE of it and the penalty model adds those trips explicitly.
#  - Five fouls: he plays careful (foul chance x FIVE_FOUL_CAUTION).
PENALTY_MODEL = os.environ.get("KALSHI_PENALTY", "1") != "0"
FOUL_OUT = 6
# GARBAGE TIME (2026-10-22, the owner approved): blowout -> both starting fives sit for the rest of
# regulation, bench takes the trips (same swap path as foul-outs, so minutes/box move with it).
# Trigger: lead > GT_Q4_LEAD in Q4, or > GT_Q3_LEAD in the last 4:00 of Q3. KALSHI_GARBAGE=0 turns it off.
# SCORE EFFECTS (2026-10-22, the owner approved): a team running ahead of the game's expected margin eases off and the
# trailing side presses, so trip efficiency moves against the deviation. Deviation = live margin minus the running
# mean final margin x share of regulation played, so mean margins / win direction stay put; only the spread narrows.
SCORE_EFF_K = float(os.environ.get("KALSHI_SCORE_EFF_K", "0.0035"))
# 2026-10-30 (The owner greenlit): mandatory TV timeouts + bad-defense stretches (oncourt engine).
# Timeouts: NBA rule, first dead ball under 7:00 and under 3:00 of each quarter (approximated as the first
# trip past 5/12 and 9/12 of the quarter). Effect: momentum reset (any active defensive lapse ends) + a short
# rest bump for the next trip of each side (TO_REST_EFF). Lapses: stochastic "bad defense" stretches -- a defense
# enters a lapse with LAPSE_P per opponent trip, lasting LAPSE_LEN_MIN..MAX opponent trips, opponent eff x(1+LAPSE_B).
# Outside a lapse eff is scaled down so the expected eff is unchanged (totals/margins neutral).
# Calibration target: ~1.5 runs of 10+ unanswered points per game (both teams; 2024-25 PBP, The F5 / Fertel 2023-24 ~1.0).
TIMEOUTS_ON = os.environ.get("KALSHI_TV_TIMEOUTS", "1") != "0"
TO_REST_EFF = float(os.environ.get("KALSHI_TO_REST_EFF", "1.01"))
LAPSES_ON = os.environ.get("KALSHI_DEF_LAPSES", "1") != "0"
LAPSE_P = float(os.environ.get("KALSHI_LAPSE_P", "0.015"))
LAPSE_B = float(os.environ.get("KALSHI_LAPSE_B", "0.25"))
LAPSE_LEN_MIN, LAPSE_LEN_MAX = 3, 6
SCORE_EFF_CAP = 25.0
GARBAGE_TIME = os.environ.get("KALSHI_GARBAGE", "1") != "0"
GT_Q4_LEAD = 20
GT_Q4_X = 3.0 + 6.0 / 12.0       # 6:00 left in Q4 (2026-10-22 tighten)
GT_Q3_LEAD = 30
GT_LATE_Q3_X = 2.0 + 10.0 / 12.0  # 2:00 left in Q3: only truly huge leads
PENALTY_FOULS = 5
PENALTY_FOULS_OT = 4
LAST2_FOULS = 2
LAST2_FRAC_REG = 10.0 / 12.0    # last 2:00 of a 12:00 quarter
LAST2_FRAC_OT = 3.0 / 5.0       # last 2:00 of a 5:00 OT
BONUS_NONSHOOT = float(os.environ.get("KALSHI_BONUS_NONSHOOT", "0.40"))
BONUS_FT_CARVE = float(os.environ.get("KALSHI_BONUS_CARVE", "0.15"))
FIVE_FOUL_CAUTION = 0.4          # 5 fouls: foul chance x this (he plays careful / sits)
FOUR_FOUL_CAUTION = 0.75         # 4 fouls: x this


class TeamFouls:
    """One defense's team fouls for the current period (quarter or OT)."""
    __slots__ = ("period", "n", "l2")

    def __init__(self):
        self.period, self.n, self.l2 = None, 0, 0

    def add(self, k, period, last2, ot):
        """k new fouls this trip -> how many of them came with the offense in the bonus."""
        if period != self.period:
            self.period, self.n, self.l2 = period, 0, 0
        thr = PENALTY_FOULS_OT if ot else PENALTY_FOULS
        pen = 0
        for _ in range(int(round(k or 0))):     # box stats are floats in court.py
            if self.n >= thr - 1 or (last2 and self.l2 >= LAST2_FOULS - 1):
                pen += 1
            self.n += 1
            if last2:
                self.l2 += 1
        return pen


def bonus_trip(L, off_stats, rng):
    """Two free throws for a non-shooting foul in the penalty. The fouled man is drawn by
    usage among the five on the floor. No FGA. Returns points."""
    names, cum = L.get("sh") or (None, None)
    if not names:
        return 0
    who = _pick(names, cum, rng.random())
    ftp = (L.get("ft_pct") or {}).get(who) or LG_FT_PCT_DEFAULT
    s = off_stats[who]
    pts = 0
    for _ in range(2):
        s["fta"] += 1
        if rng.random() < ftp:
            s["ftm"] += 1; s["pts"] += 1; pts += 1
    return pts


LG_FT_PCT_DEFAULT = 0.78


def replacement_five(five, out, roster, rank, gmin):
    """Swap each fouled-out man in `five` for the next body at his spot: nearest size rank among
    the bench (not in the five, not fouled out, has minutes), then most minutes."""
    if not out or not any(n in out for n in five):
        return tuple(five)
    cur = list(five)
    for j, nm in enumerate(cur):
        if nm not in out:
            continue
        cand = [p for p in roster if p not in cur and p not in out and gmin.get(p, 0) > 0] or \
               [p for p in roster if p not in cur and p not in out]
        if not cand:
            continue
        r0 = rank.get(nm, 2.0)
        cur[j] = min(cand, key=lambda p: (abs(rank.get(p, 2.0) - r0), -gmin.get(p, 0)))
    return tuple(cur)


def parse_rotation(v):
    """CLI value -> rotation cap. 'full' / 'all' / 0 -> 0 (whole roster); N -> N; junk -> None (mode default)."""
    s = str(v).strip().lower()
    if s in ("full", "all"):
        return 0
    try:
        n = int(s)
    except ValueError:
        return None
    return n if n > 0 else 0

# Set KALSHI_INCLUDE_OFF_ROSTER=1 to load players roster_repair flagged as not-on-this-team
# for the season. Default off. Honored only for roster='historical'. A current game uses
# the synced team.json roster instead, so this env var cannot pull departed players back in.
INCLUDE_OFF_ROSTER = os.environ.get("KALSHI_INCLUDE_OFF_ROSTER", "") not in ("", "0", "false")

# Current-roster player with no rate stats. Low minutes so they cannot take a star's
# spot; usage is replacement level, not an invented 30% USG.
REPLACEMENT_USG = 0.12
REPLACEMENT_TS = 0.54
REPLACEMENT_REB = 0.05
REPLACEMENT_AST = 0.05
REPLACEMENT_MIN = 4.0

# ── FIDELITY (2026-10-17) ────────────────────────────────────────────────────
# 1) DERIVED RATES. A current-roster player with real ESPN averages but no stats.nba.com
#    advanced block used to get the generic stand-in above. Now his rates are derived from
#    his own averages: NBA rate = K * per-minute stat. K fit on 524 2025-26 players that have
#    both (MAE: usg .005, reb .003, oreb .005, dreb .008, ast .010, tov% 0.8). TS is exact
#    (PTS / 2(FGA+.44FTA)). Shrunk toward the stand-in by minutes played (M / (M + 150)).
DERIVE_K = {"usg": 0.4116, "reb": 0.4791, "oreb": 0.9265, "dreb": 0.9587, "ast": 1.4620, "tov": 0.7952}
DERIVE_MIN_GP = 3
DERIVE_PRIOR_MIN = 150.0
# 2) ESTIMATED rookies / two-ways (rookie_estimates.py -> data\estimates). Flagged "estimated".
# 3) SHOT SPLIT. Shooting zones (fallback: season 3P% / 2P%) split a player's make rate
#    between 3s and 2s. Normalised so his expected points per shot is unchanged: TS and the
#    team anchor stay exactly where they were; only the 3PM/2PM mix in the box moves.
SPLIT_PRIOR_ATT = 150.0
SPLIT_BOUNDS = (0.80, 1.20)
# 4) ASSISTED SHARE. Catch-and-shoot vs pull-up share tilts how often HIS makes are assisted.
#    Shot-weighted mean is 1.0 per side, so team assists are unchanged.
AST_TILT, AST_BOUNDS = 0.6, (0.70, 1.30)
# 5) HOME/ROAD. Per-minute scoring split tilts his shot share at home vs on the road.
#    Shrunk by games (g / (g + 30)), bounded, re-normalised inside the team (no total change;
#    the team home edge is still HOME_COURT_PTS).
HA_PRIOR_GP, HA_BOUNDS = 30.0, (0.93, 1.07)
_ESTIMATES = None


MODEL_WARNINGS = {}     # 2026-11-13: model settings that failed to load (sim ran on defaults); read by the heartbeat


def _model_warn(kind, ex):
    """A model-settings load failed: the sim runs on defaults. Log it loudly (stderr + basketball\\logs\\
    model_settings_warnings.jsonl + Line Bookie anomaly bus when the bookie is loaded). Never raises."""
    msg = f"{type(ex).__name__}: {str(ex)[:200]}"
    MODEL_WARNINGS[kind] = {"error": msg, "at": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
                            "effect": "sim running on built-in defaults"}
    try:
        sys.stderr.write(f"WARNING jgame {kind} failed ({msg}): sim running on built-in defaults\n")
    except Exception:                                # noqa: BLE001
        pass
    try:
        import json as _json
        from pathlib import Path as _Path
        p = _Path(__file__).resolve().parents[1] / "logs" / "model_settings_warnings.jsonl"
        if os.environ.get("LB_TEST_SANDBOX") == "1" and os.environ.get("LB_TEST_SANDBOX_DIR"):
            p = _Path(os.environ["LB_TEST_SANDBOX_DIR"]) / "model_settings_warnings.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps(dict(MODEL_WARNINGS[kind], kind=kind)) + "\n")
    except Exception:                                # noqa: BLE001
        pass
    try:
        lb = sys.modules.get("line_bookie")
        if lb is not None and hasattr(lb, "lb_anomaly"):
            lb.lb_anomaly("model_settings_defaults", "warn", f"basketball {kind} failed ({msg}); sim running on built-in defaults",
                          expected=f"{kind} loaded", observed="defaults in use", entity=f"jgame:{kind}")
    except Exception:                                # noqa: BLE001
        pass


def _estimates():
    global _ESTIMATES
    if _ESTIMATES is None:
        try:
            import rookie_estimates as _RE
            _ESTIMATES = _RE.load()
        except Exception as ex:                      # noqa: BLE001
            _model_warn("rookie_estimates", ex)
            _ESTIMATES = {}
    return _ESTIMATES


def _derive_rates(ss, prior_min=None, min_gp=None):
    """ESPN averages -> advanced-style rates, or None when the sample is too thin.
    prior_min / min_gp: blend.py's current-season rows pass 0 / 1 - the shrink there is
    toward the player's own prior (blend_rows), not toward the replacement stand-in."""
    prior_min = DERIVE_PRIOR_MIN if prior_min is None else prior_min
    min_gp = DERIVE_MIN_GP if min_gp is None else min_gp
    avg = ss.get("averages") or {}
    esp = ss.get("espn_reported") or {}
    mn, gp = _f(avg.get("min")), _f(avg.get("gp")) or _f(ss.get("gp"))
    fga, fta, tov, pts = (_f(avg.get(k)) for k in ("fga", "fta", "tov", "pts"))
    if not mn or mn <= 0 or not gp or gp < min_gp or fga is None or fta is None or tov is None:
        return None
    w = (gp * mn) / (gp * mn + prior_min)
    sh = lambda v, prior: w * v + (1 - w) * prior
    used = fga + 0.44 * fta + tov
    out = {"usg_pct": sh(DERIVE_K["usg"] * used / mn, REPLACEMENT_USG),
           "ts_pct": sh(pts / (2 * (fga + 0.44 * fta)), REPLACEMENT_TS) if (fga + 0.44 * fta) > 0 and pts is not None else REPLACEMENT_TS,
           "reb_pct": sh(DERIVE_K["reb"] * (_f(avg.get("reb")) or 0.0) / mn, REPLACEMENT_REB),
           "ast_pct": sh(DERIVE_K["ast"] * (_f(avg.get("ast")) or 0.0) / mn, REPLACEMENT_AST),
           "tov_pct": (DERIVE_K["tov"] * 100 * tov / used) if used > 0 else None}
    if _f(esp.get("oreb")) is not None:
        out["oreb_pct"] = sh(DERIVE_K["oreb"] * _f(esp.get("oreb")) / mn, 0.025)
    if _f(esp.get("dreb")) is not None:
        out["dreb_pct"] = sh(DERIVE_K["dreb"] * _f(esp.get("dreb")) / mn, 0.08)
    out["_derived_minutes"] = round(gp * mn)
    return out


def _shot_split(ss, avg, tas):
    """(m3, m2) make-rate multipliers from zones (fallback averages), EV-neutral at his tas."""
    zones = (ss.get("shooting") or {}).get("zones") or {}
    gp = _f(avg.get("gp")) or 0.0
    a3 = m3 = a2 = m2 = 0.0
    src = None
    if zones:
        for z, v in zones.items():
            if not isinstance(v, dict):
                continue
            fga_z, fgm_z = _f(v.get("fga")) or 0.0, _f(v.get("fgm")) or 0.0
            if "3" in z:
                a3 += fga_z; m3 += fgm_z
            elif "Backcourt" not in z:
                a2 += fga_z; m2 += fgm_z
        src = "zones"
    if a3 + a2 <= 0:
        tpa, tpm, fga, fgm = (_f(avg.get(k)) for k in ("tpa", "tpm", "fga", "fgm"))
        if not fga or tpa is None or tpm is None or fgm is None:
            return 1.0, 1.0, None
        a3, m3, a2, m2 = tpa, tpm, max(0.0, fga - tpa), max(0.0, fgm - tpm)
        src = "averages"
    A3, A2 = a3 * gp, a2 * gp                        # season attempts (zones are per game)
    p3 = ((m3 * gp) + SPLIT_PRIOR_ATT * THREE_PCT) / (A3 + SPLIT_PRIOR_ATT)
    p2 = ((m2 * gp) + SPLIT_PRIOR_ATT * TWO_PCT) / (A2 + SPLIT_PRIOR_ATT)
    r3, r2 = p3 / THREE_PCT, p2 / TWO_PCT
    t = tas if tas is not None else LG_THREE_ATT
    base = t * 3 * THREE_PCT + (1 - t) * 2 * TWO_PCT
    split = t * 3 * THREE_PCT * r3 + (1 - t) * 2 * TWO_PCT * r2
    f = base / split if split > 0 else 1.0
    lo, hi = SPLIT_BOUNDS
    return _clampf(r3 * f, lo, hi), _clampf(r2 * f, lo, hi), src


def _assist_index(ss, avg):
    sh = ss.get("shooting") or {}
    cs, pu = sh.get("catch_shoot") or {}, sh.get("pull_up") or {}
    fga = _f(avg.get("fga"))
    if not fga or fga <= 0 or (not cs and not pu):
        return None
    return ((_f(cs.get("fga")) or 0.0) - (_f(pu.get("fga")) or 0.0)) / fga


def _home_road(derived, avg):
    hs, rs = derived.get("home_split") or {}, derived.get("road_split") or {}
    pts, mn = _f(avg.get("pts")), _f(avg.get("min"))
    if not pts or not mn or mn <= 0:
        return None
    base = pts / mn
    out = {}
    lo, hi = HA_BOUNDS
    for tag, s in (("home", hs), ("road", rs)):
        p, m, g = _f(s.get("pts")), _f(s.get("min")), _f(s.get("gp")) or 0.0
        if p is None or not m or m <= 0 or base <= 0:
            out[tag] = 1.0
            continue
        w = g / (g + HA_PRIOR_GP)
        out[tag] = round(_clampf(1.0 + w * ((p / m) / base - 1.0), lo, hi), 4)
    return out


# ── BRAIN 2 DIALS ────────────────────────────────────────────────────────────
# Brain 2 (the LLM coach) never invents numbers. It may only MULTIPLY Brain 1's
# data-derived quantities, inside hard bounds enforced here. If the LLM returns
# garbage or nothing, every dial falls back to 1.0 and the engine is unchanged.
GAME_DIAL_BOUNDS = {
    "pace_mult":       (0.90, 1.10),
}
SIDE_DIAL_BOUNDS = {
    "eff_mult":        (0.94, 1.06),
    # YOUR defense, applied to THEIR offense. Until now a coach could only dial his own
    # scoring, so "tighten up defensively" - half of coaching - was not expressible at all.
    # >1 means you get stops; the opponent's target PPP is divided by it.
    "def_mult":        (0.94, 1.06),
    "three_rate_mult": (0.80, 1.25),
    "tov_mult":        (0.85, 1.15),
    "oreb_mult":       (0.85, 1.15),
}
# Per play type, multiplies how often that action is called. Renormalized after, so this is
# a MIX shift, not free possessions. Leaning on a 1.26-PPP roll man instead of an 0.88-PPP
# ball handler is a real, data-derived gain - and it is capped by how good that team's plays
# actually are, so a coach still cannot invent points.
PLAY_DIAL_BOUNDS = (0.40, 2.00)

PLAYER_DIAL_BOUNDS = {
    "usage_mult":      (0.60, 1.40),
    "min_mult":        (0.00, 1.50),   # 0.0 = ruled out
}


def _nkey(s):
    return "".join(ch for ch in str(s).lower() if ch.isalnum())


def _clampf(v, lo, hi, default=1.0):
    v = _f(v)
    if v is None:
        return default
    return max(lo, min(hi, v))


def _clamp_side(d):
    d = d if isinstance(d, dict) else {}
    out = {k: _clampf(d.get(k), lo, hi) for k, (lo, hi) in SIDE_DIAL_BOUNDS.items()}
    raw_pm = d.get("play_mix")
    raw_pm = raw_pm if isinstance(raw_pm, dict) else {}
    lo, hi = PLAY_DIAL_BOUNDS
    out["play_mix"] = {str(k): _clampf(v, lo, hi) for k, v in raw_pm.items()
                       if _f(v) is not None}
    for pk, (lo, hi) in PLAYER_DIAL_BOUNDS.items():
        raw = d.get(pk)
        raw = raw if isinstance(raw, dict) else {}
        out[pk] = {_nkey(n): _clampf(v, lo, hi) for n, v in raw.items()
                   if _f(v) is not None}
    return out


def clamp_dials(dials):
    """Validate + hard-clamp whatever Brain 2 handed us. Never raises."""
    dials = dials if isinstance(dials, dict) else {}
    game = dials.get("game")
    game = game if isinstance(game, dict) else {}
    return {
        "game": {k: _clampf(game.get(k), lo, hi) for k, (lo, hi) in GAME_DIAL_BOUNDS.items()},
        "home": _clamp_side(dials.get("home")),
        "away": _clamp_side(dials.get("away")),
    }


def _pmult(table, name, default=1.0):
    return table.get(_nkey(name), default) if table else default


def dials_active(D):
    """True if any clamped dial actually moves something (for logging/A-B)."""
    if any(abs(v - 1.0) > 1e-9 for v in D["game"].values()):
        return True
    for side in ("home", "away"):
        for k, v in D[side].items():
            if isinstance(v, dict):
                if any(abs(x - 1.0) > 1e-9 for x in v.values()):
                    return True
            elif abs(v - 1.0) > 1e-9:
                return True
    return False


DEFAULT_HOME_COACH = "xai:grok"
DEFAULT_AWAY_COACH = "xai:gork"


def _coach_label(spec):
    """'xai:gork' -> 'gork'. 'xai' -> 'grok'. 'heuristic' stays heuristic. off -> None."""
    if not spec or spec == "off":
        return None
    if spec == "heuristic" or str(spec).startswith("heuristic"):
        return "heuristic"
    if ":" in str(spec):
        return str(spec).split(":", 1)[1]
    return "grok"


def resolve_head_coaches(home_folder, away_folder, *, home_spec=DEFAULT_HOME_COACH,
                         away_spec=DEFAULT_AWAY_COACH, model=None, use_cache=True,
                         playoff=False, cup=False, rotation=None,
                         home_out=None, away_out=None, rest=None, game_date=None,
                         sim_expectation=None):
    """Ask the home and away head coaches for dials. Never raises.

    Default specs are xai:grok (home) and xai:gork (away). A live model call happens only
    when that provider has an API key and the call succeeds. No key, import failure, or
    any error: existing clamp fail-closed (every multiplier 1.0). The sim still runs.
    The summary still names those coaches. Heuristic dials are used only when the spec
    is explicitly 'heuristic' — they are not swapped in under Grok or Gork's name.
    Nothing here invents a dial.

    Each side's packet includes staff.pregame_desk, whose bench_staff list is the real
    assistant coaches on disk (empty list if that team has none). Assistants do not set dials.
    """
    import staff as STAFF
    info = {
        "home_coach": _coach_label(home_spec),
        "away_coach": _coach_label(away_spec),
        "home_coach_spec": home_spec,
        "away_coach_spec": away_spec,
        "home_staff": STAFF.assistants(home_folder),
        "away_staff": STAFF.assistants(away_folder),
        "coach_fail_closed": False,
        "coach_errors": {},
        "coach_note": (
            "Head coaches are the named specs (default Grok home, Gork away). "
            "Dials are the model's only when that provider has an API key. "
            "No key or any failure fail-closes to neutral dials. "
            "Heuristic is not substituted. No dial is invented."
        ),
    }
    try:
        import brain2
    except ImportError as e:
        info["coach_fail_closed"] = True
        info["coach_errors"] = {"home": str(e), "away": str(e)}
        return clamp_dials(None), info

    try:
        pkt = brain2.build_packet(
            home_folder, away_folder, playoff=playoff, cup=cup,
            rotation=rotation, roster="current",
            home_out=home_out, away_out=away_out, rest=rest,
            game_date=game_date, sim_expectation=sim_expectation)
    except Exception as e:  # noqa: BLE001 - a bad packet must not kill the sim
        info["coach_fail_closed"] = True
        info["coach_errors"] = {"home": f"packet: {e}", "away": f"packet: {e}"}
        return clamp_dials(None), info

    dials = {"game": {}, "home": {}, "away": {}}
    paces = []
    for side, folder, opp, spec in (
            ("home", home_folder, away_folder, home_spec),
            ("away", away_folder, home_folder, away_spec)):
        if not spec or spec == "off":
            info["coach_errors"][side] = "off"
            continue
        side_pkt = dict(pkt)
        side_pkt["you_are_coaching"] = folder
        side_pkt["your_staff"] = STAFF.pregame_desk(folder, opp) or {"bench_staff": []}
        if spec == "heuristic":
            D = clamp_dials(brain2.heuristic_dials(side_pkt))
        else:
            D, meta = brain2.get_dials(
                side_pkt, spec=spec, model=model, use_cache=use_cache, side=side)
            err = meta.get("error")
            info["coach_errors"][side] = err
            info.setdefault("coach_calls", {})[side] = {
                "error": err,
                "hard_fail": bool(meta.get("hard_fail")),
                "model": meta.get("model"),
                "seconds": meta.get("seconds"),
                "cached": meta.get("cached"),
                "called": meta.get("called"),
                "reasoning": meta.get("reasoning"),
            }
            if err:
                info["coach_fail_closed"] = True
                if meta.get("hard_fail"):
                    info["hard_fail"] = True
        dials[side] = D.get(side) or {}
        pm = (D.get("game") or {}).get("pace_mult")
        if pm is not None:
            paces.append(pm)
    if paces:
        dials["game"]["pace_mult"] = sum(paces) / len(paces)
    return clamp_dials(dials), info


def _f(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return None


def _rate(x):
    x = _f(x)
    if x is None:
        return None
    return x / 100.0 if x > 1.5 else x


# ── load ─────────────────────────────────────────────────────────────────────
def _synced_roster_keys(team_json_path) -> set:
    """Names and slugs on the synced team.json roster. Floor for a current game."""
    data = sim._load_json(team_json_path, default={})
    keys = set()
    for r in data.get("roster") or []:
        if isinstance(r, dict):
            for fld in ("name", "slug"):
                if r.get(fld):
                    keys.add(_nkey(r[fld]))
        elif r:
            keys.add(_nkey(r))
    return keys


def _on_synced_roster(player, keys) -> bool:
    if not keys:
        return False
    for fld in ("name", "slug"):
        if player.get(fld) and _nkey(player[fld]) in keys:
            return True
    return False



def _attach_def_counts(row, avg, file_minutes, pace):
    """Per-game stl/blk/pf -> a rate using only this player's file.

    Divisor is his own possessions, minutes/48 * pace, when both are on the
    file. If pace is missing and minutes are present, the divisor is minutes.
    No league rate is invented. A missing average, or an average with no
    divisor, stays unset and the box cell is left blank.
    """
    minutes = _f(file_minutes)
    pace = _f(pace)
    if minutes and minutes > 0 and pace and pace > 0:
        kind, div = "poss", minutes / 48.0 * pace
    elif minutes and minutes > 0:
        kind, div = "min", minutes
    else:
        kind, div = None, None
    for src, key in (("stl", "stl"), ("blk", "blk"), ("pf", "fl")):
        pg = _f(avg.get(src)) if isinstance(avg, dict) else None
        row[f"{key}_pg"] = pg
        if pg is None or kind is None:
            row[f"{key}_div_kind"] = None
            row[f"{key}_div"] = None
        else:
            row[f"{key}_div_kind"] = kind
            row[f"{key}_div"] = div


def _event_prob(player, key, minute_share, n_poss=None, sec_per_poss=None, scale=1.0):
    kind = player.get(f"{key}_div_kind")
    div = player.get(f"{key}_div") or 0.0
    pg = player.get(f"{key}_pg")
    if pg is None or not kind or div <= 0:
        return None
    if kind == "poss":
        p = (float(pg) / float(div)) * float(minute_share)
    elif sec_per_poss is not None:
        p = (float(pg) / float(div)) * (float(sec_per_poss) / 60.0)
    elif n_poss:
        p = (float(pg) / float(div)) * (float(minute_share) * 48.0) / float(n_poss)
    else:
        return None
    if p <= 0:
        return None
    return p * float(scale)


def credit_def(rng, players, stats, keys, minute_share_of, n_poss=None,
               sec_per_poss=None, scale=1.0):
    """Count STL/BLK/FL for the defense. Does not touch points, makes, or turnovers.

    rng must not be the scoring RNG. Draws on that stream would move the score.
    """
    for p in players:
        name = p.get("name")
        if not name or name not in stats:
            continue
        share = minute_share_of(p)
        for key in keys:
            pr = _event_prob(p, key, share, n_poss=n_poss,
                             sec_per_poss=sec_per_poss, scale=scale)
            if pr is None:
                continue
            if pr >= 1.0 or rng.random() < pr:
                stats[name][key] += 1



def _def_plan(roster, n_poss, keys, scale=1.0):
    """Fixed per-possession probabilities. Built once so the sim loop does not recompute them."""
    plan = []
    for pl in roster:
        name = pl.get("name")
        share = (pl.get("gmin") or 0.0) / 48.0
        if not name or share <= 0:
            continue
        for key in keys:
            pr = _event_prob(pl, key, share, n_poss=n_poss, scale=scale)
            if pr is None:
                continue
            plan.append((name, key, 1.0 if pr >= 1.0 else pr))
    return plan


def _roll_def(rng, plan, stats, skip=None):
    for name, key, pr in plan:
        if skip and name in skip:
            continue
        if pr >= 1.0 or rng.random() < pr:
            stats[name][key] += 1


def _def_event_summary(sides):
    blank, unscaled = [], []
    for team, roster in sides:
        for p in roster:
            miss, uns = [], []
            for key, label in (("stl", "STL"), ("blk", "BLK"), ("fl", "FL")):
                if p.get(f"{key}_pg") is None:
                    miss.append(label)
                elif not p.get(f"{key}_div_kind"):
                    uns.append(label)
            if miss:
                blank.append({"team": team, "name": p["name"], "blank": miss})
            if uns:
                unscaled.append({"team": team, "name": p["name"], "blank": uns})
    return {
        "credited_inside_possession": True,
        "points_unchanged": True,
        "method": (
            "per-game averages stl, blk, pf divided by this player's possessions "
            "(minutes/48 * advanced.pace) when both are on the file, else by his minutes. "
            "No league rate. Steals and fouls on each defensive possession; blocks only on "
            "shot attempts, scaled so the turnover share does not shrink the count. "
            "Separate RNG from scoring, so team points do not move."
        ),
        "blank": blank,
        "unscaled": unscaled,
    }


def _player_from_file(p, *, baseline=False, derived_rates=None, est=None):
    """Map a player file onto the scalars build_side reads.

    baseline=True is the marked low-minute replacement for a current-roster player
    who has no rate stats. It does not invent star usage.
    """
    nm = p.get("name")
    ss = p.get("season_stats") or {}
    adv = ss.get("advanced") or {}
    avg = ss.get("averages") or {}
    derived = ss.get("derived") or {}
    dists = derived.get("distributions") or {}
    rates_from = "nba_advanced"
    real_avg = avg if isinstance(avg, dict) else {}
    if derived_rates and not baseline:
        adv = dict(adv)
        adv.update({k: v for k, v in derived_rates.items() if not k.startswith("_")})
        rates_from = "espn_averages_derived"
    elif est and not baseline:
        adv = {"usg_pct": est.get("usg"), "ts_pct": est.get("ts"), "reb_pct": est.get("reb"),
               "ast_pct": est.get("ast"), "tov_pct": est.get("tov_pct"),
               "oreb_pct": est.get("oreb"), "dreb_pct": est.get("dreb")}
        avg = {"min": est.get("min"), "ft_pct": est.get("ft_pct"),
               "stl": est.get("stl_pg"), "blk": est.get("blk_pg"), "pf": est.get("pf_pg")}
        derived = {"ft_rate": est.get("ft_rate")}
        dists = {"fga": {"mean": 1.0}, "tpa": {"mean": est.get("tas")}}
        rates_from = "estimated:" + str(est.get("source"))
    usg = _rate(adv.get("usg_pct"))
    minutes = (dists.get("min") or {}).get("mean")
    if minutes is None and isinstance(avg, dict):
        minutes = avg.get("min") or avg.get("minutes")
    minutes = _f(minutes)
    file_minutes = minutes
    fga_m = (dists.get("fga") or {}).get("mean")
    tpa_m = (dists.get("tpa") or {}).get("mean")
    tas = (tpa_m / fga_m) if (fga_m and tpa_m is not None and fga_m > 0) else None
    if baseline or not usg:
        usg = REPLACEMENT_USG
        ts = REPLACEMENT_TS
        reb = REPLACEMENT_REB
        ast = REPLACEMENT_AST
        minutes = REPLACEMENT_MIN
        tas_v = LG_THREE_ATT
        used_baseline = True
    else:
        ts = _rate(adv.get("ts_pct"))
        reb = _rate(adv.get("reb_pct")) or 0.0
        ast = _rate(adv.get("ast_pct")) or 0.0
        if not minutes or minutes <= 0:
            minutes = REPLACEMENT_MIN
        tas_v = min(0.95, tas) if tas is not None else LG_THREE_ATT
        used_baseline = False
        # Zone FGA on local playbooks is per-game. Do not apply a new unvalidated
        # tas shrink from raw per-game totals; _shot_split already uses zones*GP.
    if used_baseline:
        tov_r = oreb_r = dreb_r = ft_r = ftp = None
    else:
        # Rates only. Season averages are not copied onto the box score.
        tov_r = _rate(adv.get("tov_pct"))
        oreb_r = _rate(adv.get("oreb_pct"))
        dreb_r = _rate(adv.get("dreb_pct"))
        ft_r = _rate(derived.get("ft_rate"))
        ftp = _rate(avg.get("ft_pct")) if isinstance(avg, dict) else None
    row = {
        "name": nm, "nba_id": p.get("nba_player_id"), "ppg": _f(real_avg.get("pts")), "usg": usg, "ts": ts, "reb": reb, "ast": ast,
        "min": minutes or 0.0, "tas": tas_v,
        "file_min": file_minutes, "drtg": _f(adv.get("def_rating")),
        "tov": tov_r, "oreb": oreb_r, "dreb": dreb_r,
        "ft_rate": ft_r, "ft_pct": ftp,
        # PASS-THROUGH FIELDS - carried, not consumed here.
        "position": (p.get("position") or "").strip() or None,
        "role": p.get("role"),
        "matchup_history": p.get("matchup_history") or [],
        "shooting": ss.get("shooting") or {},
        "rates_from": "replacement" if used_baseline else rates_from,
    }
    # Synergy play types = tendencies (frequency) + per-play efficiency (oncourt.play_shooters)
    _pt = (p.get("note_card") or {}).get("play_types") or {}
    if _pt and not used_baseline:
        row["pt_freq"] = {t: _f(v.get("poss_pct")) or 0.0 for t, v in _pt.items()}
        row["pt_ppp"] = {t: _f(v.get("ppp")) for t, v in _pt.items() if _f(v.get("ppp")) is not None}
        row["pt_n"] = {t: (_f(v.get("poss")) or 0.0) * (_f(v.get("gp")) or 0.0) for t, v in _pt.items()}
        row["pt_total"] = sum(row["pt_n"].values())
    if est and not used_baseline:
        row["estimated"] = True
        row["baseline_note"] = (f"ESTIMATED from {est.get('source')} {est.get('season') or ''} "
                                f"({est.get('slot')}); not NBA stats").replace("  ", " ")
    if not used_baseline:
        s3, s2, ssrc = _shot_split(ss, real_avg, tas_v)
        row["split3"], row["split2"], row["split_from"] = s3, s2, ssrc
        try:
            import shot_context as _SHC
            row["shot_context"] = _SHC.inspect_player(dict(p or {}, season_stats=ss) if isinstance(p, dict) else ss)
            row["tas_source"] = ss.get("_tas_source") or row.get("shot_context", {}).get("zones", {}).get("source") or "averages_or_league"
        except Exception:
            row["shot_context"] = {"available": [], "unavailable": ["per_shot_loc_x", "shot_clock", "closest_defender_distance"],
                                   "completeness": "season_zones_only_not_360"}
        row["ast_idx"] = _assist_index(ss, real_avg)
        row["home_road"] = _home_road(ss.get("derived") or {}, real_avg)
    _attach_def_counts(row, avg if isinstance(avg, dict) else {}, file_minutes, _f(adv.get("pace")))
    oo = ss.get("on_off") if isinstance(ss.get("on_off"), dict) else {}
    on_share = _f(oo.get("on_share"))
    if used_baseline and on_share and on_share > 0:
        share_min = on_share * TEAM_MINUTES
        if share_min > (row["min"] or 0):
            row["min"] = share_min
            row["minutes_from"] = "on_off_share"
            row["baseline_note"] = (
                "no rate stats; minutes from on/off on_share, usage stays replacement 0.12"
            )
    if used_baseline:
        row["baseline"] = "replacement"
        if "baseline_note" not in row:
            row["baseline_note"] = "no rate stats; low-minute replacement, not star usage"
    row["age"] = _f(p.get("age"))
    row["on_share"] = on_share
    det = p.get("injury_detail") if isinstance(p.get("injury_detail"), dict) else {}
    row["injury_status"] = p.get("injury_status")
    row["injury_detail"] = {k: det.get(k) for k in ("status", "type", "detail", "comment") if det.get(k)}
    if isinstance(p.get("game_logs"), list):
        row["game_logs"] = p.get("game_logs")
    if p.get("nba_player_id") and not row.get("nba_id"):
        row["nba_id"] = p.get("nba_player_id")
    return row


def _row_for(p, folder, stem, current=False):
    """(row, kind, est): kind = advanced | derived | estimated | baseline.
    current=True (this season's partial line): derive without the stand-in shrink, no estimate."""
    ss = p.get("season_stats") or {}
    if _rate((ss.get("advanced") or {}).get("usg_pct")):
        return _player_from_file(p, baseline=False), "advanced", None
    dr = _derive_rates(ss, prior_min=0.0, min_gp=1) if current else _derive_rates(ss)
    if current:
        return ((_player_from_file(p, derived_rates=dr), "derived", None) if dr
                else (None, "baseline", None))
    if dr:
        return _player_from_file(p, derived_rates=dr), "derived", None
    est = _estimates().get(f"{folder}/{stem}")
    if est:
        return _player_from_file(p, est=est), "estimated", est
    return _player_from_file(p, baseline=True), "baseline", None


def load_playbook(folder: str, roster: str = "current") -> dict:
    """Load one team. roster='current' (default) floors the list on team.json.

    current: drop anyone not on the synced roster, including season_only players who
    played 2025-26 and have since left. off_roster arrivals who ARE on team.json stay
    even with no 2025-26 minutes for this team. No rate stats -> replacement baseline.
    historical: the 2025-26 minutes roster. season_only stay. off_roster stay out
    unless KALSHI_INCLUDE_OFF_ROSTER is set. Player files are never deleted.
    """
    mode = roster if roster in ("current", "historical") else "current"
    pdir = sim.team_dir(folder)
    off = sim._load_json(pdir / "playbook" / "offensive_scheme.json", default={})
    deff = sim._load_json(pdir / "playbook" / "defensive_scheme.json", default={})
    pace = _f(off.get("pace"))
    off_rating = _f(off.get("off_rating"))
    off_freq, off_ppp = {}, {}
    for t, v in (off.get("play_type_frequency") or {}).items():
        if isinstance(v, dict):
            if v.get("poss_pct") is not None:
                off_freq[t] = _f(v.get("poss_pct"))
            if v.get("ppp") is not None:
                off_ppp[t] = _f(v.get("ppp"))
    def_ppp = {}
    for t, v in (deff.get("opponent_play_types") or {}).items():
        if isinstance(v, dict) and v.get("ppp") is not None:
            def_ppp[t] = _f(v.get("ppp"))
    # what opponents RUN against this defense (share of their possessions), main + extra
    # play types; style.py uses it for the defense-allowed mix tilt and the transition pace term
    def_freq = {}
    for src in (deff.get("opponent_play_types_extra") or {}, deff.get("opponent_play_types") or {}):
        for t, v in src.items():
            if isinstance(v, dict) and v.get("poss_pct") is not None:
                def_freq[t] = _f(v.get("poss_pct"))
    players = []
    skipped_off_roster = []
    season_only_dropped = []
    replacement_baseline = []
    derived_rates, estimated = [], []
    plr = pdir / "players"
    team_blob = sim._load_json(pdir / "team.json", default={})
    if not isinstance(team_blob, dict):
        team_blob = {}
    roster_keys = _synced_roster_keys(pdir / "team.json") if mode == "current" else set()
    ovr = RA.team_overrides(folder) if mode == "current" else {}
    files = [(pf, sim._load_json(pf, default={})) for pf in sorted(plr.glob("*.json"))] if plr.exists() else []
    if mode == "current":                           # 2026-10-26 live injury report (injury_sync.py), in memory only
        try:
            import injury_sync as IS
            ovr = IS.merge_live(folder, dict(ovr), {pj.get("name"): pj.get("injury_status") for _, pj in files
                                                    if isinstance(pj, dict) and pj.get("name")})
            _lv = {IS.norm(k): v for k, v in IS.team_live(folder).items()}
            for _, pj in files:
                if isinstance(pj, dict) and pj.get("name") in ((ovr.get("live_injuries") or {}).get("available") or []):
                    _l = _lv.get(IS.norm(pj["name"])) or {}
                    pj["injury_status"] = _l.get("status") or "Active"
                    pj["injury_detail"] = {"status": _l.get("status") or "Active", "comment": _l.get("short") or "",
                                           "source": "live injury report"}
        except Exception:                           # noqa: BLE001 - feed trouble never breaks a sim
            pass
    if mode == "current":
        # DUPLICATE FILES (2026-10-17 schedule audit): a stale stub (gary_payton.json,
        # season_only) and the live file (gary_payton_ii.json) carry the same name, both
        # matched the synced roster by name, and the player was loaded twice (two sets of
        # minutes). One row per name: the on-current-roster file wins, then the one whose
        # ESPN id is on team.json, then the one with more game logs.
        rid = {str(r.get("espn_player_id")) for r in team_blob.get("roster") or [] if isinstance(r, dict)}
        best = {}
        for pf, p in files:
            k = _nkey(p.get("name"))
            if not k:
                continue
            score = (bool(p.get("on_current_roster")), str(p.get("espn_player_id")) in rid,
                     len(p.get("game_logs") or []))
            if k not in best or score > best[k][0]:
                best[k] = (score, pf)
        keep = {v[1] for v in best.values()}
        dup_dropped = [pf.stem for pf, p in files if _nkey(p.get("name")) in best and pf not in keep]
        files = [(pf, p) for pf, p in files if pf in keep or not _nkey(p.get("name"))]
    else:
        dup_dropped = []
    role_changes = []
    if files:
        for pf, p in files:
            nm = p.get("name")
            status = p.get("roster_status")
            if mode == "historical":
                if status in ("off_roster", "arrived") and not INCLUDE_OFF_ROSTER:
                    if nm:
                        skipped_off_roster.append(nm)
                    continue
                ss = p.get("season_stats") or {}
                usg = _rate((ss.get("advanced") or {}).get("usg_pct"))
                if not nm or not usg:
                    continue
                players.append(_player_from_file(p, baseline=False))
                continue
            if not _on_synced_roster(p, roster_keys):
                if nm:
                    if status == "season_only":
                        season_only_dropped.append(nm)
                    else:
                        skipped_off_roster.append(nm)
                continue
            if not nm:
                continue
            if BLEND_ON:
                # SEASON BLEND (blend.py): prior = last completed season (+2-season history,
                # light age trend), current season shrunk in by minutes, slump pull to potential
                pfile, cfile, cmin, cgp = BL.split(p)
                prow, kind, est = _row_for(pfile, folder, pf.stem)
                pot = BL.potential(pfile.get("season_stats") or {}, p.get("age"),
                                   est if kind == "estimated" else None)
                raw_last = BL._vals(prow)
                f_prior = BL.adjust_prior(prow, pot) if kind != "baseline" else 1.0
                row = prow
                if cfile is not None and kind != "baseline":
                    crow, ckind, _ = _row_for(cfile, folder, pf.stem, current=True)
                    if ckind != "baseline":
                        row = BL.blend_rows(prow, crow, cmin, cgp)
                        row["potential"], row["prior_adjust"] = prow.get("potential"), dict(prow.get("prior_adjust") or {})
                        BL.slump_pull(row, prow, pot, f_prior)
                        BL.recency_nudge(row, p)              # 2026-10-30 modest last-N recency (bb_coach.json)
                if "blend" not in row:
                    row["blend"] = {"basis": "prior", "cur_min": 0, "cur_gp": 0, "w": {},
                                    "last": BL._vals(prow), "current": None,
                                    "prior_season": (pfile.get("season_stats") or {}).get("season_display")}
                row["blend"]["prior_season"] = (pfile.get("season_stats") or {}).get("season_display")
                row["blend"]["last_raw"] = raw_last
                row["blend"]["prior_used"] = BL._vals(prow)
            else:
                row, kind, _ = _row_for(p, folder, pf.stem)
            rc = RA.apply_role(row, p, folder=folder) if mode == "current" else None
            if rc:
                role_changes.append(dict(rc, name=nm))
            listed = RA._nkey(nm) in {RA._nkey(k) for k in (ovr.get("starter") or {})}
            if mode == "current" and listed and not row.get("min"):
                seeded = RA.seed_listed_starter(row, p, today=RA.GAME_DATE)
                if seeded:
                    role_changes.append(dict(seeded, name=nm))
            if mode == "current":
                RA.apply_rotation_cap(row, p, overrides=ovr, today=RA.GAME_DATE)
            row["height_in"] = STY.height_in(p.get("height"))
            players.append(row)
            {"derived": derived_rates, "estimated": estimated,
             "baseline": replacement_baseline}.get(kind, []).append(nm)
    all_rows = list(players)
    depth = _load_depth(pdir) if mode == "current" else None
    forced_start = RA.apply_depth_overrides(depth, ovr, [r["name"] for r in all_rows]) if ovr else []
    _tag_depth(all_rows, depth)
    o_out = {RA._nkey(n) for n in ovr.get("out") or []}
    o_av = {RA._nkey(n) for n in ovr.get("available") or []}
    sat_out, dtd_kept = [], []
    floor_note = "historical roster: today's Out/rest list is not applied"
    if mode == "current":
        floor_note = "current: Out/rest/scratch off the floor; day-to-day stays unless structured status is out"
        kept = []
        for pl in players:
            why = narrative.floor_reason(pl)
            k = RA._nkey(pl["name"])
            if k in o_out:                          # 2026-11-26: name the real source of the Out
                if k in {RA._nkey(n) for n in ((ovr.get("live_injuries") or {}).get("out") or [])}:
                    why = "out (live injury report)"
                elif k in {RA._nkey(n) for n in (ovr.get("pretip_out") or [])}:
                    why = "out (pre-tip inactive list)"
                else:
                    why = "override: out (overrides.json)"
            elif k in o_av and why:
                why = None
            if why:
                sat_out.append({
                    "name": pl["name"], "reason": why,
                    "injury_status": pl.get("injury_status"),
                    "min": pl.get("min") or 0.0, "age": pl.get("age"),
                })
            else:
                kept.append(pl)
                if str(pl.get("injury_status") or "").strip().lower() in ("day-to-day", "day to day"):
                    dtd_kept.append(pl["name"])
        players = kept
    return {"folder": folder, "pace": pace, "off_rating": off_rating, "off_freq": off_freq,
            "off_ppp": off_ppp, "def_ppp": def_ppp, "def_freq": def_freq, "players": players,
            # playbooks.py fields (shot zones, tracking, derived PnR coverage) for style.py
            "scheme": {"shot_profile": off.get("shot_profile") or {}, "tracking": off.get("tracking") or {},
                       "favored_sets": off.get("favored_sets") or [],
                       "opp_shot_profile": deff.get("opp_shot_profile") or {},
                       "pnr_coverage": deff.get("pnr_coverage"), "coverage_scheme": deff.get("coverage_scheme"),
                       "switch_rate": deff.get("switch_rate"), "blitz_rate": deff.get("blitz_rate")},
            "roster_mode": mode,
            "off_roster_skipped": skipped_off_roster,
            "season_only_dropped": season_only_dropped,
            "replacement_baseline": replacement_baseline,
            "derived_rates": derived_rates, "estimated": estimated,
            "sat_out": sat_out, "dtd_kept": dtd_kept, "floor_note": floor_note,
            "lineups": team_blob.get("lineups") or [],
            "full_players": all_rows, "depth": depth,
            "schedule": team_blob.get("schedule") or [],
            "abbrev": team_blob.get("abbrev"),
            "duplicate_files_dropped": dup_dropped, "role_changes": role_changes,
            "overrides": ({"out": sorted(ovr.get("out") or []), "available": sorted(ovr.get("available") or []),
                           "starter": forced_start, "minutes_cap": ovr.get("minutes_cap") or {},
                           "note": ovr.get("note")} if ovr else None)}



def league_context(folders) -> dict:
    paces, ppp_by_type, pbs = [], {}, []
    for f in folders:
        pb = load_playbook(f)
        pbs.append(pb)
        if pb["pace"]:
            paces.append(pb["pace"])
        for t, v in pb["off_ppp"].items():
            if v is not None:
                ppp_by_type.setdefault(t, []).append(v)
    lg_pace = statistics.mean(paces) if paces else FALLBACK_PACE
    lg_ppp = {t: statistics.mean(vs) for t, vs in ppp_by_type.items() if vs}
    oc = oncourt_norms(folders) if ONCOURT else None
    try:
        sty = STY.norms(pbs)
    except Exception:                                # noqa: BLE001
        sty = None
    return {"pace": lg_pace, "ppp": lg_ppp, "oncourt": oc, "style": sty}


_OC_CACHE = {}


def oncourt_norms(folders):
    """League player norms + the one calibration constant K (oncourt.league_norms), from
    every team's FULL-strength 10-man rotation (today's Out list ignored)."""
    key = tuple(sorted(folders))
    if key in _OC_CACHE:
        return _OC_CACHE[key]
    rots, rat = {}, {}
    for f in folders:
        pb = load_playbook(f)
        rows = build_rotation(pb.get("full_players") or pb["players"], REGULAR_ROTATION, mode="regular")
        if rows:
            rots[f] = rows
            if pb.get("off_rating"):
                rat[f] = pb["off_rating"] / 100.0
    n = OC.league_norms(rots, rat, {"two": TWO_PCT, "three": THREE_PCT, "tov": TOV_RATE,
                                    "oreb": OREB_RATE, "cap": MAKE_CAP})
    _OC_CACHE[key] = n
    return n


def _repair_schedule(sched, roster, n_poss, opening=12, tol=1):
    """The Floor controller works in stints with hysteresis, so a player can land 2-3 min
    off his target. Even it out: move possessions from whoever is over to whoever is under
    (best position fit first), mid-game first, never the opening stretch. Deterministic."""
    import lineup_rest as _LR
    tgt = {p["name"]: (p.get("gmin") or 0.0) / 48.0 * n_poss for p in roster}
    grp = {p["name"]: _LR._group(p) for p in roster}
    s = [list(x) for x in sched]
    cnt = {nm: 0 for nm in tgt}
    for five in s:
        for nm in five:
            cnt[nm] = cnt.get(nm, 0) + 1
    mid = list(range(n_poss // 4, 3 * n_poss // 4))
    order = mid + [i for i in range(n_poss - 1, opening - 1, -1) if i not in set(mid)]
    for _ in range(300):
        over = sorted(((cnt[n] - tgt.get(n, 0), n) for n in cnt if cnt[n] - tgt.get(n, 0) > tol), reverse=True)
        under = [(tgt[n] - cnt.get(n, 0), n) for n in tgt if tgt[n] - cnt.get(n, 0) > tol]
        if not over or not under:
            break
        ex, o = over[0]
        under.sort(key=lambda x: (-_LR.POS_FIT.get((grp.get(o), grp.get(x[1])), 0.3), -x[0]))
        de, u = under[0]
        need = int(round(min(ex, de)))
        if need <= 0:
            break
        for i in order:
            if need <= 0:
                break
            if o in s[i] and u not in s[i]:
                s[i][s[i].index(o)] = u
                cnt[o] -= 1; cnt[u] = cnt.get(u, 0) + 1; need -= 1
        else:
            if need > 0:
                break
    return [tuple(x) for x in s]


def _load_depth(pdir):
    d = sim._load_json(pdir / "depth.json", default=None)
    return d if isinstance(d, dict) and d.get("slots") else None


def _tag_depth(rows, depth):
    """depth_slot / depth_rank = the player's FIRST (highest) slot on the depth chart."""
    if not depth:
        return
    best = {}
    for slot in ("PG", "SG", "SF", "PF", "C"):
        for e in depth["slots"].get(slot) or []:
            k = _nkey(e.get("name"))
            if k and (k not in best or e["rank"] < best[k][1]):
                best[k] = (slot, e["rank"])
    st = {_nkey(v) for v in (depth.get("starters") or {}).values() if v}
    for r in rows:
        hit = best.get(_nkey(r.get("name")))
        if hit:
            r["depth_slot"], r["depth_rank"] = hit
        # full-strength starter flag (reference rotations); prepare_minutes re-derives it per
        # game after outs (lineup_rest.depth_redistribute -> next man up)
        r["depth_start"] = _nkey(r.get("name")) in st


# ── rotation: cap + normalize minutes to a real 240 ──────────────────────────
def _capped_fill(rows, team_minutes, cap):
    """Proportional fill to team_minutes, nobody over cap (water-fill: capped players
    sit at cap, the rest share what is left in proportion to their minutes)."""
    fixed, free = {}, list(rows)
    for _ in range(len(rows) + 1):
        left = team_minutes - sum(fixed.values())
        tot = sum(p["min"] for p in free)
        if tot <= 0 or left <= 0:
            break
        s = left / tot
        over = [p for p in free if p["min"] * s > cap]
        if not over:
            for p in free:
                fixed[p["name"]] = p["min"] * s
            free = []
            break
        for p in over:
            fixed[p["name"]] = cap
        free = [p for p in free if p["name"] not in fixed]
    for p in free:                       # every slot capped and still short: leave at cap
        fixed.setdefault(p["name"], cap)
    return fixed


def build_rotation(players, rotation=None, team_minutes=TEAM_MINUTES, mode=None):
    """Season minutes across a full roster sum to WAY more than 240 (different guys play in
    different games), which dilutes every usage share and leaks points to players who won't
    see the floor. Fix: take the top `rotation` by minutes, then fit them to the real team total.

    STARTER WEIGHTING: a flat rescale shaved every man the same %, so a 35.8-mpg star landed
    on ~33. Now the top STAR_CORE (real-data players only, not estimated / stand-in) keep their
    own season MPG as the target, capped at REGULAR_MAX_MIN (cup too); playoff targets
    mpg x PLAYOFF_STAR_BUMP capped at PLAYOFF_MAX_MIN. The rest of the rotation absorbs the
    difference so the team still totals team_minutes. If the bench would have to play MORE
    than its own season minutes (short-handed night), or the core alone overfills the game,
    it falls back to the capped proportional fill. Out-player minutes, rest cuts and the
    coach's min_mult all land on p['min'] BEFORE this, so they flow through unchanged.
    Returns a new player list with 'gmin' (this game's minutes)."""
    pool = [p for p in players if (p.get("min") or 0) > 0]
    if not pool:
        return []
    pool.sort(key=lambda p: -(p["min"] or 0))
    # DEPTH-CHART STARTERS MUST START (2026-10-17). An ESPN depth starter who is available
    # (has real stats or an estimate, not Out) is forced into the rotation even if he is
    # outside the top `rotation` by season minutes; the lowest-minute NON-starter drops out.
    starters = [p for p in pool if p.get("depth_start")]
    forced = []
    if rotation:
        top = pool[:rotation]
        names_top = {p["name"] for p in top}
        for p in starters:
            if p["name"] in names_top:
                continue
            drop = next((q for q in reversed(top) if not q.get("depth_start")), None)
            if drop is None:
                break
            top.remove(drop); top.append(p); names_top = {q["name"] for q in top}
            forced.append({"in": p["name"], "out": drop["name"]})
        pool = sorted(top, key=lambda p: -(p["min"] or 0))
    tot = sum(p["min"] for p in pool)
    if tot <= 0:
        return []
    playoff = (mode == "playoff")
    cap = PLAYOFF_MAX_MIN if playoff else REGULAR_MAX_MIN
    # DEEP ROTATION (2026-10-17, roster gap fix). An explicit rotation of DEEP_ROTATION+ men
    # (preseason games: gameflow passes PRESEASON_ROTATION) spreads minutes like a real
    # preseason night: starters capped at DEEP_MAX_MIN and no crowd squeeze down to 9.
    deep = bool(rotation) and rotation >= DEEP_ROTATION and not playoff
    if deep:
        cap = min(cap, DEEP_MAX_MIN)
    bump = PLAYOFF_STAR_BUMP if playoff else 1.0
    gm = None
    tightened = []
    if STAR_WEIGHTING and len(pool) > STAR_CORE:
        # core = the five depth-chart starters when the chart gives five available ones
        # (starter minutes = own MPG, floor DEPTH_STARTER_MIN); otherwise the top STAR_CORE
        # real-data players by MPG. The bench splits the rest by MPG, like a real rotation.
        ds = [p for p in pool if p.get("depth_start")]
        if len(ds) >= STAR_CORE:
            core = ds[:STAR_CORE]
        else:
            core = [p for p in pool[:STAR_CORE]
                    if not p.get("estimated") and p.get("rates_from") != "replacement"]
        names = {p["name"] for p in core}
        bench = [p for p in pool if p["name"] not in names]
        tgt = {p["name"]: min(cap, max(p["min"] * bump,
                                       DEPTH_STARTER_MIN if p.get("depth_start") else 0.0))
               for p in core}
        left = team_minutes - sum(tgt.values())
        bsum = sum(p["min"] for p in bench)
        if core and bsum > 0 and 0 < left <= bsum and CROWD_SQUEEZE and not deep:
            # CROWDED ROSTER (2026-10-17 tune). Old: starters kept their full MPG and the bench
            # alone absorbed the overflow, so a 28-mpg sixth man on a deep team got ~13 (Smart,
            # Sheppard, Eason on HOU; Holiday on POR). Now the overflow is shared: starters give
            # up minutes at STARTER_FLEX x the bench's relative rate (never under the depth
            # floor), and the rotation tightens - a bench man who would fall under ROT_FLOOR
            # drops out (deep teams play 9, not 10 or 11). Both from the fidelity grid.
            while True:
                exc = sum(tgt.values()) + sum(p["min"] for p in bench) - team_minutes
                # stars keep their minutes: a starter's flex fades to 0 from STAR_PROTECT_LO
                # to STAR_PROTECT_HI MPG (a 36-mpg star plays 36; a 28-mpg starter gives some)
                w = {p["name"]: tgt[p["name"]] * STARTER_FLEX * min(1.0, max(STAR_FLEX_FLOOR, (
                    STAR_PROTECT_HI - tgt[p["name"]]) / (STAR_PROTECT_HI - STAR_PROTECT_LO)))
                     for p in core}
                w.update({p["name"]: p["min"] for p in bench})
                lam = exc / sum(w.values()) if exc > 0 else 0.0
                gm = {}
                for p in core:
                    fl = DEPTH_STARTER_MIN if p.get("depth_start") else 0.0
                    gm[p["name"]] = max(min(fl, tgt[p["name"]]), tgt[p["name"]] - lam * w[p["name"]])
                rest = team_minutes - sum(gm.values())
                bs = sum(p["min"] for p in bench)
                for p in bench:
                    gm[p["name"]] = min(cap, p["min"] * rest / bs)
                low = [p for p in bench if gm[p["name"]] < ROT_FLOOR]
                if not low or len(core) + len(bench) <= ROT_MIN_PLAYERS:
                    break
                cut = min(low, key=lambda p: p["min"])
                bench = [p for p in bench if p is not cut]
                tightened.append(cut["name"])
            pool = [p for p in pool if p["name"] in gm]
        elif core and bsum > 0 and 0 < left <= bsum:
            s = left / bsum
            gm = dict(tgt)
            for p in bench:
                gm[p["name"]] = min(cap, p["min"] * s)
    if gm is None:
        # short-handed used to raise the cap to 48 so five guys could still sum to 240.
        # that is how a 13-mpg big landed on 40. stay at the mode cap. a short total
        # beats a fake 40-minute rotation.
        gm = _capped_fill(pool, team_minutes, cap)
    out = [dict(p, gmin=gm[p["name"]], forced_starter=any(f["in"] == p["name"] for f in forced),
                rotation_cut=tightened or None)
           for p in pool]
    return RA.cap_minutes(out, team_minutes, hard_max=cap)


def _cum(pairs):
    pairs = [(n, w) for n, w in pairs if w and w > 0]
    tot = sum(w for _, w in pairs)
    if tot <= 0:
        return None, None
    names, cum, acc = [], [], 0.0
    for n, w in pairs:
        acc += w / tot
        names.append(n); cum.append(acc)
    return names, cum


def _pick(names, cum, r):
    for i, c in enumerate(cum):
        if r <= c:
            return names[i]
    return names[-1]


def matchup_ppp(t, off_ppp, def_ppp, lg_ppp):
    o = off_ppp.get(t)
    if o is None:
        return None
    d, l = def_ppp.get(t), lg_ppp.get(t)
    if d and l and l > 0:
        return o * (d / l)
    return o


def _blank(players):
    return {p["name"]: {"pts": 0.0, "reb": 0.0, "oreb": 0.0, "ast": 0.0, "tov": 0.0,
                        "stl": 0.0, "blk": 0.0, "fl": 0.0,
                        "fga": 0.0, "fgm": 0.0, "tpa": 0.0, "tpm": 0.0,
                        "fta": 0.0, "ftm": 0.0, "pm": 0.0} for p in players}


def foul_prob(rate, t3=LG_THREE_ATT):
    """(f2, f3): chance a 2-pt / 3-pt attempt draws a shooting foul, from the player's
    FTA/FGA rate r and his 3PA share t3. Threes are fouled far less (THREE_FOUL_REL).
    Box accounting: a fouled MISS is no FGA (FTs only, 3 on a three); an and-one is FGA + 1 FT.
    Per shot event: FTA = (1-t3) f2 (2-a) + t3 f3 (3-2a); FGA = 1 - (1-a)[(1-t3) f2 + t3 f3].
    r = FTA/FGA with f3 = rel x f2 solves to f2 = r / (A + r B). All of a player's FTs come
    through shooting fouls (non-shooting bonus FTs are folded in), so his box FTA/FGA = file."""
    r = max(0.0, float(rate or 0.0))
    if PENALTY_MODEL:
        r *= (1.0 - BONUS_FT_CARVE)      # bonus trips come back through the penalty model
    if r <= 0:
        return 0.0, 0.0
    a, rel = AND1_SHARE, THREE_FOUL_REL
    t3 = min(0.95, max(0.0, float(t3 or 0.0)))
    A = (1 - t3) * (2 - a) + t3 * rel * (3 - 2 * a)
    B = (1 - a) * ((1 - t3) + t3 * rel)
    f2 = min(FOUL_CAP, r / (A + r * B))
    return f2, f2 * rel


_AST_PROBE = [0, 0.0] if os.environ.get("KALSHI_AST_PROBE") else None


def credit_assist(L, shooter, off_stats, rng):
    """Made FG -> assisted with prob ASSIST_RATE x shooter's assisted-shot index.
    The passer is drawn from the OTHER four (the shooter can't assist himself; the old
    'pick, then drop if it is the shooter' threw away ~20% of real assists)."""
    names, cum = L.get("as") or (None, None)
    if not names:
        return None
    sc = OC.assist_scale(L.get("as_w"), shooter)
    if _AST_PROBE is not None and L.get("as_w"):
        _AST_PROBE[0] += 1; _AST_PROBE[1] += sum(v for k, v in L["as_w"].items() if k != shooter)
    if rng.random() >= min(0.95, ASSIST_RATE * (L.get("ast_mult") or {}).get(shooter, 1.0) * sc):
        return None
    for _ in range(8):
        a = _pick(names, cum, rng.random())
        if a != shooter:
            off_stats[a]["ast"] += 1
            return a
    return None


def _apply_shot(O, shooter, s, em, rng):
    """One shot event. Expected points of the event are unchanged from the make-rate model
    (pts_make x p_make): free throws are carved out of it, not added on top.

    BOX ACCOUNTING (2026-10-17): a shooting foul on a MISS is free throws only, no FGA (and
    a fouled three is 3 FTs, no 3PA); a shooting foul on a MAKE is an and-one (FGA + FGM + 1
    FT). Foul chance comes from the player's own FTA/FGA via foul_prob(), so his FTA per FGA
    in the box matches his file. Old code counted every trip as an FGA and gave 2 FTs to
    fouled makes too, which ran ~98 FGA / ~28 FTA a team (real 89 / 23.5).
    Returns (pts, made, is_three, n_fta). made or n_fta -> the possession is over.
    """
    is_three = rng.random() < O["tas"].get(shooter, LG_THREE_ATT)
    base = (O["make3"] * (O.get("m3") or {}).get(shooter, 1.0) if is_three
            else O["make2"] * (O.get("m2") or {}).get(shooter, 1.0))
    p_make = min(MAKE_CAP, base * em)
    pts_make = 3 if is_three else 2
    rate = (O.get("ft_rate") or {}).get(shooter)
    ftp = (O.get("ft_pct") or {}).get(shooter)
    has_ft = rate is not None and ftp is not None and rate > 0
    E = pts_make * p_make
    f, q = 0.0, p_make
    if has_ft and E > 0:
        f2, f3 = foul_prob(rate, O["tas"].get(shooter, LG_THREE_ATT))
        f = f3 if is_three else f2
        nft = 3 if is_three else 2
        e_foul = AND1_SHARE * (pts_make + ftp) + (1.0 - AND1_SHARE) * nft * ftp
        if f * e_foul >= E:
            f, q = E / e_foul, 0.0
        else:
            q = (E - f * e_foul) / ((1.0 - f) * pts_make)
    pts = 0
    n_fta = 0
    made = False
    if f > 0 and rng.random() < f:
        if rng.random() < AND1_SHARE:
            made, n_fta = True, 1
        else:
            n_fta = 3 if is_three else 2
    else:
        made = rng.random() < q
    if made or not n_fta:
        s["fga"] += 1
        if is_three:
            s["tpa"] += 1
    if made:
        s["fgm"] += 1
        s["pts"] += pts_make
        pts += pts_make
        if is_three:
            s["tpm"] += 1
    for _ in range(n_fta):
        s["fta"] += 1
        if rng.random() < ftp:
            s["ftm"] += 1
            s["pts"] += 1
            pts += 1
    return pts, made, is_three, n_fta


# ----------------------------------------------------------------------------
def build_side(pb, policy, opp, *, lg_ppp_mean, n_poss, rotation=None,
               playoff=False, cup=False, neutral=False, is_home=False, dl=None, lg_ppp_all=None,
               opp_def_mult=1.0, oc=None):
    """One team's resolved shot/rebound/assist distributions for a game.

    Lifted verbatim out of simulate_game so the play-by-play engine in court.py
    uses the SAME math instead of a copy that quietly drifts. simulate_game still
    calls it and its output is unchanged - the selftest checks that.
    """
    dl = dl or clamp_dials(None)["home"]
    # SEASON mix (what they actually run), then the coach's shift on top.
    season = policy or pb["off_freq"] or {t: 1 for t in pb["off_ppp"]}
    season = {t: v for t, v in season.items() if v and v > 0}
    pmd = dl.get("play_mix") or {}
    mixed = {t: v * float(pmd.get(t, 1.0)) for t, v in season.items()}
    pt, pc = _cum(list(mixed.items()))

    # PER-PLAY-TYPE MATCHUP QUALITY. Until now this was computed and thrown away: the
    # possession loop never picked a play type, so every Synergy number team_tracker
    # collects influenced nothing except one league-average defensive scalar, and
    # matchup_ppp() was dead code. Now each possession runs an actual action and how good
    # that action is against THIS defense decides the shot.
    #
    # Normalised so the weighted mean under the SEASON mix is exactly 1.0: at a team's own
    # mix the total is unchanged and still anchored to off_rating, and only a DEVIATION
    # from that mix moves the number - which is precisely what calling a play is.
    _lg = lg_ppp_all or {}
    ppp_raw = {}
    for t in season:
        o = (pb["off_ppp"] or {}).get(t)
        dd = (opp["def_ppp"] or {}).get(t)
        l = _lg.get(t)
        # BOTH terms must be RELATIVE TO LEAGUE for this play type. My first version used
        # o * (dd/l) - i.e. the team's ABSOLUTE points per possession - which double-counts
        # the inherent value of the action. A cut is a layup and scores ~1.39 for everyone;
        # that is not an edge, it is what a cut is, and the engine already prices shot value
        # through 2s/3s and player TS. Worse, play types with no defensive counterpart kept
        # their absolute number while the rest got a near-1.0 relative one, so the spread
        # exploded (1.39 vs 0.55) and the series MAE went from 9.8 to 19.2.
        #
        # rel_off = am I better than the league at running this
        # rel_def = do they defend it worse than the league
        if o and l:
            ppp_raw[t] = (o / l) * (dd / l) if dd else (o / l)
    if ppp_raw:
        _w = sum(season[t] for t in ppp_raw) or 1.0
        _base = sum(season[t] * ppp_raw[t] for t in ppp_raw) / _w
        ppp_mult = {t: (ppp_raw[t] / _base if _base else 1.0) for t in ppp_raw}
    else:
        ppp_mult = {}
    _needs_cap_fix = bool(ppp_mult)
    # minutes dial FIRST: it changes who makes the rotation cut, not just their share.
    mm = dl["min_mult"]
    plist = ([dict(p, min=(p["min"] or 0.0) * _pmult(mm, p["name"])) for p in pb["players"]]
             if mm else pb["players"])
    roster = build_rotation(plist, rotation,
                            mode="playoff" if playoff else ("cup" if cup else "regular"))
    um = dl["usage_mult"]
    _hk = None if neutral else ("home" if is_home else "road")

    def _ha(p):
        hr = p.get("home_road") if _hk else None
        return float((hr or {}).get(_hk, 1.0)) if hr else 1.0
    shooters = _cum([(p["name"], p["usg"] * _pmult(um, p["name"]) * p["gmin"] * _ha(p))
                     for p in roster])
    rebounders = _cum([(p["name"], ((p["reb"] or 0.0) + 0.05) * p["gmin"]) for p in roster])
    assisters = _cum([(p["name"], (p["ast"] or 0.001) * p["gmin"]) for p in roster])
    tr = dl["three_rate_mult"]
    # a real 0.0 three-attempt share (Duren, Mitchell Robinson) is a non-shooter, not "missing"
    # (2026-10-17: `or` turned 0.0 into the league 0.39 and gave centers 2-5 3PA a night)
    tas = {p["name"]: min(0.95, (p["tas"] if p.get("tas") is not None else LG_THREE_ATT) * tr) for p in roster}
    uw = {p["name"]: p["usg"] * _pmult(um, p["name"]) * p["gmin"] * _ha(p) for p in roster}
    wsum = sum(uw.values()) or 1.0
    # per-player 3/2 make split (EV-neutral) and assisted-share tilt (side mean 1.0)
    m3 = {p["name"]: float(p.get("split3") or 1.0) for p in roster}
    m2 = {p["name"]: float(p.get("split2") or 1.0) for p in roster}
    _ai = {p["name"]: p.get("ast_idx") for p in roster if p.get("ast_idx") is not None}
    ast_mult = {}
    if _ai:
        _aw = sum(uw[n] for n in _ai) or 1.0
        _abar = sum(uw[n] * v for n, v in _ai.items()) / _aw
        _raw = {n: _clampf(1.0 + AST_TILT * (v - _abar), *AST_BOUNDS) for n, v in _ai.items()}
        _rbar = (sum(uw[n] * _raw.get(n, 1.0) for n in uw) / wsum) or 1.0
        ast_mult = {n: _raw.get(n, 1.0) / _rbar for n in uw}
    # per-player efficiency: a .68-TS big and a .54-TS guard should NOT convert at the same
    # rate. Multiplier = his TS / the shot-share-weighted team TS, so the weighted mean is
    # exactly 1.0 -> individual shooting differentiates, team total stays anchored.
    _tsvals = [(p, (p.get("ts") or 0)) for p in roster]
    ts_bar = sum(uw[p["name"]] * t for p, t in _tsvals) / wsum
    eff_mult = {p["name"]: ((t / ts_bar) if (ts_bar and t) else 1.0) for p, t in _tsvals}
    # LOAD: fatigue meter -> up to -2% shooting (load_eff is 1.0 unless fatigue.load is on)
    for p in roster:
        _le = p.get("load_eff")
        if _le:
            eff_mult[p["name"]] = eff_mult.get(p["name"], 1.0) * float(_le)
    sbar = sum(tas[p["name"]] * uw[p["name"]] for p in roster) / wsum
    per_shot_base = sbar * 3 * THREE_PCT + (1 - sbar) * 2 * TWO_PCT
    target = (pb["off_rating"] or FALLBACK_ORTG) / 100.0
    if playoff:
        target *= PLAYOFF_EFF_MULT
    elif cup:
        target *= CUP_EFF_MULT
    # Rest when ages are missing. Not narrative intensity (that stays 0.98-1.02).
    target *= float(pb.get("rest_eff_mult") or 1.0)
    # home court: split the edge across the two teams as an efficiency nudge
    # home opener (narrative.home_pts_bonus) rides on both playbooks as hc_bonus_pts; split +/- like the base edge
    hc = ((HOME_COURT_PTS + float(pb.get("hc_bonus_pts") or 0.0)) / 2.0) / max(1.0, n_poss) if not neutral else 0.0
    target += hc if is_home else -hc
    target *= dl["eff_mult"]
    # the other bench's defensive game plan lands here
    target /= max(0.5, float(opp_def_mult or 1.0))
    tov = min(0.30, TOV_RATE * dl["tov_mult"])
    # oreb_mult only reallocates missed-shot rebounds between the two teams; the
    # engine does not replay a putback shot, so it does NOT move the scoreboard.
    oreb = min(0.45, OREB_RATE * dl["oreb_mult"])
    # NOTE: scale is anchored on the BASELINE turnover rate on purpose. If we solved
    # with the dialed rate, more turnovers would silently be paid back as a higher
    # FG% and tov_mult would be a no-op on the scoreboard. Anchoring on baseline
    # means extra turnovers actually cost points: PPP = target * (1-tov)/(1-TOV_RATE).
    scale = target / ((1 - TOV_RATE) * per_shot_base) if per_shot_base else 1.0
    dvals = [v for v in opp["def_ppp"].values() if v]
    deffac = (statistics.mean(dvals) / lg_ppp_mean) if (dvals and lg_ppp_mean) else 1.0
    make2 = min(MAKE_CAP, TWO_PCT * scale * deffac)
    make3 = min(MAKE_CAP, THREE_PCT * scale * deffac)
    # CAP CORRECTION. MAKE_CAP clips a shot probability at 0.72. That clips the UPSIDE of a
    # good play type and never the downside, so simply varying play quality quietly leaked
    # about 1.2 points off a team's total even at its own season mix - the anchor we spent
    # two series validating. Rescale the multipliers by one scalar so that, weighted by the
    # SEASON mix and with the cap applied, expected points per shot is exactly what it was
    # before play types existed. Bisection, deterministic, no simulation.
    if _needs_cap_fix:
        _tw = sum(season[t] for t in ppp_mult) or 1.0
        _fr = {t: season[t] / _tw for t in ppp_mult}

        def _eps(k):                       # expected points per shot at scale k
            tot = 0.0
            for t, f in _fr.items():
                m = ppp_mult[t] * k
                tot += f * (sbar * 3 * min(MAKE_CAP, make3 * m)
                            + (1 - sbar) * 2 * min(MAKE_CAP, make2 * m))
            return tot

        _target = sbar * 3 * make3 + (1 - sbar) * 2 * make2      # the uncapped, pm==1 value
        _lo, _hi = 0.5, 2.5
        if _eps(_hi) >= _target >= _eps(_lo):
            for _ in range(40):
                _mid = (_lo + _hi) / 2
                if _eps(_mid) < _target:
                    _lo = _mid
                else:
                    _hi = _mid
            _k = (_lo + _hi) / 2
            ppp_mult = {t: v * _k for t, v in ppp_mult.items()}

    # Offensive boards use oreb_pct only. Missing rate -> no OR credit (do not invent).
    orb = _cum([(p["name"], p["oreb"] * p["gmin"]) for p in roster if p.get("oreb")])
    drb = _cum([(p["name"], ((p["dreb"] if p.get("dreb") is not None else (p.get("reb") or 0.0)) + 0.05) * p["gmin"])
                for p in roster])
    # Turnovers stay a team rate. The player charged is usage x tov_pct. No tov_pct -> unassigned.
    to = _cum([(p["name"], (p["usg"] or 0.0) * p["tov"] * p["gmin"]) for p in roster if p.get("tov")])
    ft_rate_m, ft_pct_m = {}, {}
    for p in roster:
        if p.get("ft_rate") is not None and p.get("ft_pct") is not None:
            ft_rate_m[p["name"]] = max(0.0, float(p["ft_rate"]))
            ft_pct_m[p["name"]] = max(0.0, min(1.0, float(p["ft_pct"])))
    return {"pt": pt, "pc": pc, "sh": shooters, "rb": rebounders, "as": assisters,
            "orb": orb, "drb": drb, "to": to, "ft_rate": ft_rate_m, "ft_pct": ft_pct_m,
            "tas": tas, "make2": make2, "make3": make3, "roster": roster,
            "fat": {p["name"]: (float(p.get("fat_pre") or 0.0), float(p.get("fat_rate") or 1.6))
                    for p in roster if p.get("fat_pre") is not None},
            "eff": eff_mult, "tov": tov, "oreb": oreb, "n_poss": n_poss,
            "ppp_mult": ppp_mult, "ppp_raw": ppp_raw, "season_mix": season, "mixed": mixed,
            "m3": m3, "m2": m2, "ast_mult": ast_mult,
            "oc": _oc_side(pb, opp, oc, rotation=rotation, playoff=playoff, cup=cup, hc=hc,
                           is_home=is_home, dl=dl, opp_def_mult=opp_def_mult, deffac=deffac),
            "oc_usage_w": (lambda p: OC.usage_weight(p) * _pmult(um, p["name"]) * _ha(p))}


def _oc_side(pb, opp, oc, *, rotation, playoff, cup, hc, is_home, dl, opp_def_mult, deffac):
    """Light team prior + context for the on-court engine. None when it is off."""
    if not oc:
        return None
    mode = "playoff" if playoff else ("cup" if cup else "regular")
    base_t = (pb["off_rating"] or FALLBACK_ORTG) / 100.0
    ref = build_rotation(pb.get("full_players") or pb["players"], rotation, mode=mode)
    ref_ppp = OC.team_average_ppp(ref, oc) if ref else base_t
    off_prior = (base_t / ref_ppp) ** OC.W_OFF if ref_ppp > 0 else 1.0
    ctx = PLAYOFF_EFF_MULT if playoff else (CUP_EFF_MULT if cup else 1.0)
    home_mult = (1.0 + hc / base_t) if is_home else (1.0 - hc / base_t)
    off_scale = (oc["K"] * off_prior * ctx * float(pb.get("rest_eff_mult") or 1.0) * home_mult
                 * dl["eff_mult"] / max(0.5, float(opp_def_mult or 1.0)))
    oref = build_rotation(opp.get("full_players") or opp["players"], rotation, mode=mode)
    opp_ref_def = OC.team_average_def(oref, oc) if oref else 1.0
    def_prior_opp = (deffac / opp_ref_def) ** OC.W_DEF if opp_ref_def > 0 else 1.0
    return {"off_scale": off_scale, "off_prior": off_prior, "ref_ppp": ref_ppp,
            "rating_ppp": base_t, "def_prior_opp": def_prior_opp, "opp_ref_def": opp_ref_def,
            "opp_team_def": deffac}


# ── simulate ─────────────────────────────────────────────────────────────────
def _context_mults(playoff, cup, rotation):
    """Playoff wins if both flags are set. Regular is neither. Cup does not change playoff numbers."""
    if playoff:
        if rotation is None:
            rotation = PLAYOFF_ROTATION
        return PLAYOFF_PACE_MULT, PLAYOFF_EFF_MULT, "playoff", rotation
    if cup:
        if rotation is None:
            rotation = CUP_ROTATION
        return CUP_PACE_MULT, CUP_EFF_MULT, "cup", rotation
    if rotation is None:
        rotation = REGULAR_ROTATION
    return 1.0, 1.0, "regular", rotation


# Independent forecasts publish the raw simulated team scores. BB_TOTAL_SD_SCALE defaulted to 0.95
# to shrink totals toward Kalshi ladder width; that made score_pairs disagree with player_runs and
# with the home/away/total summaries computed from the raw scores. Default is now 1.0. Setting
# BB_TOTAL_SD_SCALE to another value is a labeled team-total variance calibration only -- player
# stats are not invented to match the shrunk totals.
def _env_float(name, default):
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return float(default)
    return float(raw)


TOTAL_SD_SCALE = _env_float("BB_TOTAL_SD_SCALE", 1.0)


def refresh_runtime_flags():
    """Re-read env knobs so a mid-process ablation or operator toggle takes effect."""
    global BLEND_ON, STAR_WEIGHTING, CROWD_SQUEEZE, ONCOURT, PENALTY_MODEL
    global TIMEOUTS_ON, LAPSES_ON, GARBAGE_TIME, TOTAL_SD_SCALE
    BLEND_ON = os.environ.get("KALSHI_BLEND", "1") != "0"
    STAR_WEIGHTING = os.environ.get("KALSHI_STAR_WEIGHTING", "1") != "0"
    CROWD_SQUEEZE = os.environ.get("KALSHI_CROWD_SQUEEZE", "1") != "0"
    ONCOURT = os.environ.get("KALSHI_ONCOURT", "1") != "0"
    PENALTY_MODEL = os.environ.get("KALSHI_PENALTY", "1") != "0"
    TIMEOUTS_ON = os.environ.get("KALSHI_TV_TIMEOUTS", "1") != "0"
    LAPSES_ON = os.environ.get("KALSHI_DEF_LAPSES", "1") != "0"
    GARBAGE_TIME = os.environ.get("KALSHI_GARBAGE", "1") != "0"
    TOTAL_SD_SCALE = _env_float("BB_TOTAL_SD_SCALE", 1.0)
    crunch_on = None
    try:
        CR.ON = os.environ.get("KALSHI_CRUNCH", "1") != "0"
        crunch_on = CR.ON
    except Exception:
        pass
    return {
        "oncourt": ONCOURT,
        "garbage_time": GARBAGE_TIME,
        "tv_timeouts": TIMEOUTS_ON,
        "def_lapses": LAPSES_ON,
        "penalty": PENALTY_MODEL,
        "crunch": crunch_on,
        "star_weighting": STAR_WEIGHTING,
        "crowd_squeeze": CROWD_SQUEEZE,
        "blend": BLEND_ON,
    }


def expected_regulation_margin(H, A, n_poss, home_pts_bonus=0.0, lg_ppp_mean=1.12):
    """Seed-independent expected home-minus-away regulation margin.

    Used only as the score-effect reference so later Monte Carlo runs do not
    inherit a running mean from earlier runs. Live in-game deviation still
    compares the current margin to this fixed reference times share played.
    """
    def ppp(side):
        oc = (side or {}).get("oc") or {}
        v = oc.get("rating_ppp") or oc.get("ref_ppp")
        if v:
            return float(v)
        return float(lg_ppp_mean or 1.12)
    return float(n_poss) * (ppp(H) - ppp(A)) + float(home_pts_bonus or 0.0)


def _sd_calibrate(hs, as_, scale=None):
    if not hs:
        return []
    scale = TOTAL_SD_SCALE if scale is None else float(scale)
    mt = sum(h + a for h, a in zip(hs, as_)) / len(hs)
    out = []
    for h, a in zip(hs, as_):
        d = int(round((h + a - mt) * (scale - 1) / 2))   # same shift both sides: margin exact
        out.append([h + d, a + d])
    return out


def publish_score_samples(home_scores, away_scores, scale=None):
    """Publish team samples and summaries from the same list of scores."""
    scale = TOTAL_SD_SCALE if scale is None else float(scale)
    raw_pairs = [[int(h), int(a)] for h, a in zip(home_scores, away_scores)]
    applied = abs(scale - 1.0) > 1e-12
    pairs = _sd_calibrate(home_scores, away_scores, scale=scale) if applied else [list(p) for p in raw_pairs]
    info = {
        "scale": scale,
        "applied": applied,
        "coherent": not applied,
        "note": ("team totals variance-shrunk toward the mean; player_runs remain raw accounting-true draws"
                 if applied else
                 "score_pairs match the raw simulated team scores; player points should sum to those scores"),
    }
    return {
        "score_pairs": pairs,
        "home_scores": [p[0] for p in pairs],
        "away_scores": [p[1] for p in pairs],
        "calibration": info,
    }


PR_KEYS = ("pts", "reb", "ast", "tpm", "stl", "blk", "min", "pm")   # append-only player_runs columns: all prior indices preserved


def simulate_game(home_pb, away_pb, lg, sims=10000, policy_home=None, policy_away=None,
                  seed=0, playoff=False, cup=False, rotation=None, neutral=False, dials=None,
                  intensity=None, game_date=None,
                  home_coach=DEFAULT_HOME_COACH, away_coach=DEFAULT_AWAY_COACH,
                  apply_coaches=True, coach_model=None, pm_observer=None):
    """Possession sim. apply_coaches (default True) names Grok home and Gork away.

    When dials is None, those coaches are asked for dials. No key: fail closed, sim runs,
    summary still records home_coach=grok and away_coach=gork. A caller that already
    built dials is not charged a second model call. apply_coaches=False is the explicit
    uncoached path (predict.py's --brain2 off baseline).
    """
    import plusminus as PM
    rng = random.Random(seed)
    rng_box = random.Random((seed or 0) + 904561)
    _runtime_flags = refresh_runtime_flags()
    coach_info = {
        "home_coach": None, "away_coach": None,
        "home_staff": [], "away_staff": [],
        "coach_fail_closed": False, "coach_errors": {}, "coach_note": None,
    }
    if apply_coaches and dials is None:
        dials, coach_info = resolve_head_coaches(
            home_pb["folder"], away_pb["folder"],
            home_spec=home_coach, away_spec=away_coach, model=coach_model,
            playoff=playoff, cup=cup, rotation=rotation)
    elif apply_coaches:
        import staff as STAFF
        coach_info = {
            "home_coach": _coach_label(home_coach),
            "away_coach": _coach_label(away_coach),
            "home_coach_spec": home_coach,
            "away_coach_spec": away_coach,
            "home_staff": STAFF.assistants(home_pb["folder"]),
            "away_staff": STAFF.assistants(away_pb["folder"]),
            "coach_fail_closed": False,
            "coach_errors": {},
            "coach_note": "dials supplied by caller; no second model call",
        }
    D = clamp_dials(dials)
    ctx_pace, ctx_eff, mode, rotation = _context_mults(playoff, cup, rotation)
    # Lineup minutes and rest before any possession is played. Odds are not an input.
    _br = lambda pl, rot: build_rotation(pl, rot, mode=mode)
    home_pb = LR.prepare_minutes(home_pb, game_date=game_date, rotation=rotation,
                                 build_rotation=_br)
    away_pb = LR.prepare_minutes(away_pb, game_date=game_date, rotation=rotation,
                                 build_rotation=_br)
    # Narrative intensity. Bound 0.98-1.02, then re-clamped to the coach eff_mult bound.
    # 1.0 when the packet is empty. Does not encode injuries.
    ih, ia = narrative.clamp_intensity_pair(intensity)
    lo, hi = SIDE_DIAL_BOUNDS["eff_mult"]
    D["home"]["eff_mult"] = _clampf(D["home"]["eff_mult"] * ih, lo, hi)
    D["away"]["eff_mult"] = _clampf(D["away"]["eff_mult"] * ia, lo, hi)
    # home opener: +HOME_OPENER_PTS on the home edge (margin only, total-neutral). 0 when neutral.
    _hb = narrative.home_pts_bonus(intensity, neutral)
    if _hb:
        home_pb = dict(home_pb, hc_bonus_pts=_hb)
        away_pb = dict(away_pb, hc_bonus_pts=_hb)
    # STYLE MATCHUP (style.py): transition pace interaction, size -> oreb share, defense-allowed
    # play mix. After the coaches' clamp; court.Court applies the identical call.
    style_info = STY.apply(D, home_pb, away_pb, lg)
    # GAPS (2026-10-20, bb_gaps.py): continuity/rust eff, coaching-change pace, ref crew FT rate.
    # Each switch in config.json "gaps"; off = no-op.
    try:
        import bb_gaps as GAPS
        home_pb, away_pb, gaps_info = GAPS.pre(home_pb, away_pb, D, lg, game_date)
    except Exception as _e:                          # noqa: BLE001 - never break a sim for it
        GAPS, gaps_info = None, {"error": type(_e).__name__}
    lg_pace = lg["pace"]
    lg_ppp_mean = statistics.mean(list(lg["ppp"].values())) if lg["ppp"] else 1.0
    hp = home_pb["pace"] or lg_pace
    ap = away_pb["pace"] or lg_pace
    exp_pace = hp * ap / lg_pace if lg_pace else (hp + ap) / 2
    exp_pace *= ctx_pace
    exp_pace *= D["game"]["pace_mult"]
    n_poss = max(80, int(round(exp_pace)))

    _kw = dict(lg_ppp_mean=lg_ppp_mean, n_poss=n_poss, rotation=rotation,
               playoff=(mode == "playoff"), cup=(mode == "cup"),
               neutral=neutral, lg_ppp_all=lg["ppp"],
               oc=(lg.get("oncourt") if ONCOURT else None))
    H = build_side(home_pb, policy_home, away_pb, is_home=True, dl=D["home"],
                   opp_def_mult=D["away"].get("def_mult", 1.0), **_kw)
    A = build_side(away_pb, policy_away, home_pb, is_home=False, dl=D["away"],
                   opp_def_mult=D["home"].get("def_mult", 1.0), **_kw)
    if GAPS is not None:
        gaps_info = GAPS.post(H, A, home_pb, game_date, gaps_info)
    if not H["pt"] or not A["pt"] or not H["sh"][0] or not A["sh"][0]:
        return {"error": "missing play-type or player data (run team_tracker --playbook/--synergy/--advanced)"}

    H["def_live"] = _def_plan(H["roster"], n_poss, ("stl", "fl"))
    A["def_live"] = _def_plan(A["roster"], n_poss, ("stl", "fl"))
    # Blocks land only on shot attempts. Scale by 1/(1-tov) of the offense
    # so the count still matches the per-possession rate.
    H["def_blk"] = _def_plan(H["roster"], n_poss, ("blk",),
                             scale=1.0 / max(0.05, 1.0 - A["tov"]))
    A["def_blk"] = _def_plan(A["roster"], n_poss, ("blk",),
                             scale=1.0 / max(0.05, 1.0 - H["tov"]))

    def possession(O, off_stats, defense, def_stats):
        # STL and FL on the defensive possession. Separate RNG, so the shot
        # stream and the score do not move. Not a season average pasted on.
        if defense is not None and defense.get("def_live"):
            _roll_def(rng_box, defense["def_live"], def_stats)
        if rng.random() < O["tov"]:
            names, cum = O.get("to") or (None, None)
            if names:
                off_stats[_pick(names, cum, rng.random())]["tov"] += 1
            return 0
        play = _pick(O["pt"], O["pc"], rng.random()) if O["pt"] else None
        pm = O["ppp_mult"].get(play, 1.0) if play else 1.0
        shooter = _pick(O["sh"][0], O["sh"][1], rng.random())
        s = off_stats[shooter]
        em = O["eff"].get(shooter, 1.0) * pm
        pts, made, is_three, n_fta = _apply_shot(O, shooter, s, em, rng)
        if defense is not None and defense.get("def_blk"):
            _roll_def(rng_box, defense["def_blk"], def_stats)
        if n_fta or made:
            if made:
                credit_assist(O, shooter, off_stats, rng_box)
            return pts
        if rng.random() < O["oreb"]:
            names, cum = O.get("orb") or (None, None)
            tracked = bool(names)
            if not names:
                names, cum = O["rb"]
            if names:
                who = _pick(names, cum, rng.random())
                off_stats[who]["reb"] += 1
                if tracked:
                    off_stats[who]["oreb"] += 1
        else:
            names, cum = (defense.get("drb") if defense else None) or (None, None)
            if not names:
                names, cum = (defense.get("rb") if defense else None) or (None, None)
            if names and rng_box.random() >= TEAM_REB_SHARE:
                def_stats[_pick(names, cum, rng.random())]["reb"] += 1
        return 0

    # ON-COURT ENGINE. The five on the floor decide each trip (oncourt.py); team ratings
    # are only a light prior. Lineups come from the same Floor controller court.py uses,
    # run once per game (it is deterministic), so the sim loop stays as fast as before.
    _oc_summary = None
    _oc_min = {"home": None, "away": None}
    _min_sum = {"home": {}, "away": {}}
    _min_n = 0
    _li_art = {"enabled": False, "status": "not_applicable"}
    _oc_state = {"h": 0, "a": 0, "xh": 0, "xa": 0}
    _active_fives = [None]  # snapshotted after replacements, before this event scores

    rng_form = random.Random((seed or 0) + 31337)
    _form = {"h": FORM.GameForm(H["roster"]), "a": FORM.GameForm(A["roster"])}

    def _oc_reset():
        _oc_state["h"] = _oc_state["a"] = 0
        _form["h"].draw(rng_form); _form["a"].draw(rng_form)
        if _oc_fouls_reset[0]:
            _oc_fouls_reset[0]()
    _oc_fouls_reset = [None]
    try:
        import bb_load as _BL
        _LQ4 = _BL.q4_on()
    except Exception:                                    # noqa: BLE001
        _BL, _LQ4 = None, False
    _cz = {"on": False, "mode": None, "eg": False, "close": False, "cl": False, "q4": False,
           "mc": {}, "ceff": {}, "fade": {}, "closers": None, "st": {}}
    rng_cz = random.Random((seed or 0) + 7777)
    _SE = {"d": 0.0, "mu": expected_regulation_margin(H, A, n_poss, _hb, lg_ppp_mean), "n": 0}
    _GT = {"on": False, "h": set(), "a": set(), "st": {"h": (), "a": ()}, "n": 0, "games": 0}
    if _kw.get("oc") and H.get("oc") and A.get("oc"):
        import floor as FLOOR
        _cz["on"] = CR.ON
        oc = _kw["oc"]
        def _sm(O, Opp, dl):
            return OC.SideModel(O, Opp, oc, off_scale=O["oc"]["off_scale"],
                                off_prior=O["oc"]["off_prior"],
                                def_prior_opp=O["oc"]["def_prior_opp"],
                                usage_w=O["oc_usage_w"], tov_mult=dl["tov_mult"],
                                oreb_mult=dl["oreb_mult"])
        SMH, SMA = _sm(H, A, D["home"]), _sm(A, H, D["away"])
        try:
            import sys as _sysli
            from pathlib import Path as _Pli
            _rootli = str(_Pli(__file__).resolve().parents[2])
            if _rootli not in _sysli.path:
                _sysli.path.insert(0, _rootli)
            import lineup_impact as _LI
            _li_art = _LI.load_for_game(game_date)
            if _li_art.get("enabled"):
                def _wrap_li(orig):
                    def _inner(off_names, def_names):
                        L = orig(off_names, def_names)
                        dlt = _LI.delta(off_names, def_names, _li_art)
                        if dlt:
                            L = dict(L)
                            adj = 1.0 + dlt
                            L["make2"] = (L.get("make2") or 0) * adj
                            L["make3"] = (L.get("make3") or 0) * adj
                            L["lineup_impact_adj"] = adj
                        return L
                    return _inner
                SMH.lineup = _wrap_li(SMH.lineup)
                SMA.lineup = _wrap_li(SMA.lineup)
        except Exception as _li_ex:  # noqa: BLE001
            _li_art = {"enabled": False, "status": "disabled", "reason": f"{type(_li_ex).__name__}: {_li_ex}"[:200]}

        def _benched(side_dl, roster):
            mm = side_dl.get("min_mult") or {}
            return {p["name"] for p in roster if mm and _pmult(mm, p["name"]) == 0.0}
        fh, fa = FLOOR.Floor(H["roster"]), FLOOR.Floor(A["roster"])
        lockH, lockA = _benched(D["home"], H["roster"]), _benched(D["away"], A["roster"])
        startH, startA = tuple(fh.on), tuple(fa.on)
        _GT["on"] = GARBAGE_TIME
        _GT["st"] = {"h": startH, "a": startA}
        schedH, schedA = [], []
        for _i in range(n_poss):
            schedH.append(tuple(fh.on)); fh.tick()
            schedA.append(tuple(fa.on)); fa.tick()
            if (2 * (_i + 1)) % FLOOR.SUB_CHECK_POSS == 0:
                fh.maybe_sub(locked=lockH); fa.maybe_sub(locked=lockA)
        schedH = _repair_schedule(schedH, H["roster"], n_poss)
        schedA = _repair_schedule(schedA, A["roster"], n_poss)
        planH = [SMH.lineup(schedH[i], schedA[i]) for i in range(n_poss)]
        planA = [SMA.lineup(schedA[i], schedH[i]) for i in range(n_poss)]
        drbH = [SMA.def_board(schedA[i]) for i in range(n_poss)]
        drbA = [SMH.def_board(schedH[i]) for i in range(n_poss)]
        otH, otA = SMH.lineup(startH, startA), SMA.lineup(startA, startH)
        drb_otH, drb_otA = SMA.def_board(startA), SMH.def_board(startH)
        if CR.ON:
            _brd = {p["name"]: (BR.by_name(p["name"]) or {}) for p in H["roster"] + A["roster"]}
            _cz["ceff"] = {n: v.get("clutch_eff", 1.0) for n, v in _brd.items()}
            _cz["fade"] = {n: v.get("fade_z", 0.0) for n, v in _brd.items()}
            clH = CR.tilt(otH, {n: _brd[n].get("clutch_use", 1.0) for n in startH if n in _brd})
            clA = CR.tilt(otA, {n: _brd[n].get("clutch_use", 1.0) for n in startA if n in _brd})
            _cz["closers"] = {"h": (clH, drb_otH), "a": (clA, drb_otA)}
        def _count_min(sched, roster):
            c = {p["name"]: 0 for p in roster}
            for five in sched:
                for nm in five:
                    c[nm] = c.get(nm, 0) + 1
            # Unrounded trip clock: 5 players * n_poss * (48/n_poss) = 240 exactly.
            # Published box minutes are rounded to 0.1 later and may not sum to 240.
            return {nm: (48.0 * v / n_poss) for nm, v in c.items()}
        _reg_min = {"home": _count_min(schedH, H["roster"]), "away": _count_min(schedA, A["roster"])}

        def _fives(i):
            # Planned fives only. Scoring pm uses the replacement-resolved event snapshot.
            return (schedH[i], schedA[i]) if i < n_poss else (startH, startA)

        # foul-outs / penalty state (reset every game in _oc_reset)
        _fo = {"h": set(), "a": set()}
        _tf = {"h": TeamFouls(), "a": TeamFouls()}
        _fo_adj = {"h": {}, "a": {}}            # trips moved off fouled-out men (minutes)
        _fo_n = {"games": 0, "outs": 0, "bonus_trips": 0}
        _rosterN = {"h": [p["name"] for p in H["roster"]], "a": [p["name"] for p in A["roster"]]}
        _rank = {p["name"]: FLOOR._size_rank(p) for p in H["roster"] + A["roster"]}
        _gmin = {p["name"]: (p.get("gmin") or 0.0) for p in H["roster"] + A["roster"]}
        _lcache, _dcache = {}, {}
        ot_poss_oc = max(1, int(round(n_poss * 5 / 48)))

        def _period(i):
            if i < n_poss:
                x = i * 4.0 / n_poss
                q = int(x)
                return q, (x - q) >= LAST2_FRAC_REG, False
            j = i - n_poss
            return 4 + j // ot_poss_oc, (j % ot_poss_oc) / ot_poss_oc >= LAST2_FRAC_OT, True

        def _roll_fouls(plan, stats, dk):
            """STL + FL for the defense on this trip (box RNG). Fouled-out men are skipped.
            -> number of team fouls committed."""
            nf, out = 0, _fo[dk]
            for name, key, pr in plan:
                if name in out:
                    continue
                if key == "fl" and PENALTY_MODEL and stats[name]["fl"] >= FOUL_OUT - 2:
                    pr *= FIVE_FOUL_CAUTION if stats[name]["fl"] >= FOUL_OUT - 1 else FOUR_FOUL_CAUTION
                if pr >= 1.0 or rng_box.random() < pr:
                    stats[name][key] += 1
                    if key == "fl":
                        nf += 1
                        if PENALTY_MODEL and stats[name]["fl"] >= FOUL_OUT:
                            out.add(name); _fo_n["outs"] += 1
            return nf

        def _lineup_now(home, i, count_trip=False):
            k, dk = ("h", "a") if home else ("a", "h")
            if i < n_poss:
                f_off, f_def = (schedH[i], schedA[i]) if home else (schedA[i], schedH[i])
            else:
                f_off, f_def = (startH, startA) if home else (startA, startH)
            if _cz["close"] and _cz.get("closers") and not (_fo[k] or _fo[dk] or _GT[k] or _GT[dk]):
                f_off, f_def = (startH, startA) if home else (startA, startH)
            out_o = (_fo[k] | _GT[k]) if (_GT[k] and i < n_poss) else _fo[k]
            out_d = (_fo[dk] | _GT[dk]) if (_GT[dk] and i < n_poss) else _fo[dk]
            o2 = replacement_five(f_off, out_o, _rosterN[k], _rank, _gmin)
            d2 = replacement_five(f_def, out_d, _rosterN[dk], _rank, _gmin)
            _active_fives[0] = (o2, d2) if home else (d2, o2)
            if count_trip and o2 != tuple(f_off):
                adj = _fo_adj[k]
                for a_, b_ in zip(f_off, o2):
                    if a_ != b_:
                        adj[a_] = adj.get(a_, 0) - 1; adj[b_] = adj.get(b_, 0) + 1
            SMo, SMd = (SMH, SMA) if home else (SMA, SMH)
            key = (home, o2, d2)
            if key not in _lcache:
                _lcache[key] = SMo.lineup(o2, d2)
            if (not home, d2) not in _dcache:
                _dcache[(not home, d2)] = SMd.def_board(d2)
            if _cz["close"] and _cz.get("closers") and not (out_o or out_d):
                return _cz["closers"][k]
            return _lcache[key], _dcache[(not home, d2)]

        def _fouls_reset():
            _fo_n["games"] += 1
            for kk in ("h", "a"):
                _fo[kk].clear(); _tf[kk] = TeamFouls(); _GT[kk].clear()
            _GT["games"] += 1
        _oc_fouls_reset[0] = _fouls_reset
        rng_run = random.Random((seed or 0) + 777001)
        _lp_frac = (LAPSE_P * (LAPSE_LEN_MIN + LAPSE_LEN_MAX) / 2.0)
        _lp_frac = _lp_frac / (1.0 + _lp_frac)
        _LAPSE_BASE = 1.0 / (1.0 + LAPSE_B * _lp_frac) if LAPSES_ON else 1.0
        _RUN = {"m": {"h": 1.0, "a": 1.0}, "lapse": {"h": 0, "a": 0}, "rest": {"h": False, "a": False},
                "to_done": set(), "seq": [], "runs10": 0, "games": 0, "timeouts": 0, "lapses": 0, "max_run": 0}

        def _runs_close():
            if not _RUN["seq"] and not _RUN["games"]:
                return
            cur, n = None, 0
            for sd_, p_ in _RUN["seq"] + [("end", 0)]:
                if p_ <= 0 and sd_ != "end":
                    continue
                if sd_ == cur:
                    n += p_
                else:
                    if n >= 10: _RUN["runs10"] += 1
                    _RUN["max_run"] = max(_RUN["max_run"], n)
                    cur, n = sd_, p_
            _RUN["seq"] = []

        def _runs_reset():
            _runs_close()
            _RUN["games"] += 1
            _RUN["lapse"] = {"h": 0, "a": 0}; _RUN["rest"] = {"h": False, "a": False}; _RUN["to_done"] = set()
        _fr0 = _fouls_reset
        def _fouls_reset():
            _fr0(); _runs_reset()
        _oc_fouls_reset[0] = _fouls_reset

        def possession(O, off_stats, defense, def_stats):
            k = "h" if O is H else "a"
            dk = "a" if k == "h" else "h"
            i = _oc_state[k]
            if TIMEOUTS_ON and i < n_poss:
                x = i * 4.0 / n_poss; q = int(x); f = x - q
                for slot, thr in ((0, 5.0 / 12.0), (1, 9.0 / 12.0)):
                    if f >= thr and (q, slot) not in _RUN["to_done"]:
                        _RUN["to_done"].add((q, slot)); _RUN["timeouts"] += 1
                        _RUN["lapse"] = {"h": 0, "a": 0}                # momentum reset
                        _RUN["rest"] = {"h": True, "a": True}           # short rest for both fives
            m = 1.0
            if LAPSES_ON:
                if _RUN["lapse"][dk] <= 0 and rng_run.random() < LAPSE_P:
                    _RUN["lapse"][dk] = rng_run.randint(LAPSE_LEN_MIN, LAPSE_LEN_MAX); _RUN["lapses"] += 1
                m = _LAPSE_BASE * ((1.0 + LAPSE_B) if _RUN["lapse"][dk] > 0 else 1.0)
                if _RUN["lapse"][dk] > 0:
                    _RUN["lapse"][dk] -= 1
            if _RUN["rest"][k]:
                m *= TO_REST_EFF; _RUN["rest"][k] = False
            _RUN["m"][k] = m
            p_ = _poss_core(O, off_stats, defense, def_stats)
            _pm(min(_oc_state[k] - 1, n_poss - 1) if _cz["eg"] else _oc_state[k] - 1, p_, k == "h",
                off_stats if k == "h" else def_stats, def_stats if k == "h" else off_stats)
            _RUN["seq"].append((k, p_))
            return p_

        def _poss_core(O, off_stats, defense, def_stats):
            home = O is H
            k = "h" if home else "a"
            dk = "a" if home else "h"
            i = _oc_state[k]; _oc_state[k] = i + 1
            if _cz["eg"]:
                i = min(i, n_poss - 1)
            if i < n_poss:
                L, drb = (planH[i], drbH[i]) if home else (planA[i], drbA[i])
            else:
                L, drb = (otH, drb_otH) if home else (otA, drb_otA)
                _oc_state["x" + k] += 1
            nf = 0
            if defense is not None and defense.get("def_live"):
                nf = _roll_fouls(defense["def_live"], def_stats, dk)
            # Always resolve both actual fives before any early return (bonus FTs too).
            L, drb = _lineup_now(home, i, count_trip=True)
            if PENALTY_MODEL:
                if nf:
                    per, last2, ot = _period(i)
                    pen = _tf[dk].add(nf, per, last2, ot)
                    if pen and rng.random() < 1.0 - (1.0 - BONUS_NONSHOOT) ** pen:
                        _fo_n["bonus_trips"] += 1
                        return bonus_trip(L, off_stats, rng)
            cz_eff, cz_cl, cz_q4 = 1.0, False, False
            if _cz["on"]:
                mode = (_cz["mode"] or {}).get(k)
                if mode:
                    L = CR.with_mode(L, mode, _cz["mc"])
                    cz_eff = CR.MODE_EFF.get(mode, 1.0)
                cz_eff *= CR.CRUNCH_NORM
                cz_cl, cz_q4 = _cz["cl"], _cz["q4"]
            if rng.random() < L["tov"]:
                names, cum = L["to"]
                if names:
                    off_stats[_pick(names, cum, rng.random())]["tov"] += 1
                return 0
            fm = _form[k]
            for k2 in range(OC.PUTBACK_MAX + 1):
                play, shooter, prel = OC.pick_play_shooter(L, k2 > 0, rng, fm)
                pm = L["ppp_mult"].get(play, 1.0) if play else 1.0
                s = off_stats[shooter]
                em = L["eff"].get(shooter, 1.0) * pm * prel * fm.eff(shooter)
                em *= _RUN["m"][k]
                if SCORE_EFF_K:
                    _lo = _SE["d"] if home else -_SE["d"]
                    em *= 1.0 - SCORE_EFF_K * max(-SCORE_EFF_CAP, min(SCORE_EFF_CAP, _lo))
                if _cz["on"]:
                    em *= cz_eff
                    if cz_cl:
                        em *= _cz["ceff"].get(shooter, 1.0) * CR.CLUTCH_LG
                    if cz_q4:
                        em *= 1.0 - CR.FADE_K * _cz["fade"].get(shooter, 0.0) * min(1.2, (_gmin.get(shooter) or 0.0) / 36.0)
                        if _LQ4 and shooter in L.get("fat", {}):
                            _fp, _fr = L["fat"][shooter]
                            em *= 1.0 - _BL.Q4_K * _BL.live(_fp, _fr, _gmin.get(shooter) or 0.0, 100.0, _cz["fade"].get(shooter, 0.0)) / 100.0
                pts, made, is_three, n_fta = _apply_shot(L, shooter, s, em, rng)
                if not n_fta or made:
                    fm.result(shooter, made)
                if defense is not None and defense.get("def_blk"):
                    _roll_def(rng_box, defense["def_blk"], def_stats, _fo[dk])
                if n_fta or made:
                    if made:
                        credit_assist(L, shooter, off_stats, rng_box)
                    return pts
                if k2 < OC.PUTBACK_MAX and rng.random() < L["oreb"]:
                    names, cum = L["orb"]
                    tracked = bool(names)
                    if not names:
                        names, cum = L["rb"]
                    if names:
                        who = _pick(names, cum, rng.random())
                        off_stats[who]["reb"] += 1
                        if tracked:
                            off_stats[who]["oreb"] += 1
                    continue
                if drb[0] and rng_box.random() >= TEAM_REB_SHARE:
                    def_stats[_pick(drb[0], drb[1], rng.random())]["reb"] += 1
                return 0
            return 0

        def _oc_finish():
            per = 48.0 / n_poss
            for side, key, start in (("home", "xh", startH), ("away", "xa", startA)):
                if _min_sum.get(side) and _min_n:
                    keys = set(_min_sum[side]) | set(start)
                    # Per-sim minutes already include foul/garbage trip moves and OT extras.
                    m = {nm: round(_min_sum[side].get(nm, 0.0) / max(1, _min_n), 1) for nm in keys}
                else:
                    m = dict(_reg_min[side])
                    extra = _oc_state[key] / max(1, sims) * per
                    for nm in start:
                        m[nm] = round(m.get(nm, 0.0) + extra, 1)
                    for nm, dv in _fo_adj["h" if side == "home" else "a"].items():
                        m[nm] = round(max(0.0, m.get(nm, 0.0) + dv / max(1, sims) * per), 1)
                _oc_min[side] = m
            _oc_summary["fouls"] = {"foul_outs_per_game": round(_fo_n["outs"] / max(1, _fo_n["games"]), 3),
                                    "bonus_trips_per_game": round(_fo_n["bonus_trips"] / max(1, _fo_n["games"]), 2),
                                    "penalty_model": PENALTY_MODEL, "bonus_nonshoot": BONUS_NONSHOOT,
                                    "bonus_ft_carve": BONUS_FT_CARVE}
            _runs_close()
            _oc_summary["runs_timeouts"] = {"tv_timeouts": TIMEOUTS_ON, "def_lapses": LAPSES_ON, "lapse_p": LAPSE_P, "lapse_b": LAPSE_B,
                                            "runs10_per_game": round(_RUN["runs10"] / max(1, _RUN["games"]), 3),
                                            "timeouts_per_game": round(_RUN["timeouts"] / max(1, _RUN["games"]), 2),
                                            "lapses_per_game": round(_RUN["lapses"] / max(1, _RUN["games"]), 2),
                                            "max_run": _RUN["max_run"], "target_runs10": 1.5}
            _oc_summary["garbage_time"] = {"on": _GT["on"], "q4_lead": GT_Q4_LEAD, "q3_lead": GT_Q3_LEAD,
                                           "blowout_rate": round(_GT["n"] / max(1, _GT["games"]), 3)}
        _oc_summary = {
            "engine": "oncourt", "K": round(oc["K"], 4), "lg_ortg": round(oc.get("lg_ortg") or 0, 1),
            "w_off": OC.W_OFF, "w_def": OC.W_DEF,
            "home": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in H["oc"].items()},
            "away": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in A["oc"].items()},
            "starters_home": list(startH), "starters_away": list(startA),
            "unique_lineups_home": len(set(schedH)), "unique_lineups_away": len(set(schedA)),
        }
    else:
        def _oc_finish():
            return None
        _fives = None

    _mu_model = None
    _mu_diag = {"status": "unavailable", "enabled": False}
    _mu_batch = 1
    _baseH = list(schedH) if "schedH" in locals() else None
    _baseA = list(schedA) if "schedA" in locals() else None
    try:
        import os as _os
        try:
            import minutes_uncertainty as MU
        except ImportError:
            import sys as _sys
            from pathlib import Path as _P
            _root = str(_P(__file__).resolve().parents[2])
            if _root not in _sys.path:
                _sys.path.insert(0, _root)
            import minutes_uncertainty as MU
        _mu_on = _os.environ.get("LB_MINUTES_UNCERTAINTY", "1").strip().lower() not in ("0", "false", "off", "no")
        if _baseH is not None:
            _mu_model = MU.prepare_game(
                H["roster"], A["roster"], as_of=game_date,
                home_players=home_pb.get("players"), away_players=away_pb.get("players"),
                enabled=_mu_on)
            _mu_diag = MU.diagnostics(_mu_model)
            if _mu_on and sims:
                cap_raw = _os.environ.get("LB_MINUTES_UNIQUE_CAP", "").strip()
                cap_n = None
                if cap_raw and cap_raw.lower() not in ("0", "none", "off", "no"):
                    try:
                        cap_n = max(1, int(cap_raw))
                    except ValueError:
                        cap_n = None
                if cap_n is None:
                    max_sched = max(1, int(sims))
                    _mu_diag["unique_cap_policy"] = "one_schedule_per_sim_no_arbitrary_cap"
                    _mu_diag["unique_schedule_cap"] = None
                else:
                    max_sched = min(cap_n, max(1, int(sims)))
                    _mu_diag["unique_cap_policy"] = "explicit_LB_MINUTES_UNIQUE_CAP"
                    _mu_diag["unique_schedule_cap"] = cap_n
                _mu_batch = max(1, (int(sims) + max_sched - 1) // max_sched)
                _mu_diag["unique_schedule_target"] = max_sched
                _mu_diag["rebuild_every"] = _mu_batch
    except Exception as _mu_ex:                                  # noqa: BLE001
        _mu_model = None
        _mu_diag = {"status": "unavailable", "enabled": False,
                    "reason": f"{type(_mu_ex).__name__}: {_mu_ex}"[:200],
                    "method": "fallback_not_learned"}

    home_scores, away_scores, home_wins = [], [], 0
    hacc, aacc = _blank(H["roster"]), _blank(A["roster"])
    gh, ga = {}, {}            # per-game points tails per player (form.py verification)
    ot_games = 0
    ties_after_ot = 0
    # Five minutes of the same possession rate as regulation (48 minutes).
    ot_poss = max(1, int(round(n_poss * 5 / 48)))

    # quarter splits (regulation trips cut in four by order) + OT, and on-floor +/-
    qacc = {"home": [0.0] * 5, "away": [0.0] * 5}

    def _pm(i, pts, home_scored, hs, as_):
        if not pts or _fives is None:
            return
        f_h, f_a = _active_fives[0]
        PM.credit(hs, as_, f_h, f_a, pts, home_scored)
        if pm_observer is not None:
            pm_observer({"run": _si, "trip": i, "ot": i >= n_poss,
                         "home_five": list(f_h), "away_five": list(f_a),
                         "points": pts, "home_scored": home_scored})

    cz_clutch_from = n_poss - int(round(n_poss * CR.CLUTCH_MIN / 48.0))
    cz_q4_from = (3 * n_poss) // 4
    cz_qend = {int(round(n_poss * qq / 4.0)) - 1 for qq in (1, 2, 3)}

    def _cz_heave(side, i, stats):
        """End-of-quarter heave (40+ ft, under 3 s): a three at HEAVE_MAKE, no foul."""
        L, _ = _lineup_now(side == "h", min(i, n_poss - 1))
        names, cum = L.get("sh") or (None, None)
        if not names:
            return 0
        who = _pick(names, cum, rng_cz.random())
        if who not in stats:
            return 0
        s = stats[who]
        s["fga"] += 1; s["tpa"] += 1
        _cz["st"]["heaves"] = _cz["st"].get("heaves", 0) + 1
        if rng_cz.random() < CR.HEAVE_MAKE:
            s["fgm"] += 1; s["tpm"] += 1; s["pts"] += 3
            _cz["st"]["heave_makes"] = _cz["st"].get("heave_makes", 0) + 1
            return 3
        return 0

    def _cz_endgame(hpts, apts, hs, as_, closers_game):
        """Last ENDGAME_TRIPS trip pairs as a clock-aware endgame (crunch.endgame)."""
        T = CR.ENDGAME_TRIPS * 2880.0 / n_poss
        _cz["eg"] = True; _cz["q4"] = True
        _cz["cl"] = abs(hpts - apts) <= CR.CLUTCH_MARGIN + 3
        _cz["close"] = _cz["cl"] and closers_game
        st = {"h": hs, "a": as_}
        last = n_poss - 1

        def _lineup(side):
            return _lineup_now(side == "h", last)[0]

        def shoot(side, mode):
            _cz["mode"] = {side: mode} if mode else None
            p = possession(H, hs, A, as_) if side == "h" else possession(A, as_, H, hs)
            _cz["mode"] = None
            if p:
                qacc["home" if side == "h" else "away"][3] += p
            return p

        def _fts(side, who, n, ftp):
            s = st[side][who]; pts = 0
            for _ in range(n):
                s["fta"] += 1
                if rng_cz.random() < ftp:
                    s["ftm"] += 1; s["pts"] += 1; pts += 1
            return pts

        def _foul_by(side):
            oth = "a" if side == "h" else "h"
            five = list(_lineup(oth).get("sh", ([],))[0]) or [p["name"] for p in (A if oth == "a" else H)["roster"][:5]]
            nm = five[int(rng_cz.random() * len(five))]
            if nm in st[oth]:
                st[oth][nm]["fl"] += 1
                if PENALTY_MODEL and st[oth][nm]["fl"] >= FOUL_OUT and nm not in _fo[oth]:
                    _fo[oth].add(nm); _fo_n["outs"] += 1

        def ft2(side):
            L = _lineup(side)
            who = CR.ft_shooter(L, rng_cz, _pick)
            if who is None or who not in st[side]:
                return 0
            _foul_by(side)
            L = _lineup(side)  # replacement is on court for these FTs
            p = _fts(side, who, 2, (L.get("ft_pct") or {}).get(who) or LG_FT_PCT_DEFAULT)
            if p:
                qacc["home" if side == "h" else "away"][3] += p
                _pm(last, p, side == "h", hs, as_)
            return p

        def foul_up3(side):
            L = _lineup(side)
            names, cum = L.get("sh") or (None, None)
            if not names:
                return 0
            who = _pick(names, cum, rng_cz.random())
            if who not in st[side]:
                return 0
            _foul_by(side)
            L = _lineup(side)
            ftp = (L.get("ft_pct") or {}).get(who) or LG_FT_PCT_DEFAULT
            p = _fts(side, who, 1, ftp)
            if p:
                qacc["home" if side == "h" else "away"][3] += p
                _pm(last, p, side == "h", hs, as_)
            if p:       # down 2: miss the second on purpose, hope for the board
                st[side][who]["fta"] += 1
                if rng_cz.random() < CR.OREB_FT_MISS:
                    _cz["st"]["up3_putback"] = _cz["st"].get("up3_putback", 0) + 1
                    p += shoot(side, None)
            else:
                extra_ft = _fts(side, who, 1, ftp)
                p += extra_ft
                qacc["home" if side == "h" else "away"][3] += extra_ft
                _pm(last, extra_ft, side == "h", hs, as_)
            if p:
                qacc["home" if side == "h" else "away"][3] += 0   # shoot() already logged its own
            return p

        def _tot(k):
            return sum(v[k] for v in hs.values()) + sum(v[k] for v in as_.values())
        d0 = abs(hpts - apts)
        bk = "close" if d0 <= 8 else "blow" if d0 >= 12 else "mid"
        f0, l0 = _tot("fta"), _tot("fl")
        sc = CR.endgame(T, {"h": hpts, "a": apts}, "h", shoot, ft2, foul_up3, rng_cz, _cz["st"])
        S_ = _cz["st"]
        S_["eg_n_" + bk] = S_.get("eg_n_" + bk, 0) + 1
        S_["eg_fta_" + bk] = S_.get("eg_fta_" + bk, 0) + _tot("fta") - f0
        S_["eg_fl_" + bk] = S_.get("eg_fl_" + bk, 0) + _tot("fl") - l0
        _cz["eg"] = False; _cz["mode"] = None; _cz["cl"] = _cz["close"] = False
        _oc_state["h"] = max(_oc_state["h"], n_poss); _oc_state["a"] = max(_oc_state["a"], n_poss)
        return sc["h"], sc["a"]

    _pr_h, _pr_a = {}, {}
    _mu_unique = 0
    for _si in range(sims):
        if _mu_model and _mu_model.get("enabled") and _baseH is not None and _si % _mu_batch == 0:
            import random as _rnd_mu
            try:
                import minutes_uncertainty as _MU
            except ImportError:
                _MU = None
            if _MU is not None:
                _sampled = _MU.sample_pair_from_rosters(
                    _mu_model, _rnd_mu.Random((seed or 0) + 771089 + _si),
                    H["roster"], A["roster"])
                schedH, tmpH = _MU.apply_sample(_baseH, H["roster"], _sampled["home"], n_poss, _repair_schedule)
                schedA, tmpA = _MU.apply_sample(_baseA, A["roster"], _sampled["away"], n_poss, _repair_schedule)
                if "_gmin" in locals():
                    _gmin.update({p["name"]: float(p.get("gmin") or 0.0) for p in list(tmpH) + list(tmpA) if p.get("name")})
                if "_count_min" in locals() and "_reg_min" in locals():
                    _reg_min["home"] = _count_min(schedH, H["roster"])
                    _reg_min["away"] = _count_min(schedA, A["roster"])
                if "SMH" in locals() and "SMA" in locals():
                    planH = [SMH.lineup(schedH[i], schedA[i]) for i in range(n_poss)]
                    planA = [SMA.lineup(schedA[i], schedH[i]) for i in range(n_poss)]
                    drbH = [SMA.def_board(schedA[i]) for i in range(n_poss)]
                    drbA = [SMH.def_board(schedH[i]) for i in range(n_poss)]
                _mu_unique += 1
        hs, as_ = _blank(H["roster"]), _blank(A["roster"])
        hpts = apts = 0
        _oc_reset()
        _xh0, _xa0 = _oc_state.get("xh", 0), _oc_state.get("xa", 0)
        _fo_snap = None
        if "_fo_adj" in locals():
            _fo_snap = {"h": dict(_fo_adj.get("h") or {}), "a": dict(_fo_adj.get("a") or {})}
        CZ = _cz["on"]
        eg_start = n_poss - CR.ENDGAME_TRIPS if CZ else n_poss
        closers_game = CZ and rng_cz.random() < CR.CLOSE_P
        cz_after = None
        for i in range(eg_start):
            q = (i * 4) // n_poss
            _SE["d"] = (hpts - apts) - _SE["mu"] * (i / n_poss)
            if _GT["on"] and not _GT["h"]:
                d_, x_ = abs(hpts - apts), i * 4.0 / n_poss
                if (x_ >= GT_Q4_X and d_ > GT_Q4_LEAD) or (x_ >= GT_LATE_Q3_X and d_ > GT_Q3_LEAD):
                    _GT["h"].update(_GT["st"]["h"]); _GT["a"].update(_GT["st"]["a"]); _GT["n"] += 1
            if CZ:
                d = hpts - apts
                _cz["cl"] = i >= cz_clutch_from and abs(d) <= CR.CLUTCH_MARGIN
                _cz["close"] = _cz["cl"] and closers_game
                _cz["q4"] = i >= cz_q4_from
                _cz["mode"] = None
                if i in cz_qend:
                    sd_ = "h" if rng_cz.random() < 0.5 else "a"
                    ot_ = "a" if sd_ == "h" else "h"
                    if rng_cz.random() < CR.P_2FOR1:
                        _cz["mode"] = {sd_: "quick", ot_: "hold"}
                        t_left = rng_cz.random() * 8.0          # clock left for the 2-for-1 side's extra trip
                        cz_after = (sd_, "heave" if t_left < CR.HEAVE_T else "end_clock")
                        _cz["st"]["two_for_one"] = _cz["st"].get("two_for_one", 0) + 1
                    else:
                        _cz["mode"] = {ot_: "hold"}
                        cz_after = (sd_, "heave") if rng_cz.random() < CR.P_HEAVE_HOLD else None
                    _cz["st"]["q_end"] = _cz["st"].get("q_end", 0) + 1
            if CZ and i in cz_qend:
                _e0 = (sum(v["pts"] - v["ftm"] for v in hs.values()) + sum(v["pts"] - v["ftm"] for v in as_.values()),
                       sum(v["fga"] for v in hs.values()) + sum(v["fga"] for v in as_.values()))
            ph = possession(H, hs, A, as_)
            pa = possession(A, as_, H, hs)
            if CZ and i in cz_qend and cz_after:
                sd_, kind = cz_after
                _cz["mode"] = None
                if kind == "heave":
                    x = _cz_heave(sd_, i, hs if sd_ == "h" else as_)
                    _pm(i, x, sd_ == "h", hs, as_)
                else:
                    _cz["mode"] = {sd_: "end_clock"}
                    _oc_state[sd_] -= 1          # same floor, no extra schedule slot
                    x = possession(H, hs, A, as_) if sd_ == "h" else possession(A, as_, H, hs)
                    _cz["mode"] = None
                if sd_ == "h":
                    ph += x
                else:
                    pa += x
                cz_after = None
            if CZ and i in cz_qend:
                S_ = _cz["st"]
                S_["eoq_pts"] = S_.get("eoq_pts", 0) + sum(v["pts"] - v["ftm"] for v in hs.values()) + sum(v["pts"] - v["ftm"] for v in as_.values()) - _e0[0]
                S_["eoq_fga"] = S_.get("eoq_fga", 0) + sum(v["fga"] for v in hs.values()) + sum(v["fga"] for v in as_.values()) - _e0[1]
            hpts += ph; apts += pa
            qacc["home"][q] += ph; qacc["away"][q] += pa
        if CZ:
            hpts, apts = _cz_endgame(hpts, apts, hs, as_, closers_game)
        reg_h, reg_a = hpts, apts
        if hpts == apts:
            ot_games += 1
            # Regulation is over and the score is level. Play 5-minute
            # overtimes, same possession sim, until somebody leads.
            # Twenty full periods is far past any real game; the tail is
            # only so a stuck streak cannot loop forever or finish tied.
            periods = 0
            if CZ:
                _cz["cl"] = True; _cz["q4"] = True; _cz["close"] = False
            while hpts == apts and periods < 20:
                periods += 1
                for _ in range(ot_poss):
                    hpts += possession(H, hs, A, as_)
                    apts += possession(A, as_, H, hs)
            guard = 0
            while hpts == apts and guard < 400:
                guard += 1
                hpts += possession(H, hs, A, as_)
                if hpts != apts:
                    break
                apts += possession(A, as_, H, hs)
            if hpts == apts:
                raise RuntimeError("overtime guard exhausted; refusing fabricated winning point")
            qacc["home"][4] += hpts - reg_h; qacc["away"][4] += apts - reg_a
        home_scores.append(hpts); away_scores.append(apts)
        # Fixed pre-sim score-effect reference: do not update mu from prior MC runs.
        _SE["d"] = 0.0
        if hpts > apts:
            home_wins += 1
        elif hpts == apts:
            ties_after_ot += 1
        for side_st, gacc in ((hs, gh), (as_, ga)):
            for nm, st in side_st.items():
                x = st["pts"]; g = gacc.setdefault(nm, [0, 0.0, 0.0, 0, 0, 0, 0, 0, 0.0])
                g[0] += 1; g[1] += x; g[2] += x * x; g[8] += x * x * x
                g[3] += x >= 30; g[4] += x >= 40; g[5] += x >= 50; g[6] += x >= 60
                g[7] = max(g[7], x)
        if "_reg_min" in locals() and _reg_min.get("home") is not None:
            mins_h, mins_a = dict(_reg_min["home"]), dict(_reg_min["away"])
        else:
            mins_h = {p["name"]: round(float(p.get("gmin") or 0.0), 1) for p in H["roster"]}
            mins_a = {p["name"]: round(float(p.get("gmin") or 0.0), 1) for p in A["roster"]}
        per_min = 48.0 / max(1, n_poss)
        if "_fo_adj" in locals() and _fo_snap is not None:
            for planned, letter in ((mins_h, "h"), (mins_a, "a")):
                adj = _fo_adj.get(letter) or {}
                snap = _fo_snap.get(letter) or {}
                for nm in set(planned) | set(adj) | set(snap):
                    planned[nm] = max(0.0, float(planned.get(nm, 0.0) or 0.0)
                                      + (adj.get(nm, 0) - snap.get(nm, 0)) * per_min)
        extra_h = (_oc_state.get("xh", 0) - _xh0) * per_min
        extra_a = (_oc_state.get("xa", 0) - _xa0) * per_min
        if extra_h and "startH" in locals():
            for nm in startH:
                mins_h[nm] = float(mins_h.get(nm, 0.0) or 0.0) + extra_h
        if extra_a and "startA" in locals():
            for nm in startA:
                mins_a[nm] = float(mins_a.get(nm, 0.0) or 0.0) + extra_a
        if "_mac" not in locals():
            _mac = {"n": 0, "home_unrounded": 0.0, "away_unrounded": 0.0,
                    "home_rounded": 0.0, "away_rounded": 0.0,
                    "home_un_min": None, "home_un_max": None,
                    "away_un_min": None, "away_un_max": None, "ot_poss_sum": 0.0}
        uh = sum(float(v or 0.0) for v in (mins_h or {}).values())
        ua = sum(float(v or 0.0) for v in (mins_a or {}).values())
        rh = sum(round(float(v or 0.0), 1) for v in (mins_h or {}).values())
        ra = sum(round(float(v or 0.0), 1) for v in (mins_a or {}).values())
        _mac["n"] += 1
        _mac["home_unrounded"] += uh
        _mac["away_unrounded"] += ua
        _mac["home_rounded"] += rh
        _mac["away_rounded"] += ra
        _mac["home_un_min"] = uh if _mac["home_un_min"] is None else min(_mac["home_un_min"], uh)
        _mac["home_un_max"] = uh if _mac["home_un_max"] is None else max(_mac["home_un_max"], uh)
        _mac["away_un_min"] = ua if _mac["away_un_min"] is None else min(_mac["away_un_min"], ua)
        _mac["away_un_max"] = ua if _mac["away_un_max"] is None else max(_mac["away_un_max"], ua)
        if "_xh0" in locals():
            _mac["ot_poss_sum"] += float((_oc_state.get("xh", 0) - _xh0) or 0)
        for side_st, pr, mins in ((hs, _pr_h, mins_h), (as_, _pr_a, mins_a)):
            for nm, st in side_st.items():
                vec = []
                for k in PR_KEYS:
                    if k == "min":
                        vec.append(round(float(mins.get(nm, 0.0) or 0.0), 1))
                    elif k == "pm" and _fives is None:
                        vec.append(None)  # legacy no-floor model cannot identify on-court pm
                    else:
                        vec.append(int(round(st.get(k, 0) or 0)))
                pr.setdefault(nm, []).append(vec)
        _min_n += 1
        for side, mins in (("home", mins_h), ("away", mins_a)):
            for nm, mv in (mins or {}).items():
                _min_sum[side][nm] = _min_sum[side].get(nm, 0.0) + float(mv or 0.0)
        for nm, st in hs.items():
            for k, v in st.items():
                hacc[nm][k] += v
        for nm, st in as_.items():
            for k, v in st.items():
                aacc[nm][k] += v

    def dist(xs):
        xs = sorted(xs); n = len(xs)
        return {"mean": round(statistics.mean(xs), 1), "std": round(statistics.pstdev(xs), 1),
                "p5": xs[int(0.05 * n)], "p95": xs[int(0.95 * n)]}

    _oc_finish()

    def _tails(g):
        if not g or not g[0]:
            return None
        n, m = g[0], g[1] / g[0]
        sd = max(0.0, g[2] / n - m * m) ** 0.5
        sk = ((g[8] / n - 3 * m * g[2] / n + 2 * m ** 3) / sd ** 3) if sd > 0 else 0.0
        return {"sd": round(sd, 2), "cv": round(sd / m, 3) if m else None, "skew": round(sk, 3),
                "mean": round(m, 2),
                "p30": round(g[3] / n, 4), "p40": round(g[4] / n, 4), "p50": round(g[5] / n, 5),
                "p60": round(g[6] / n, 5), "max": int(g[7])}

    def lines(acc, roster, mins=None, gtab=None):
        gm = mins or {p["name"]: p["gmin"] for p in roster}
        by = {p["name"]: p for p in roster}

        def counted(st, key, nm):
            pl = by.get(nm)
            if not pl or not pl.get(f"{key}_div_kind"):
                return None
            return round(st.get(key, 0.0) / sims, 1)

        out = []
        for nm, st in acc.items():
            fga, fgm = st["fga"] / sims, st["fgm"] / sims
            tpa, tpm = st["tpa"] / sims, st["tpm"] / sims
            out.append({"name": nm, "min": round(gm.get(nm, 0), 1),
                        "pts": round(st["pts"] / sims, 1), "reb": round(st["reb"] / sims, 1),
                        "oreb": round(st["oreb"] / sims, 1),
                        "ast": round(st["ast"] / sims, 1),
                        "stl": counted(st, "stl", nm),
                        "blk": counted(st, "blk", nm),
                        "fl": counted(st, "fl", nm),
                        "tov": round(st["tov"] / sims, 1),
                        "fgm": round(fgm, 1), "fga": round(fga, 1),
                        "fg_pct": round(100 * fgm / fga) if fga else 0,
                        "tpm": round(tpm, 1), "tpa": round(tpa, 1),
                        "tp_pct": round(100 * tpm / tpa) if tpa else 0,
                        "ftm": round(st["ftm"] / sims, 1), "fta": round(st["fta"] / sims, 1),
                        "dreb": round((st["reb"] - st["oreb"]) / sims, 1),
                        "pm": round(st.get("pm", 0.0) / sims, 1) if _fives is not None else None,
                        "pts_games": _tails((gtab or {}).get(nm))})
        return sorted(out, key=lambda x: -x["pts"])

    _mu_out = dict(_mu_diag or {})
    _mu_out["unique_schedules_built"] = _mu_unique if "_mu_unique" in locals() else 0
    try:
        import minutes_uncertainty as _MUdiv
        _mu_out.update(_MUdiv.schedule_diversity(
            sims, _mu_out["unique_schedules_built"],
            cap=_mu_out.get("unique_schedule_cap")))
    except Exception:
        pass
    try:
        import shot_context as _SHCg
        _shot_ctx = _SHCg.inspect_nba_game(home_pb, away_pb)
    except Exception as _sc_ex:
        _shot_ctx = {"available_fields": [], "unavailable_fields": ["per_shot_loc_x", "shot_clock", "closest_defender_distance"],
                     "error": f"{type(_sc_ex).__name__}: {_sc_ex}"[:160], "completeness": "season_zones_only_not_360"}

    pub = publish_score_samples(home_scores, away_scores)
    hs_pub, as_pub = pub["home_scores"], pub["away_scores"]
    return {"n_poss": n_poss, "sims": sims, "oncourt": _oc_summary, "playoff": mode == "playoff",
            "cup": mode == "cup", "mode": mode, "rotation": rotation,
            "pace_mult": ctx_pace, "eff_mult": ctx_eff, "game_date": game_date,
            "home_coach": coach_info.get("home_coach"),
            "away_coach": coach_info.get("away_coach"),
            "home_coach_spec": coach_info.get("home_coach_spec"),
            "away_coach_spec": coach_info.get("away_coach_spec"),
            "home_staff": coach_info.get("home_staff") or [],
            "away_staff": coach_info.get("away_staff") or [],
            "coach_fail_closed": bool(coach_info.get("coach_fail_closed")),
            "coach_errors": coach_info.get("coach_errors") or {},
            "coach_note": coach_info.get("coach_note"),
            "dials": D, "dials_active": dials_active(D),
            "intensity_home": ih, "intensity_away": ia, "home_pts_bonus": _hb,
            "quarters_mean": [{"home": round(qacc["home"][i] / sims, 1), "away": round(qacc["away"][i] / sims, 1)}
                              for i in range(4)],
            "ot_mean": {"home": round(qacc["home"][4] / sims, 2), "away": round(qacc["away"][4] / sims, 2),
                        "share": round(ot_games / sims, 3)},
            "minutes_home": home_pb.get("minutes_report"),
            "minutes_away": away_pb.get("minutes_report"),
            "minutes_uncertainty": _mu_out,
            "minutes_convention": (
                {
                    "regulation_team_minutes": 240.0,
                    "ot_period_team_minutes": 25.0,
                    "player_box_rounding": 0.1,
                    "engine_clock": "trips * 48 / n_poss; foul/garbage replacements are trip-for-trip zero-sum",
                    "strict_published_sum_invariant": False,
                    "unrounded_home_mean": round(_mac["home_unrounded"] / max(1, _mac["n"]), 4),
                    "unrounded_away_mean": round(_mac["away_unrounded"] / max(1, _mac["n"]), 4),
                    "published_rounded_home_mean": round(_mac["home_rounded"] / max(1, _mac["n"]), 4),
                    "published_rounded_away_mean": round(_mac["away_rounded"] / max(1, _mac["n"]), 4),
                    "unrounded_home_min": round(_mac["home_un_min"], 4) if _mac["home_un_min"] is not None else None,
                    "unrounded_home_max": round(_mac["home_un_max"], 4) if _mac["home_un_max"] is not None else None,
                    "note": "Unrounded regulation trip sums equal 240. Published 0.1 box minutes and discrete OT possessions may not sum to 240/265/290.",
                } if "_mac" in locals() else {
                    "regulation_team_minutes": 240.0,
                    "ot_period_team_minutes": 25.0,
                    "player_box_rounding": 0.1,
                    "strict_published_sum_invariant": False,
                }
            ),
            "lineup_impact": _li_art if "_li_art" in locals() else {"enabled": False, "status": "not_applicable"},
            "shot_context": _shot_ctx,
            "style": style_info,
            "gaps": gaps_info,
            "fatigue": {"home": home_pb.get("fatigue"), "away": away_pb.get("fatigue")},
            "home": {"folder": home_pb["folder"], **dist(hs_pub)},
            "away": {"folder": away_pb["folder"], **dist(as_pub)},
            "total": dist([h + a for h, a in zip(hs_pub, as_pub)]),
            "margin": dist([h - a for h, a in zip(hs_pub, as_pub)]),
            "win_prob_home": round(home_wins / sims, 4),
            "score_pairs": pub["score_pairs"],
            "total_sd_scale": pub["calibration"]["scale"],
            "score_pair_calibration": pub["calibration"],
            "samples_coherent": pub["calibration"]["coherent"],
            "score_eff_mu": _SE["mu"],
            "player_runs": {"keys": list(PR_KEYS), "home": _pr_h, "away": _pr_a},   # same run order as raw scores
            "ot_games": ot_games, "ties_after_ot": ties_after_ot,
            "crunch": {"on": bool(_cz["on"]), **{k: round(v / max(1, sims), 3) for k, v in _cz["st"].items()},
                       "close3": round(sum(1 for h, a in zip(hs_pub, as_pub) if abs(h - a) <= 3) / max(1, sims), 3),
                       "blowout15": round(sum(1 for h, a in zip(hs_pub, as_pub) if abs(h - a) >= 15) / max(1, sims), 3)},
            "lines_home": lines(hacc, H["roster"], _oc_min["home"], gh),
            "lines_away": lines(aacc, A["roster"], _oc_min["away"], ga),
            "def_events": _def_event_summary((
                (home_pb["folder"], H["roster"]), (away_pb["folder"], A["roster"]))),
            "runtime_flags": _runtime_flags if "_runtime_flags" in locals() else refresh_runtime_flags()}


# ── CLI ──────────────────────────────────────────────────────────────────────
def _diag(folder, roster="current"):
    pb = load_playbook(folder, roster=roster)
    print(f"\n=== {folder} ===  roster {pb.get('roster_mode')}\n  pace {pb['pace']} | off_rating {pb['off_rating']}")
    print("  off ppp: " + ", ".join(f"{t}={pb['off_ppp'].get(t)}" for t in PLAY_TYPES if t in pb['off_ppp']))
    print("  def allowed: " + ", ".join(f"{t}={v}" for t, v in pb['def_ppp'].items()))
    if pb.get("season_only_dropped"):
        print(f"  dropped (season_only, not on synced roster): {', '.join(pb['season_only_dropped'])}")
    if pb.get("off_roster_skipped"):
        label = ("excluded (off_roster for this season)" if pb.get("roster_mode") == "historical"
                 else "excluded (not on synced roster)")
        print(f"  {label}: {', '.join(pb['off_roster_skipped'])}")
    if pb.get("replacement_baseline"):
        print("  replacement baseline (no rate stats, low minutes): "
              + ", ".join(pb["replacement_baseline"]))
    rot = build_rotation(pb["players"], PLAYOFF_ROTATION, mode="playoff")
    print(f"  playoff rotation ({len(rot)}), minutes normalized to 240:")
    for pl in rot:
        mark = "  [replacement]" if pl.get("baseline") == "replacement" else ""
        print(f"    {pl['name'][:22]:<24} usg {pl['usg']:.2f}  season_min {pl['min']:.1f} -> game_min {pl['gmin']:.1f}{mark}")

def _cell(v, w=5):
    if v is None:
        return f"{'-':>{w}}"
    return f"{float(v):>{w}.1f}"


def _table(title, lines, top=9):
    print(f"    {title}")
    print(f"      {'player':<21}{'MIN':>5}{'PTS':>5}{'REB':>5}{'AST':>5}{'STL':>5}{'BLK':>5}"
          f"{'TO':>5}{'FG':>9}{'3P':>8}{'FT':>8}{'OR':>5}{'FL':>5}")
    for r in lines[:top]:
        fg = f"{r['fgm']:.1f}-{r['fga']:.1f}"
        tp = f"{r['tpm']:.1f}-{r['tpa']:.1f}"
        ft = f"{r.get('ftm', 0):.1f}-{r.get('fta', 0):.1f}"
        print(f"      {r['name'][:20]:<21}{r.get('min',0):>5.1f}{r['pts']:>5.1f}{r['reb']:>5.1f}"
              f"{r['ast']:>5.1f}{_cell(r.get('stl'))}{_cell(r.get('blk'))}{r.get('tov', 0):>5.1f}"
              f"{fg:>9}{tp:>8}{ft:>8}{r.get('oreb', 0):>5.1f}{_cell(r.get('fl'))}")


def _print_floor(pb):
    if pb.get("roster_mode") != "current":
        print(f"  floor {pb['folder']}: {pb.get('floor_note')}")
        return
    sat = pb.get("sat_out") or []
    dtd = pb.get("dtd_kept") or []
    sat_s = ", ".join(f"{s['name']} ({s['reason']})" for s in sat) or "none"
    dtd_s = ", ".join(dtd) or "none"
    print(f"  floor {pb['folder']}: off [{sat_s}] | day-to-day kept [{dtd_s}]")


def _print_minutes(tag, report):
    if not report:
        return
    absence = report.get("absence") or {}
    print(f"  minutes {tag}: {absence.get('method')}  lineup_rows={absence.get('lineup_rows')}")
    if absence.get("fallback"):
        print("  FALLBACK: on/off lineup data missing; out minutes redistributed "
              "in proportion to existing minutes")
    for o in absence.get("out") or []:
        print(f"    OUT {o.get('name')}: season_min {o.get('season_min')}  "
              f"game {o.get('gmin_before')} -> {o.get('gmin_after')} ({o.get('reason')})")
    for g in absence.get("gained") or []:
        print(f"    gained {g['name']}: {g['gmin_before']} -> {g['gmin_after']} ({g['delta']:+})")
    rest = report.get("rest") or {}
    print(f"  rest {tag}: applied={rest.get('applied')} "
          f"{rest.get('kind') or rest.get('reason')} "
          f"eff_x={rest.get('rest_eff_mult')} method={rest.get('method')} "
          f"nearby={rest.get('nearby')}")
    if rest.get("age_note"):
        print(f"    {rest['age_note']}")
    for c in rest.get("older_cut") or []:
        print(f"    older {c['name']} age {c['age']} minute-weight x{c['mult']}")


def _fmt(r):
    if "error" in r:
        print("  " + r["error"]); return
    hc, ac = r.get("home_coach"), r.get("away_coach")
    if hc or ac:
        def _staff_names(rows):
            names = [x.get("name") for x in (rows or []) if isinstance(x, dict) and x.get("name")]
            return ", ".join(names) if names else "(none on file)"
        closed = "  fail-closed neutral dials (no model call succeeded)" if r.get("coach_fail_closed") else ""
        print(f"  home_coach={hc} away_coach={ac}{closed}")
        hs, aws = r.get("home_staff") or [], r.get("away_staff") or []
        print(f"  home_staff ({len(hs)}): {_staff_names(hs)}")
        print(f"  away_staff ({len(aws)}): {_staff_names(aws)}")
        if r.get("coach_note"):
            print(f"  coaches: {r['coach_note']}")
    if r.get("mode") == "playoff" or r.get("playoff"):
        tag = f"playoff, rotation {r['rotation']}"
    elif r.get("cup") or r.get("mode") == "cup":
        tag = f"nba cup, rotation {r['rotation']}"
    else:
        tag = f"regular season, rotation {r.get('rotation') or 'full'}"
    print(f"  context {r.get('mode')} pace_mult={r.get('pace_mult')} eff_mult={r.get('eff_mult')} "
          f"date={r.get('game_date')}")
    print(f"  intensity {r.get('intensity_home')} / {r.get('intensity_away')} "
          f"(out/dtd/rest do not move this)")
    _print_minutes("home", r.get("minutes_home"))
    _print_minutes("away", r.get("minutes_away"))
    print(f"\n  {r['away']['folder']} @ {r['home']['folder']}   "
          f"({r['sims']} sims, {r['n_poss']} poss/team, {tag})")
    print(f"  {r['home']['folder']:>14}: {r['home']['mean']}  (p5 {r['home']['p5']}/p95 {r['home']['p95']})")
    print(f"  {r['away']['folder']:>14}: {r['away']['mean']}  (p5 {r['away']['p5']}/p95 {r['away']['p95']})")
    print(f"  total {r['total']['mean']} | margin {r['margin']['mean']:+} | "
          f"win% {r['home']['folder']} {r['win_prob_home']*100:.1f} | "
          f"ot_games={r.get('ot_games', 0)} ties_after_ot={r.get('ties_after_ot', 0)}\n")
    de = r.get("def_events") or {}
    blank_n = len(de.get("blank") or [])
    uns = de.get("unscaled") or []
    print(f"  STL/BLK/FL credited inside the possession from each player's stl/blk/pf "
          f"average divided by his own possessions or minutes. Not pasted. "
          f"Blank cells (no average, or average with no minutes and no pace): {blank_n} players.")
    if uns:
        print("  unscaled, left blank: " + ", ".join(
            f"{u['name']} ({'/'.join(u['blank'])})" for u in uns))
    _table(f"{r['home']['folder']}:", r["lines_home"]); print()
    _table(f"{r['away']['folder']}:", r["lines_away"])


def _roster_arg(argv):
    """Default current. --roster historical keeps the 2025-26 minutes roster."""
    if "--roster" not in argv:
        return "current"
    i = argv.index("--roster")
    if i + 1 >= len(argv) or argv[i + 1] not in ("current", "historical"):
        return None
    return argv[i + 1]


def main(argv):
    roster = _roster_arg(argv)
    if roster is None:
        print("usage: --roster current|historical"); return 2
    if "--diag" in argv:
        i = argv.index("--diag")
        if len(argv) > i + 1:
            _diag(argv[i + 1], roster=roster); return 0
        print("usage: python jgame.py --diag <team> [--roster current|historical]"); return 2
    if "--game" in argv:
        i = argv.index("--game")
        if len(argv) <= i + 2:
            print("usage: python jgame.py --game <home> <away> [--sims N] [--playoff] [--cup] [--rotation N] [--roster current|historical] [--date YYYY-MM-DD] [--home-coach xai:grok] [--away-coach xai:gork]"); return 2
        home_f, away_f = argv[i + 1], argv[i + 2]
        sims, rot = 10000, None
        if "--sims" in argv:
            try: sims = int(argv[argv.index("--sims") + 1])
            except (IndexError, ValueError): pass
        if "--rotation" in argv:
            try: rot = parse_rotation(argv[argv.index("--rotation") + 1])
            except (IndexError, ValueError): pass
        explicit = None
        if "--date" in argv:
            try:
                explicit = argv[argv.index("--date") + 1]
            except IndexError:
                explicit = None
        if explicit:
            gdate = explicit
            date_source = "caller"
        else:
            gdate = LR.next_matchup_date(home_f, away_f)
            date_source = "next scheduled game" if gdate else "none; rest skipped"
        if "--pre-tip" in argv:
            narrative.run_pre_tip_checks(home_f, away_f, gdate or __import__("datetime").date.today().isoformat())
            try:                            # late scratches: next man up comes from a fresh chart
                import depth_charts as DC
                DC.refresh([home_f, away_f])
            except Exception as e:          # noqa: BLE001
                print(f"  pre-tip: depth chart refresh failed ({str(e)[:80]}); stored chart used")
        narr_date = gdate or __import__("datetime").datetime.now(narrative.ET).date().isoformat()
        pkt = narrative.build_packet(home_f, away_f, narr_date)
        print(f"  sim date {gdate} ({date_source})")
        playoff = "--playoff" in argv
        cup_flag = "--cup" in argv
        auto_cup = False
        if gdate and not playoff and not cup_flag:
            auto_cup = LR.schedule_says_cup(home_f, gdate) or LR.schedule_says_cup(away_f, gdate)
        cup = (cup_flag or auto_cup) and not playoff
        if auto_cup:
            print("  cup auto: stored schedule row says NBA Cup / Emirates / in-season tournament")
        elif cup_flag and not playoff:
            print("  cup opt-in (--cup). Schedule label not required.")
        print(narrative.format_line(pkt))
        folders = list(sim.load_teams_config().keys())
        lg = league_context(folders)
        hpb = load_playbook(home_f, roster=roster)
        apb = load_playbook(away_f, roster=roster)
        _print_floor(hpb)
        _print_floor(apb)
        def _spec(flag, default):
            if flag not in argv:
                return default
            i = argv.index(flag)
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                return argv[i + 1]
            return default
        result = simulate_game(hpb, apb, lg, sims=sims,
                               playoff=playoff, cup=cup, rotation=rot,
                               intensity=pkt, game_date=gdate,
                               home_coach=_spec("--home-coach", DEFAULT_HOME_COACH),
                               away_coach=_spec("--away-coach", DEFAULT_AWAY_COACH))
        _fmt(result)
        box_out = os.environ.get("JGAME_BOX_JSON")
        if box_out and "error" not in result:
            import json
            payload = {
                "n": sims, "date": gdate,
                "home_folder": hpb["folder"], "away_folder": apb["folder"],
                "n_poss": result["n_poss"],
                "home_mean": result["home"]["mean"], "away_mean": result["away"]["mean"],
                "margin_mean": result["margin"]["mean"], "total_mean": result["total"]["mean"],
                "win_prob_home": result["win_prob_home"],
                "home_coach": result.get("home_coach"),
                "away_coach": result.get("away_coach"),
                "home_staff": result.get("home_staff") or [],
                "away_staff": result.get("away_staff") or [],
                "coach_fail_closed": result.get("coach_fail_closed"),
                "lines_home": result["lines_home"], "lines_away": result["lines_away"],
                "home_out": hpb.get("sat_out") or [], "away_out": apb.get("sat_out") or [],
                "home_dtd": hpb.get("dtd_kept") or [], "away_dtd": apb.get("dtd_kept") or [],
                "rest_home": (result.get("minutes_home") or {}).get("rest"),
                "rest_away": (result.get("minutes_away") or {}).get("rest"),
                "def_events": result.get("def_events"),
            }
            Path(box_out).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            print(f"  box json: {box_out}")
        if "error" not in result:
            card = LR.scorecard(home_f, away_f, result)
            print(LR.format_scorecard(card))
            # Log after the sim. line is null when nothing is on disk. No fetch.
            LR.append_closing_line(home_f, away_f, gdate, result, card)
            print(f"  closing log: {LR.closing_path()}")
        return 0
    print(__doc__)
    return 0



# TUNABLES (2026-10-17): basketball\config\tunables.json -> knobs above (k_scale, home_court_pts,
# bonus_ft_carve, fatigue/style scale, role weight). Bounded and written only by micro\tune.py.
try:
    import tunables as _TUN
    _TUN.apply()
except Exception as _ex:                             # noqa: BLE001
    _model_warn("tunables.apply", _ex)               # 2026-11-13: no longer silent

if __name__ == "__main__":
    sys.exit(main(sys.argv))
