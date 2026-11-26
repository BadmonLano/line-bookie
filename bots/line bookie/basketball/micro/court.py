#!/usr/bin/env python3
"""
court.py - ONE game, on a real clock, with timeouts a coach can actually use.

WHAT IS DIFFERENT FROM jgame.simulate_game
  simulate_game runs 10,000 games with no time in them. It answers "what is the distribution
  of outcomes" and it is the right tool for that. It cannot answer "it is 4 minutes into the
  4th and we are down 9, what do you change", because it has no 4th quarter.

  court.py plays ONE game: 4 x 12:00, a possession clock derived from pace, a live score, and
  seven timeouts a side. At each timeout the coach - LLM or heuristic - sees the actual game
  state and returns new dials that apply FROM THAT POINT ON. That is the whole point: the
  adjustment has to be able to change the rest of the game, not the average of ten thousand.

  It reuses jgame.build_side() rather than a copy, so the shooting math is identical to the
  validated engine. Only the loop around it is new.

HONEST LIMITS - read these before trusting a box score out of this
  - Fouls (2026-10-17): six personal fouls = out for the game (next man at his spot comes in), and
    the team-foul penalty (5th foul a quarter / 4th in OT / 2nd in the last 2:00) turns a non-shooting
    foul into 2 FTs. Steal and block counts are still box stats only. Minutes are
    still shares, so a player's floor time is spread evenly rather than in stints.
  - One game is ONE SAMPLE. A 12-point win here is not a prediction, it is a draw from a
    distribution whose spread is about +/-20 on the total. Use simulate_game for a forecast;
    use this to watch coaches make decisions.
  - Timeout dials are clamped by the same jgame.clamp_dials bounds as pre-game dials, so a
    panicking coach still cannot invent points.

USAGE
  python court.py spurs knicks --playoff
  python court.py spurs knicks --playoff --home-coach xai:grok --away-coach xai:gork
  Defaults: home coach xai:grok, away coach xai:gork. Heuristic only if you pass it.
  No API key: pre-game dials fail closed to neutral; the game still plays.
  python court.py spurs knicks --seed 5 --slow        # --slow paces the print for watching
"""

try:
    import bb_load as _BL
except Exception:                                        # noqa: BLE001
    _BL = None


def _LQ4():
    try:
        return bool(_BL and _BL.q4_on())
    except Exception:                                    # noqa: BLE001
        return False

import os
import sys
import time
import random
import statistics

import jengine as sim
import jgame as J
import staff as STAFF
import floor as FLOOR
import oncourt as OC
import crunch as CR

try:
    import brain2
except ImportError:
    brain2 = None

QUARTERS = 4
Q_SECONDS = 12 * 60
OT_SECONDS = 5 * 60
MAX_OT = 20           # full 5-minute OTs before a sudden-death tail; a game still cannot end tied
TIMEOUTS_PER_TEAM = 7
FULL_TIMEOUT_SEC = 60
# A team that has been outscored by this much since its last timeout will call one.
RUN_TRIGGER = 8
TIMEOUT_COOLDOWN_POSS = 12      # do not call two in a row on consecutive trips
# A timeout adjustment FADES. Measured on the first grok-vs-gork series: `lock_in` was 32% of
# every timeout call (36/114 and 48/151), both benches finished sitting at def_mult ~1.045,
# and because a dial set at a timeout persisted to the final buzzer each side scored 4.3% less
# all night. That is -8.8 points on a 205 total; the runs came in at -8.0 and -9.0 bias. The
# coaches were not wrong about basketball - nobody locks in for thirty straight minutes, and
# the engine had no way to express that. Adjustments now decay back toward the pre-game plan.
ADJ_HALFLIFE_POSS = 20          # a timeout call is half gone ~20 possessions later (~5 min)
ADJ_REBUILD_EVERY = 8           # re-resolve the decayed side this often (cost control)
ADJ_DROP_BELOW = 0.06           # once this faded, forget it entirely


def _bar(v, lo, hi, width=22):
    """Little horizontal meter for the scoreboard."""
    if hi <= lo:
        return " " * width
    f = max(0.0, min(1.0, (v - lo) / (hi - lo)))
    n = int(round(f * width))
    return "#" * n + "." * (width - n)


def _clock(sec):
    return f"{int(sec) // 60}:{int(sec) % 60:02d}"


class Court:
    def __init__(self, home_pb, away_pb, lg, *, playoff=False, cup=False, rotation=None,
                 neutral=False, seed=0, dials=None, slow=False, quiet=False,
                 game_date=None, intensity=None):
        self.rng = random.Random(seed)
        self.rng_box = random.Random((seed or 0) + 904561)
        self.playoff = bool(playoff)
        self.cup = bool(cup) and not self.playoff
        self.neutral = neutral
        self.slow, self.quiet = slow, quiet

        # Same caps as jgame (one source): playoff 9, cup 10, regular 10; 0 = whole roster.
        self.rotation = J._context_mults(self.playoff, self.cup, rotation)[3]
        import lineup_rest as LR
        _mode = "playoff" if self.playoff else ("cup" if self.cup else "regular")
        _br = lambda pl, rot: J.build_rotation(pl, rot, mode=_mode)
        self.home_pb = LR.prepare_minutes(home_pb, game_date=game_date, rotation=self.rotation,
                                          build_rotation=_br)
        self.away_pb = LR.prepare_minutes(away_pb, game_date=game_date, rotation=self.rotation,
                                          build_rotation=_br)
        # NARRATIVE (2026-10-17): the same packet simulate_game gets. Home opener rides on both
        # playbooks as hc_bonus_pts (margin only); intensity multiplies eff_mult below.
        import narrative as NR
        self.intensity = intensity
        self.home_pts_bonus = NR.home_pts_bonus(intensity, neutral)
        if self.home_pts_bonus:
            self.home_pb = dict(self.home_pb, hc_bonus_pts=self.home_pts_bonus)
            self.away_pb = dict(self.away_pb, hc_bonus_pts=self.home_pts_bonus)
        self.lg = lg

        lg_pace = lg["pace"]
        self.lg_ppp_mean = statistics.mean(list(lg["ppp"].values())) if lg["ppp"] else 1.0
        hp = home_pb["pace"] or lg_pace
        ap = away_pb["pace"] or lg_pace
        pace = hp * ap / lg_pace if lg_pace else (hp + ap) / 2
        if self.playoff:
            pace *= J.PLAYOFF_PACE_MULT
        elif self.cup:
            pace *= J.CUP_PACE_MULT
        self.pace_mult = J.PLAYOFF_PACE_MULT if self.playoff else (J.CUP_PACE_MULT if self.cup else 1.0)
        self.eff_mult = J.PLAYOFF_EFF_MULT if self.playoff else (J.CUP_EFF_MULT if self.cup else 1.0)
        self.base_pace = pace

        # late-game plan per side (coach levers / timeout rules; crunch.py). Not a dial: read before clamp.
        self.late = {s_: dict((((dials or {}).get(s_) or {}).get("late")) or {}) for s_ in ("home", "away")}
        self.dials = J.clamp_dials(dials)
        # intensity x eff_mult, re-clamped to the coach bound: identical to jgame.simulate_game,
        # so the featured game and the Monte Carlo see the same game. base_dials copies this.
        ih, ia = NR.clamp_intensity_pair(intensity)
        lo, hi = J.SIDE_DIAL_BOUNDS["eff_mult"]
        self.dials["home"]["eff_mult"] = J._clampf(self.dials["home"]["eff_mult"] * ih, lo, hi)
        self.dials["away"]["eff_mult"] = J._clampf(self.dials["away"]["eff_mult"] * ia, lo, hi)
        # style matchup (style.py), identical to jgame.simulate_game: after the clamp
        import style as STY
        self.style = STY.apply(self.dials, self.home_pb, self.away_pb, lg)
        self.intensity_pair = (ih, ia)
        self.n_poss = max(80, int(round(self.base_pace * self.dials["game"]["pace_mult"])))
        # Seconds of clock per possession. n_poss is PER TEAM, so a game contains 2*n_poss
        # possessions total. Dividing by n_poss alone burned the clock twice as fast and every
        # quarter sat at 0:00 for its whole second half.
        self.sec_per_poss = (QUARTERS * Q_SECONDS) / max(1, 2 * self.n_poss)
        self.poss_no = 0
        self.last_to = {"home": -99, "away": -99}

        self._sm = {}
        self.H = self._side("home")
        self.A = self._side("away")
        # FIVE SLOTS A SIDE. The engine used to sample a shooter from all nine rotation
        # players every trip, so there was no floor, no bench and nobody guarding anybody.
        self.floor = {"home": FLOOR.Floor(self.H["roster"]),
                      "away": FLOOR.Floor(self.A["roster"])}
        self.pfile = {"home": {p["name"]: p for p in self.H["roster"]},
                      "away": {p["name"]: p for p in self.A["roster"]}}
        self.matchups = []
        self.score = {"home": 0, "away": 0}
        self.box = {"home": J._blank(self.H["roster"]), "away": J._blank(self.A["roster"])}
        self.timeouts = {"home": TIMEOUTS_PER_TEAM, "away": TIMEOUTS_PER_TEAM}
        # fouls: six and out, team-foul penalty per period (jgame.TeamFouls)
        self.fouled_out = {"home": set(), "away": set()}
        self.team_fouls = {"home": J.TeamFouls(), "away": J.TeamFouls()}
        self.bonus_trips = {"home": 0, "away": 0}
        self.foul_log = []
        self.log = []
        self.timeout_log = []
        self.since_to = {"home": 0, "away": 0}    # scoring run tracker
        self.play_counts = {"home": {}, "away": {}}
        # the pre-game plan each side returns to as a timeout adjustment fades
        self.base_dials = {"home": dict(self.dials["home"]), "away": dict(self.dials["away"])}
        self.adj = {"home": None, "away": None}      # {"dials":..., "set_at": poss_no}
        self.quarter = 1
        self.clock = Q_SECONDS
        self.qscore = []
        self.overtimes = 0
        self._cz_init(seed)

    # ── crunch time (crunch.py, same rules as the jgame Monte Carlo) ─────────
    def _cz_init(self, seed):
        self.cz_on = CR.ON
        self.rng_cz = random.Random((seed or 0) + 7777)
        self.cz = {"mode": None, "clutch": False, "q4": False, "close": False, "st": {}}
        self.int_foul_log = []                           # late intentional fouls (not foul-outs)
        self.cz_closers_game = self.rng_cz.random() < CR.CLOSE_P
        self.cz_br = {}
        if self.cz_on:
            try:
                import bb_roles as BR
                for p in self.H["roster"] + self.A["roster"]:
                    self.cz_br[p["name"]] = BR.by_name(p["name"]) or {}
            except Exception:                        # noqa: BLE001 - roles missing: neutral clutch/fade
                self.cz_br = {}

    def _cz_stat(self, k, v=1):
        self.cz["st"][k] = self.cz["st"].get(k, 0) + v

    def _cz_closers(self, side):
        """Closing five: the coach's close_with list, else the opening five; fouled-out men replaced."""
        fl = self.floor[side]
        want = [n for n in (self.late[side].get("close_with") or []) if n in fl.by_name]
        if len(want) < 5:
            base = getattr(fl, "starters", None) or []
            want += [n for n in base if n not in want]
        gone = self.fouled_out[side]
        five = [n for n in want if n not in gone][:5]
        if len(five) < 5:
            for p in sorted(fl.roster, key=lambda p: -fl.target.get(p["name"], 0)):
                if len(five) >= 5:
                    break
                if p["name"] not in five and p["name"] not in gone:
                    five.append(p["name"])
        return five

    def _cz_set_closers(self):
        for side in ("home", "away"):
            five = self._cz_closers(side)
            fl = self.floor[side]
            if len(five) == 5 and sorted(five) != sorted(fl.on):
                for n in five:
                    if n not in fl.on:
                        fl.stint[n] = 0
                fl.on = sorted(five, key=lambda n: fl.rank[n])
                self._cz_stat("closer_swaps")

    def _cz_heave(self, side):
        """End-of-quarter heave (40+ ft, under 3 s): a three at HEAVE_MAKE."""
        court = self.floor[side].on_court()
        who = self._pick_weighted(court, lambda p: (p.get("usg") or 0.01), self.rng_cz)
        if not who:
            return 0
        s = self.box[side][who]
        # 2025-26+ rule: a missed end-of-quarter heave (Q1-Q3) is a TEAM attempt, not the player's
        self._cz_stat("heaves")
        if self.rng_cz.random() < CR.HEAVE_MAKE:
            s["fga"] += 1; s["tpa"] += 1
            s["fgm"] += 1; s["tpm"] += 1; s["pts"] += 3
            self._cz_stat("heave_makes")
            return 3
        return 0

    def _tot(self, k):
        return sum(v.get(k, 0) for b in self.box.values() for v in b.values())

    def _trip(self, side, mode=None):
        """One possession with an optional crunch mode, full bookkeeping (score, +/-, floor clock)."""
        self.cz["mode"] = {side: mode} if mode else None
        self.poss_no += 1
        pts, note = self.possession(side)
        self.cz["mode"] = None
        self.score[side] += pts
        self._pm(side, pts)
        other = "home" if side == "away" else "away"
        if pts:
            self.since_to[other] += pts
            self.since_to[side] = max(0, self.since_to[side] - pts)
        self.floor[side].tick()
        return pts, note

    def _ot_rotation(self):
        """OT keeps the same elapsed-trip rotation/decay checks as regulation."""
        if self.poss_no - getattr(self, "_last_adj", 0) >= ADJ_REBUILD_EVERY:
            self._last_adj = self.poss_no
            self._refresh_decay()
        if self.poss_no - getattr(self, "_last_sub", 0) >= FLOOR.SUB_CHECK_POSS:
            self._last_sub = self.poss_no
            for side in ("home", "away"):
                self.floor[side].maybe_sub(locked=self._benched(side))

    def _late_timeout(self, coach_fn):
        """Last 2:00 of the 4th, within 8: the trailing (or tied) side may use a timeout to set its
        late-game plan (foul or not, hold, closers). Rule courts override want_late_timeout."""
        for side in ("home", "away"):
            if self.want_late_timeout(side):
                self.call_timeout(side, coach_fn)

    def want_late_timeout(self, side):
        other = "away" if side == "home" else "home"
        d = self.score[side] - self.score[other]
        return (self.timeouts[side] > 0 and -8 <= d <= 0 and not self.cz.get("late_to_" + side)
                and self.poss_no - self.last_to[side] >= 2 and self._late_hook(side))

    def _late_hook(self, side):
        return False                                     # base court: no late timeout unless a coach rule asks

    def _endgame(self, T, coach_fn=None):
        """Last ~T seconds of regulation, clock-aware (crunch.endgame), on the real floor."""
        self.cz["q4"] = True
        d0 = self.score["home"] - self.score["away"]
        self.cz["clutch"] = abs(d0) <= CR.CLUTCH_MARGIN + 3
        if self.cz["clutch"] and (self.cz_closers_game or self.late["home"].get("close_with") or self.late["away"].get("close_with")):
            self._cz_set_closers(); self.cz["close"] = True
        if coach_fn is not None:
            self._late_timeout(coach_fn)
        bk = "close" if abs(d0) <= 8 else "blow" if abs(d0) >= 12 else "mid"
        f0, l0 = self._tot("fta"), self._tot("fl")
        sd = {"h": "home", "a": "away"}

        def shoot(side, mode):
            pts, _ = self._trip(sd[side], mode)
            return pts

        def ft2(side):
            off = sd[side]; deff = "away" if off == "home" else "home"
            O = self._oc_lineup(off, self.floor[off].on_court(), self.floor[deff].on_court())
            who = CR.ft_shooter(O, self.rng_cz, J._pick)
            if who is None or who not in self.box[off]:
                return 0
            dcourt = self.floor[deff].on_court()
            fouler = dcourt[int(self.rng_cz.random() * len(dcourt))]["name"] if dcourt else None
            if fouler in self.box[deff]:
                self.box[deff][fouler]["fl"] += 1
                if (J.PENALTY_MODEL and self.box[deff][fouler]["fl"] >= J.FOUL_OUT
                        and fouler not in self.fouled_out[deff]):
                    self.fouled_out[deff].add(fouler)
                    inn = self.floor[deff].foul_out(fouler)
                    self.foul_log.append({"q": self.quarter, "clock": _clock(self.clock), "side": deff,
                                          "player": fouler, "in": inn})
            ftp = (O.get("ft_pct") or {}).get(who) or J.LG_FT_PCT_DEFAULT
            s = self.box[off][who]; pts = 0
            for _ in range(2):
                s["fta"] += 1
                if self.rng_cz.random() < ftp:
                    s["ftm"] += 1; s["pts"] += 1; pts += 1
            self.score[off] += pts
            self._pm(off, pts)
            self.int_foul_log.append({"side": deff, "fouler": fouler, "shooter": who, "made": pts,
                                      "score": dict(self.score)})
            return pts

        def foul_up3(side):
            return shoot(side, None)                    # P_FOUL_UP3 = 0; kept for the interface

        plans = {"h": self.late["home"], "a": self.late["away"]}
        start = {"h": self.score["home"], "a": self.score["away"]}
        CR.endgame(T, dict(start), "h" if self.rng_cz.random() < 0.5 else "a", shoot, ft2, foul_up3,
                   self.rng_cz, self.cz["st"], plans=plans)
        self._cz_stat("eg_n_" + bk)
        self._cz_stat("eg_fta_" + bk, self._tot("fta") - f0)
        self._cz_stat("eg_fl_" + bk, self._tot("fl") - l0)
        self.cz.update(clutch=False, close=False, mode=None)
        self.clock = 0

    def _side(self, which):
        pb, opp = ((self.home_pb, self.away_pb) if which == "home"
                   else (self.away_pb, self.home_pb))
        return J.build_side(
            pb, None, opp, lg_ppp_mean=self.lg_ppp_mean, n_poss=self.n_poss,
            rotation=self.rotation, playoff=self.playoff, cup=self.cup, neutral=self.neutral,
            is_home=(which == "home"), dl=self.dials[which],
            lg_ppp_all=self.lg["ppp"],
            opp_def_mult=self.dials["away" if which == "home" else "home"].get("def_mult", 1.0),
            oc=(self.lg.get("oncourt") if J.ONCOURT else None))

    def _oc_lineup(self, off, court, dcourt):
        """The five on the floor decide the trip (oncourt.py). Falls back to the side model."""
        O = self.H if off == "home" else self.A
        D = self.A if off == "home" else self.H
        oc = self.lg.get("oncourt") if J.ONCOURT else None
        if not oc or not O.get("oc"):
            return O
        key = (id(O), id(D))
        sm = self._sm.get(off)
        if sm is None or sm[0] != key:
            dl = self.dials[off]
            sm = (key, OC.SideModel(O, D, oc, off_scale=O["oc"]["off_scale"],
                                    off_prior=O["oc"]["off_prior"],
                                    def_prior_opp=O["oc"]["def_prior_opp"],
                                    usage_w=O["oc_usage_w"], tov_mult=dl["tov_mult"],
                                    oreb_mult=dl["oreb_mult"]))
            self._sm[off] = sm
        return sm[1].lineup(tuple(p["name"] for p in court), tuple(p["name"] for p in dcourt))

    def _decay_factor(self, side):
        a = self.adj.get(side)
        if not a:
            return 0.0
        gone = self.poss_no - a["set_at"]
        return 0.5 ** (gone / float(ADJ_HALFLIFE_POSS))

    def _blend(self, side):
        """Pre-game plan blended with a fading timeout adjustment."""
        f = self._decay_factor(side)
        base, a = self.base_dials[side], self.adj.get(side)
        if not a or f < ADJ_DROP_BELOW:
            self.adj[side] = None
            return dict(base)
        out, adj = dict(base), a["dials"]
        for k, v in adj.items():
            if isinstance(v, dict):
                merged = dict(base.get(k) or {})
                for name, mult in v.items():
                    b = (base.get(k) or {}).get(name, 1.0)
                    merged[name] = b + (mult - b) * f
                out[k] = merged
            else:
                b = base.get(k, 1.0)
                out[k] = b + (v - b) * f
        return out

    def _refresh_decay(self):
        for side in ("home", "away"):
            if self.adj.get(side):
                self.dials[side] = self._blend(side)
                self.rebuild(side, _skip_blend=True)

    def rebuild(self, which, _skip_blend=False):
        """Re-resolve a side after its dials changed mid-game.

        CRASH FIX: a coach who sets min_mult at a timeout changes WHO IS IN THE ROTATION.
        The box was built once at tip-off from the opening nine, so the first touch by a
        newly-promoted player blew up with KeyError. Give every new name a line and keep
        every existing one - a player benched mid-game must not lose the points he already
        scored. This fired on the most interesting coaching move in the whole run: the Knicks
        coach pulling Brunson/Towns/Anunoby/Robinson in garbage time.
        """
        side = self._side(which)
        setattr(self, "H" if which == "home" else "A", side)
        box = self.box[which]
        for nm, blank in J._blank(side["roster"]).items():
            box.setdefault(nm, blank)

    def _pm(self, side, pts):
        """On-floor +/-: the five out there for side get +pts, the other five -pts."""
        if not pts:
            return
        import plusminus as PM
        PM.credit(self.box["home"], self.box["away"],
                  tuple(self.floor["home"].on), tuple(self.floor["away"].on), pts, side == "home")

    # ── one possession ───────────────────────────────────────────────────────
    def possession(self, off):
        O = self.H if off == "home" else self.A
        D = self.A if off == "home" else self.H
        ob = self.box[off]
        db = self.box["away" if off == "home" else "home"]
        rng = self.rng

        deff = "away" if off == "home" else "home"
        fl, dfl = self.floor[off], self.floor[deff]
        court = fl.on_court()
        dcourt = dfl.on_court()
        # On-floor defenders only. Separate RNG, so this cannot move the score.
        f0 = sum(db[p["name"]]["fl"] for p in dcourt if p["name"] in db) if J.PENALTY_MODEL else 0
        J.credit_def(self.rng_box, dcourt, db, ("stl", "fl"), lambda p: 1.0,
                     sec_per_poss=self.sec_per_poss)
        nf = (sum(db[p["name"]]["fl"] for p in dcourt if p["name"] in db) - f0) if J.PENALTY_MODEL else 0
        if J.PENALTY_MODEL:
            # six fouls -> out for the game, next man at his spot comes in (floor.Floor.foul_out)
            for p in list(dcourt):
                nm = p["name"]
                if nm in db and db[nm]["fl"] >= J.FOUL_OUT and nm not in self.fouled_out[deff]:
                    self.fouled_out[deff].add(nm)
                    inn = dfl.foul_out(nm)
                    self.foul_log.append({"q": self.quarter, "clock": _clock(self.clock), "side": deff,
                                          "player": nm, "in": inn})
                    if not self.quiet:
                        print(f"  {'':>14}FOULED OUT {deff}: {nm}" + (f", {inn} in" if inn else ""))
            dcourt = dfl.on_court()
        O = self._oc_lineup(off, court, dcourt)
        cz_eff, cz_mode = 1.0, None
        if self.cz_on:
            cz_mode = (self.cz.get("mode") or {}).get(off)
            if cz_mode:
                O = CR.with_mode(O, cz_mode, {})
                cz_eff = CR.MODE_EFF.get(cz_mode, 1.0)
            cz_eff *= CR.COURT_NORM
            if self.cz["clutch"] and self.cz_br:
                O = CR.tilt(O, {p["name"]: (self.cz_br.get(p["name"]) or {}).get("clutch_use", 1.0) for p in court})
        if nf:
            ot = self.quarter > QUARTERS
            last2 = self.clock <= 120
            pen = self.team_fouls[deff].add(nf, self.quarter, last2, ot)
            if pen and rng.random() < 1.0 - (1.0 - J.BONUS_NONSHOOT) ** pen:
                pts = J.bonus_trip(O, ob, rng)
                self.bonus_trips[off] += 1
                return pts, f"{off} bonus FTs"
        if rng.random() < O["tov"]:
            # Charge the turnover to someone on the floor. Weight is usage x tov_pct.
            # No tov_pct on anyone out there: the possession still ends, nobody is assigned one.
            if any(pl.get("tov") for pl in court):
                who = self._pick_weighted(
                    court, lambda pl: (pl.get("usg") or 0.0) * (pl.get("tov") or 0.0), rng)
                if who:
                    ob[who]["tov"] += 1
            return 0, f"{off} turnover"
        for _pb in range(OC.PUTBACK_MAX + 1):
            if O.get("pt_sh"):
                # five-on-floor play-type tendencies (oncourt.pick_play_shooter)
                play, shooter, prel = OC.pick_play_shooter(O, _pb > 0, rng)
            else:
                play = J._pick(O["pt"], O["pc"], rng.random()) if O["pt"] else None
                shooter, prel = None, 1.0
            pm = O["ppp_mult"].get(play, 1.0) if play else 1.0
            self.play_counts[off][play] = self.play_counts[off].get(play, 0) + 1

            # only the five on the floor can do anything
            if shooter is None:
                shooter = self._pick_on_court(court, O, rng)
            s = ob[shooter]
            em = O["eff"].get(shooter, 1.0) * pm * prel
            if self.cz_on:
                em *= cz_eff
                br = self.cz_br.get(shooter) or {}
                if self.cz["clutch"]:
                    em *= br.get("clutch_eff", 1.0) * CR.CLUTCH_LG
                if self.cz["q4"]:
                    gm = (self.pfile[off].get(shooter) or {}).get("gmin") or 0.0
                    em *= 1.0 - CR.FADE_K * br.get("fade_z", 0.0) * min(1.2, gm / 36.0)
                    _fat = (O.get("fat") or {}).get(shooter)
                    if _fat and _LQ4():
                        em *= 1.0 - _BL.Q4_K * _BL.live(_fat[0], _fat[1], gm, 100.0, br.get("fade_z", 0.0)) / 100.0

            # WHO IS GUARDING HIM. The opposing slot on the same size axis. This is the first
            # time the engine has had an answer to that question, which is why matchup_history
            # has sat unread since the tracker started collecting it.
            slot = fl.slot_of(shooter)
            guard = dfl.defender_for(slot) if slot is not None else None
            if guard:
                pf = self.pfile[off].get(shooter) or {}
                me = FLOOR.matchup_edge(pf, guard)
                if me:
                    em *= me
                    self.matchups.append({"shooter": shooter, "defender": guard,
                                          "edge": round(me, 3)})
            pts, made, is_three, n_fta = J._apply_shot(O, shooter, s, em, rng)
            J.credit_def(self.rng_box, dcourt, db, ("blk",), lambda p: 1.0,
                         sec_per_poss=self.sec_per_poss,
                         scale=1.0 / max(0.05, 1.0 - O["tov"]))
            if n_fta or made:
                note = f"{shooter} {'3PT' if is_three and made else ('FT' if n_fta and not made else '2PT')}"
                if made and is_three:
                    note = f"{shooter} 3PT"
                elif made:
                    note = f"{shooter} 2PT"
                else:
                    note = f"{shooter} FT"
                if n_fta and made:
                    note += " +FT"
                if play:
                    note += f" [{play}]"
                _asc = OC.assist_scale({pl["name"]: (pl.get("ast") or 0.0) for pl in court}, shooter)
                if made and rng.random() < min(0.95, J.ASSIST_RATE * (O.get("ast_mult") or {}).get(shooter, 1.0) * _asc):
                    a = self._pick_weighted(court, OC.assist_weight, rng, exclude=shooter)
                    if a:
                        ob[a]["ast"] += 1
                        note += f" (ast {a})"
                return pts, note
            if rng.random() < O["oreb"]:
                tracked = any(pl.get("oreb") for pl in court)
                if tracked:
                    r = self._pick_weighted(court, lambda p: p.get("oreb") or 0, rng)
                else:
                    r = self._pick_weighted(court, lambda p: (p.get("reb") or 0) + 0.05, rng)
                if r:
                    ob[r]["reb"] += 1
                    if tracked:
                        ob[r]["oreb"] += 1
                if _pb < OC.PUTBACK_MAX:
                    continue           # putback: a real second shot
                return pts, f"{shooter} miss, off reb"
            dcourt = dfl.on_court()
            tracked_d = any(pl.get("dreb") is not None for pl in dcourt)
            if tracked_d:
                r = self._pick_weighted(
                    dcourt, lambda p: ((p["dreb"] if p.get("dreb") is not None else 0) + 0.05), rng)
            else:
                r = self._pick_weighted(dcourt, lambda p: (p.get("reb") or 0) + 0.05, rng)
            if r and self.rng_box.random() >= J.TEAM_REB_SHARE:   # ~9% are team boards
                db[r]["reb"] += 1
            return pts, f"{shooter} miss"
        return 0, "miss"

    @staticmethod
    def _pick_weighted(players, weight, rng, exclude=None):
        pairs = [(p["name"], weight(p)) for p in players
                 if p["name"] != exclude and weight(p) > 0]
        tot = sum(w for _, w in pairs)
        if tot <= 0:
            return None
        r = rng.random() * tot
        acc = 0.0
        for n, w in pairs:
            acc += w
            if r <= acc:
                return n
        return pairs[-1][0]

    def _pick_on_court(self, court, O, rng):
        """Shot goes to one of the five, weighted by usage - not to all nine."""
        n = self._pick_weighted(court, lambda p: (p.get("usg") or 0.01), rng)
        return n or court[0]["name"]

    def _benched(self, side):
        """Players a coach has explicitly sat (min_mult 0) must not be subbed back in."""
        mm = (self.dials.get(side) or {}).get("min_mult") or {}
        return {p["name"] for p in self.floor[side].roster
                if mm.get(J._nkey(p["name"]), 1.0) == 0.0}

    # ── display ──────────────────────────────────────────────────────────────
    def render(self, event=""):
        if self.quiet:
            return
        h, a = self.score["home"], self.score["away"]
        hn = self.home_pb["folder"][:12].upper()
        an = self.away_pb["folder"][:12].upper()
        lead = h - a
        lo, hi = min(h, a) - 2, max(h, a) + 2
        print(f"  Q{self.quarter} {_clock(self.clock):>5}  |  "
              f"{an:>12} {a:>3} {_bar(a, lo, hi, 16)} | {_bar(h, lo, hi, 16)} {h:<3} {hn:<12}"
              f"  |  {'+' if lead > 0 else ''}{lead:<3} "
              f"TO {self.timeouts['away']}/{self.timeouts['home']}   {event}")
        if self.slow:
            time.sleep(0.03)

    def scoreboard(self):
        hn = self.home_pb["folder"].upper()
        an = self.away_pb["folder"].upper()
        print("\n  " + "=" * 74)
        def _lab(i):
            return f"Q{i+1}" if i < QUARTERS else f"OT{i-QUARTERS+1}"
        line = f"  {'':<14}" + "".join(f"{_lab(i):>6}" for i in range(len(self.qscore))) + f"{'TOT':>8}"
        print(line)
        for side, nm in (("away", an), ("home", hn)):
            row = f"  {nm[:13]:<14}" + "".join(f"{q[side]:>6}" for q in self.qscore)
            row += f"{self.score[side]:>8}"
            print(row)
        print("  " + "=" * 74)

    # ── timeouts ─────────────────────────────────────────────────────────────
    def want_timeout(self, side):
        if self.timeouts[side] <= 0 or self.since_to[side] < RUN_TRIGGER:
            return False
        if self.poss_no - self.last_to[side] < TIMEOUT_COOLDOWN_POSS:
            return False
        # no point burning one with the quarter about to end
        return self.clock > 25

    def call_timeout(self, side, coach_fn):
        self.timeouts[side] -= 1
        self.last_to[side] = self.poss_no
        run = self.since_to[side]
        self.since_to[side] = 0
        state = {
            "quarter": self.quarter,
            "clock": _clock(self.clock),
            "score": dict(self.score),
            "margin_for_you": self.score[side] - self.score["away" if side == "home" else "home"],
            "you_are": side,
            "opponent_outscored_you_by_since_last_timeout": run,
            "timeouts_left": dict(self.timeouts),
        }
        # the desk hands over the full picture, not just your own top five
        try:
            state.update(STAFF.live_report(self, side))
        except Exception:                            # noqa: BLE001 - never kill a game for it
            pass
        import plusminus as PM
        state["plusminus_context"] = {k: PM.context([dict(v, name=n) for n, v in self.box[k].items()], "in_game_simulated")
                                     for k in ("home", "away")}
        folder = (self.home_pb if side == "home" else self.away_pb)["folder"]
        state["bench_staff"] = STAFF.assistants(folder)
        if self.quarter >= QUARTERS and self.clock <= 120:
            state["late_game_options"] = ("set {'late': {...}} beside your dials: never_foul / foul_early (trailing: "
                                          "intentional fouls, gated + capped), no_hold, no_two_for_one, "
                                          "close_with [5 names]")
            self.cz["late_to_" + side] = True
        note, newd = coach_fn(side, state) if coach_fn else ("no adjustment", None)
        if isinstance(newd, dict) and isinstance(newd.get("late"), dict):
            self.late[side].update(_late_plan(newd["late"], self.pfile[side]))
            newd = {k: v for k, v in newd.items() if k != "late"} or None
            if self.cz.get("close"):
                self._cz_set_closers()
        if newd:
            merged = dict(self.dials)
            before = merged[side].get("def_mult", 1.0)
            clamped = J.clamp_dials({side: newd})[side]
            # remember it as a FADING adjustment on top of the pre-game plan
            self.adj[side] = {"dials": clamped, "set_at": self.poss_no}
            merged[side] = clamped
            self.dials = merged
            self.rebuild(side)
            # a defensive adjustment changes what the OPPONENT scores, so his side has to be
            # rebuilt too - otherwise "tighten up" would silently do nothing.
            if abs(merged[side].get("def_mult", 1.0) - before) > 1e-9:
                self.rebuild("away" if side == "home" else "home")
        self.timeout_log.append({"q": self.quarter, "clock": _clock(self.clock),
                                 "side": side, "outscored_by": run, "note": note})
        if not self.quiet:
            who = (self.home_pb if side == "home" else self.away_pb)["folder"].upper()
            print(f"  {'-' * 74}")
            print(f"  TIMEOUT {who}  (Q{self.quarter} {_clock(self.clock)}, "
                  f"outscored by {run} since last stoppage, {self.timeouts[side]} left)")
            print(f"     \"{note}\"")
            print(f"  {'-' * 74}")

    # ── play ─────────────────────────────────────────────────────────────────
    def play(self, coach_fn=None):
        per_q = max(1, self.n_poss // QUARTERS)
        for fl_ in self.floor.values():
            fl_.starters = list(fl_.on)
        CZ = self.cz_on
        for q in range(1, QUARTERS + 1):
            self.quarter = q
            self.clock = Q_SECONDS
            qstart = dict(self.score)
            n_reg = per_q - (CR.ENDGAME_TRIPS if (CZ and q == QUARTERS) else 0)
            for i in range(n_reg):
                modes, after = {}, None
                if CZ:
                    self.cz["q4"] = q == QUARTERS
                    d = self.score["home"] - self.score["away"]
                    self.cz["clutch"] = q == QUARTERS and self.clock <= CR.CLUTCH_MIN * 60 and abs(d) <= CR.CLUTCH_MARGIN
                    want_close = self.cz["clutch"] and (self.cz_closers_game or self.late["home"].get("close_with")
                                                        or self.late["away"].get("close_with"))
                    if want_close and not self.cz["close"]:
                        self._cz_set_closers()
                    self.cz["close"] = bool(want_close)
                    if q < QUARTERS and i == per_q - 1:            # end of Q1-Q3: 2-for-1 / hold / heave
                        sd_ = "home" if self.rng_cz.random() < 0.5 else "away"
                        ot_ = "away" if sd_ == "home" else "home"
                        hold = "hold" if not self.late[ot_].get("no_hold") else None
                        if self.rng_cz.random() < CR.P_2FOR1 and not self.late[sd_].get("no_two_for_one"):
                            modes = {sd_: "quick", ot_: hold}
                            after = (sd_, "heave" if self.rng_cz.random() * 8.0 < CR.HEAVE_T else "end_clock")
                            self._cz_stat("two_for_one")
                        else:
                            modes = {ot_: hold}
                            after = (sd_, "heave") if self.rng_cz.random() < CR.P_HEAVE_HOLD else None
                        self._cz_stat("q_end")
                        e0 = (self._tot("pts") - self._tot("ftm"), self._tot("fga"))
                for side in ("away", "home"):
                    pts, note = self._trip(side, modes.get(side))
                    self.clock = max(0, self.clock - self.sec_per_poss)
                    if pts and not self.quiet and (self.poss_no % 4 == 0 or pts == 3):
                        self.render(note)
                if CZ and q < QUARTERS and i == per_q - 1:
                    if after:
                        sd_, kind = after
                        if kind == "heave":
                            x = self._cz_heave(sd_)
                            self.score[sd_] += x; self._pm(sd_, x)
                        else:
                            self._trip(sd_, "end_clock")
                    self._cz_stat("eoq_pts", (self._tot("pts") - self._tot("ftm")) - e0[0])
                    self._cz_stat("eoq_fga", self._tot("fga") - e0[1])
                    self.clock = 0
                # a coach who has just been run on calls one
                # 2026-10-20: poss_no jumps by more than 2 some loops (end-of-quarter trips, extra
                # trips), so "poss_no % N == 0" skipped most checks -> starters played ~48 min.
                # Check on elapsed trips since the last check instead.
                if self.poss_no - getattr(self, "_last_adj", 0) >= ADJ_REBUILD_EVERY:
                    self._last_adj = self.poss_no
                    self._refresh_decay()
                if self.poss_no - getattr(self, "_last_sub", 0) >= FLOOR.SUB_CHECK_POSS and not self.cz["close"]:
                    self._last_sub = self.poss_no
                    for sd in ("home", "away"):
                        for out, inn in self.floor[sd].maybe_sub(locked=self._benched(sd)):
                            if not self.quiet:
                                print(f"  {'':>14}SUB {sd}: {inn} for {out}")
                if not self.cz["close"]:
                    for side in ("home", "away"):
                        if self.want_timeout(side):
                            self.call_timeout(side, coach_fn)
            if CZ and q == QUARTERS:
                self._endgame(CR.ENDGAME_TRIPS * 2 * self.sec_per_poss, coach_fn)
            self.qscore.append({"home": self.score["home"] - qstart["home"],
                                "away": self.score["away"] - qstart["away"]})
            if not self.quiet:
                print(f"  --- end Q{q}:  {self.away_pb['folder']} {self.score['away']} "
                      f"- {self.home_pb['folder']} {self.score['home']} ---")

        # OVERTIME. A basketball game cannot end level, and this one did - a 99-99 Finals
        # game came out of the series runner because there was simply no code path past the
        # fourth quarter. Five-minute periods until somebody leads.
        ot_poss = max(1, int(round(per_q * OT_SECONDS / Q_SECONDS)))
        while self.score["home"] == self.score["away"] and self.overtimes < MAX_OT:
            self.overtimes += 1
            self.quarter = QUARTERS + self.overtimes
            self.clock = OT_SECONDS
            self.cz.update(close=False, clutch=True, q4=True, mode=None)
            qstart = dict(self.score)
            if not self.quiet:
                print(f"  --- TIED {self.score['away']}-{self.score['home']}, "
                      f"OVERTIME {self.overtimes} ---")
            for _ in range(ot_poss):
                for side in ("away", "home"):
                    pts, note = self._trip(side)
                    self.clock = max(0, self.clock - self.sec_per_poss)
                    if pts and not self.quiet:
                        self.render(note)
                self._ot_rotation()
            self.qscore.append({"home": self.score["home"] - qstart["home"],
                                "away": self.score["away"] - qstart["away"]})
        # Still level after MAX_OT full periods: keep taking possessions until
        # the score breaks. Bounded. The last step forbids a tied final.
        guard = 0
        while self.score["home"] == self.score["away"] and guard < 400:
            guard += 1
            for side in ("away", "home"):
                pts, note = self._trip(side)
                self.clock = 0
                if self.score["home"] != self.score["away"]:
                    break
        if self.score["home"] == self.score["away"]:
            raise RuntimeError("overtime guard exhausted; refusing fabricated winning point")
        return self.result()

    def result(self):
        gmins = {"home": self.floor["home"].minutes(48.0 + 5.0 * self.overtimes),
                 "away": self.floor["away"].minutes(48.0 + 5.0 * self.overtimes)}

        def lines(acc, roster, side="home"):
            # MIN is now COUNTED floor time, not a season share flattened onto 240
            gm = gmins[side]
            out = []
            for nm, st in acc.items():
                pl = self.pfile[side].get(nm) or {}

                def one(key):
                    if not pl.get(f"{key}_div_kind"):
                        return None
                    return int(st.get(key, 0))

                out.append({"name": nm, "min": round(gm.get(nm, 0), 1),
                                "pts": st["pts"], "reb": st["reb"], "oreb": st.get("oreb", 0),
                                "ast": st["ast"], "tov": st.get("tov", 0),
                                "stl": one("stl"), "blk": one("blk"), "fl": one("fl"),
                                "fgm": st["fgm"], "fga": st["fga"],
                                "fg_pct": round(100 * st["fgm"] / st["fga"]) if st["fga"] else 0,
                                "tpm": st["tpm"], "tpa": st["tpa"],
                                "ftm": st.get("ftm", 0), "fta": st.get("fta", 0),
                                "dreb": st["reb"] - st.get("oreb", 0), "pm": int(st.get("pm", 0))})
            return sorted(out, key=lambda x: -x["pts"])
        return {
            "home": self.home_pb["folder"], "away": self.away_pb["folder"],
            "score": dict(self.score),
            "margin": self.score["home"] - self.score["away"],
            "total": self.score["home"] + self.score["away"],
            "winner": (self.home_pb if self.score["home"] > self.score["away"]
                       else self.away_pb)["folder"],
            "quarters": self.qscore, "overtimes": self.overtimes,
            "timeouts_used": {k: TIMEOUTS_PER_TEAM - v for k, v in self.timeouts.items()},
            "fouled_out": self.foul_log, "bonus_trips": dict(self.bonus_trips),
            "timeout_log": self.timeout_log,
            "lines_home": lines(self.box["home"], self.H["roster"], "home"),
            "lines_away": lines(self.box["away"], self.A["roster"], "away"),
            "subs": {k: v.subs for k, v in self.floor.items()},
            "sub_log": {k: v.sub_log for k, v in self.floor.items()},
            "matchup_edges": self.matchups[:40],
            "n_poss": self.n_poss, "dials": self.dials,
            "intensity": list(self.intensity_pair), "home_pts_bonus": self.home_pts_bonus,
            "play_counts": self.play_counts,
            "crunch": dict(self.cz["st"], on=bool(self.cz_on)), "late_plan": self.late, "intentional_fouls": self.int_foul_log,
        }


def _late_plan(raw, names):
    """Coach late-game calls -> clean plan. Unknown keys dropped; close_with needs known names."""
    out = {}
    for k in ("never_foul", "foul_early", "no_hold", "no_two_for_one"):
        if raw.get(k):
            out[k] = True
    if out.get("never_foul"):
        out.pop("foul_early", None)
    cw = [n for n in (raw.get("close_with") or []) if n in names][:5]
    if cw:
        out["close_with"] = cw
    return out


# ── coaches ──────────────────────────────────────────────────────────────────
def heuristic_timeout_coach(side, state):
    """Free, deterministic, and deliberately dumb: the baseline an LLM has to beat.

    Down and being run on -> push tempo and lean on whoever is scoring. Up big -> slow it
    down. This is what a coach does on reflex, not what a coach does on insight, and that is
    exactly why it is the control.
    """
    m = state["margin_for_you"]
    run = state["opponent_outscored_you_by_since_last_timeout"]
    state.setdefault("your_leaders", state.get("you") or [])
    d = {}
    if m < -4:
        d["pace_mult_hint"] = None          # pace is shared; handled at the game level
        d["three_rate_mult"] = 1.12
        _ld = state.get("your_leaders") or state.get("you") or []
        top = _ld[0]["name"] if _ld else None
        if top:
            d["usage_mult"] = {top: 1.20}
        note = f"down {abs(m)}, outscored by {run} since the last stoppage: hunt threes, ball to {top}"
    elif m > 8:
        d["three_rate_mult"] = 0.92
        d["tov_mult"] = 0.95
        note = f"up {m}: shorten it, value the ball"
    else:
        note = f"{'+' if m>0 else ''}{m}, no change"
    d.pop("pace_mult_hint", None)
    return note, d


def llm_timeout_coach(spec, model=None, verbose=True, on_error=None, packet_extra=None):
    """A real coach: hands the live game state to the model and applies what comes back.

    packet_extra is added beside live_state. It does not replace the live picture.
    on_error(side, meta) runs when the call fails. A caller that must not invent a
    coached result can raise from there.
    """
    if brain2 is None:
        return None

    def _fn(side, state):
        pkt = {
            "task": "you are mid-game and just called a timeout. adjust YOUR team only.",
            "live_state": state,
            "note": ("These dials replace yours for the REST of the game. Same bounds as "
                     "pre-game. You cannot change the opponent."),
        }
        for k, v in (packet_extra or {}).items():
            if k not in pkt:
                pkt[k] = v
        D, meta = brain2.get_dials(pkt, spec=spec, model=model, use_cache=False, side=side)
        if meta.get("error"):
            if on_error:
                on_error(side, meta)
            return f"[coach unreachable: {meta['error']}]", None
        called = meta.get("called")
        why = meta.get("reasoning") or "no reason given"
        return ((f"CALLED: {called}  |  {why}") if called else why), \
               (D.get(side) or D.get("home"))
    return _fn


def make_coach(home_spec, away_spec, model=None, on_error=None, packet_extra=None):
    """Route each side to its own coach. Either side can be off/heuristic/an LLM spec."""
    fns = {}
    for side, spec in (("home", home_spec), ("away", away_spec)):
        if not spec or spec == "off":
            fns[side] = None
        elif spec == "heuristic":
            fns[side] = heuristic_timeout_coach
        else:
            fns[side] = llm_timeout_coach(spec, model, on_error=on_error, packet_extra=packet_extra)

    def _dispatch(side, state):
        fn = fns.get(side)
        return fn(side, state) if fn else ("no coach", None)
    return _dispatch


# ── CLI ──────────────────────────────────────────────────────────────────────
def _fmt_lines(title, rows, top=9):
    print(f"\n    {title}")
    print(f"      {'player':<22}{'MIN':>5}{'PTS':>5}{'REB':>5}{'AST':>5}{'FG':>9}{'FG%':>5}{'3P':>8}")
    for r in rows[:top]:
        print(f"      {r['name'][:21]:<22}{r['min']:>5.1f}{r['pts']:>5}{r['reb']:>5}{r['ast']:>5}"
              f"{str(r['fgm'])+'-'+str(r['fga']):>9}{r['fg_pct']:>5}"
              f"{str(r['tpm'])+'-'+str(r['tpa']):>8}")


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__); return 2

    def opt(flag, cast=str, default=None):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                try:
                    return cast(argv[i + 1])
                except ValueError:
                    return default
        return default

    home, away = args[0], args[1]
    cfg = sim.load_teams_config()
    lg = J.league_context(list(cfg.keys()))
    hpb, apb = J.load_playbook(home), J.load_playbook(away)
    for pb, nm in ((hpb, home), (apb, away)):
        if not pb["players"]:
            print(f"  no player data for {nm}"); return 1

    hc = opt("--home-coach", default="xai:grok")
    ac = opt("--away-coach", default="xai:gork")
    import lineup_rest as LR
    explicit = opt("--date")
    if explicit:
        gdate, date_source = explicit, "caller"
    else:
        gdate = LR.next_matchup_date(home, away)
        date_source = "next scheduled game" if gdate else "none; rest skipped"
    playoff = "--playoff" in argv
    cup_flag = "--cup" in argv
    auto_cup = bool(gdate) and not playoff and not cup_flag and (
        LR.schedule_says_cup(home, gdate) or LR.schedule_says_cup(away, gdate))
    cup = (cup_flag or auto_cup) and not playoff
    dials, cinfo = J.resolve_head_coaches(
        home, away, home_spec=hc, away_spec=ac, model=opt("--model"),
        playoff=playoff, cup=cup, rotation=opt("--rotation", J.parse_rotation))
    court = Court(hpb, apb, lg,
                  playoff=playoff, cup=cup, game_date=gdate,
                  rotation=opt("--rotation", J.parse_rotation),
                  neutral="--neutral" in argv,
                  seed=opt("--seed", int, 0) or 0,
                  dials=dials,
                  slow="--slow" in argv,
                  quiet="--quiet" in argv)

    print("\n" + "=" * 78)
    print(f"  {away.upper()} at {home.upper()}    "
          f"{'PLAYOFF' if court.playoff else ('NBA CUP' if court.cup else 'regular season')}   "
          f"pace_mult={court.pace_mult} eff_mult={court.eff_mult}   "
          f"{court.n_poss} poss/team  date={gdate} ({date_source})")
    print(f"  coaches: home {hc or 'none'}  |  away {ac or 'none'}")
    print(f"  home_coach={cinfo.get('home_coach')} away_coach={cinfo.get('away_coach')}"
          + ("  fail-closed neutral dials" if cinfo.get("coach_fail_closed") else ""))
    for side, key in (("home", "home_staff"), ("away", "away_staff")):
        rows = cinfo.get(key) or []
        names = ", ".join(x.get("name") for x in rows if x.get("name")) or "(none on file)"
        print(f"  {side}_staff ({len(rows)}): {names}")
    print("=" * 78)

    res = court.play(make_coach(hc, ac, opt("--model")))
    court.scoreboard()

    print(f"\n  FINAL  {res['away']} {res['score']['away']}  -  "
          f"{res['home']} {res['score']['home']}     "
          f"(total {res['total']}, margin {res['margin']:+})")
    print(f"  winner: {res['winner']}   timeouts used: "
          f"home {res['timeouts_used']['home']}, away {res['timeouts_used']['away']}")
    _fmt_lines(res["home"].upper(), res["lines_home"])
    _fmt_lines(res["away"].upper(), res["lines_away"])
    print("\n  NOTE: this is ONE game, not a forecast. The engine's own spread on a total is")
    print("  about +/-20. For a projection use jgame/predict; use this to watch decisions.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
