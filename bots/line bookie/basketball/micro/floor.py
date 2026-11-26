#!/usr/bin/env python3
"""
floor.py - five slots per side. A slot is a position on the floor, not a person.

THE MODEL
  Each team has five bots on the court. A bot is a CONTAINER: it holds whichever player is
  currently loaded into it and behaves exactly like that player's numbers. A substitution is
  not a new bot, it is a different loadout in the same slot. Ten slots, one game, always.

WHY THIS HAD TO CHANGE
  Until now the engine had no floor at all. Every possession it picked a shooter from a
  weighted lottery over all nine rotation players - Wembanyama and his backup could both
  "shoot" on consecutive trips, minutes were just the size of a lottery ticket, and nobody
  was ever guarding anybody. That is why none of the good data could be used: you cannot
  apply "Anunoby held Wemby to .486 over 61 possessions" when there is no such thing as
  being matched up.

  With five slots a side, three things become expressible for the first time:
      - only the five on the floor can shoot, rebound or assist
      - the defender is the opposing slot, so matchup_history has a place to land
      - MIN in the box is counted, not assumed from a season share

SUBSTITUTIONS - pacing, not hand-tuned stints
  Every player carries a target share of the team's minutes. At each check we compute how far
  behind or ahead of pace each player is and put the five hungriest eligible bodies on the
  floor. Nobody tuned a stint length; the rotation falls out of the targets, and everyone
  converges on the minutes the data says they play. A hysteresis gap stops the five from
  thrashing on every check.

WHAT THIS DELIBERATELY DOES NOT DO
  No foul trouble, no fatigue, no coach-specified lineups yet. Position matching is loose -
  a slot is an ordering by size, not a rule that a guard can never play the 5. Making those
  hard would need data the folder does not have.
"""

import unicodedata

SLOT_NAMES = ["PG", "SG", "SF", "PF", "C"]
N_SLOTS = 5
SUB_CHECK_POSS = 10         # look at the rotation this often (both teams' trips)
SUB_HYSTERESIS = 0.045      # only swap when the bench guy is this much hungrier
MIN_STINT_POSS = 12         # a player just subbed in stays on at least this long
MIN_REST_POSS = 8           # ...and once he sits, he sits at least this long
MAX_SWAPS_PER_CHECK = 1     # one body at a time; two at once thrashes the lineup


def _norm(s):
    t = unicodedata.normalize("NFKD", s or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split()
                    if w not in ("jr", "sr", "ii", "iii", "iv", "v"))


_POS_RANK = {"pg": 0, "g": 1, "sg": 1, "gf": 2, "sf": 2, "f": 3, "pf": 3, "fc": 4, "c": 4}


def _size_rank(p):
    """Where this player sits on the guard-to-big axis, 0.0 .. 5.0.

    The listed position sets the group, rebound rate orders players inside it. Position alone
    is not enough: these files list "G", "F", "C" and nothing finer, so three guards all came
    back as the same number and the size axis collapsed to two values - which made slot-to-slot
    defender assignment arbitrary. Rebound rate is the cheapest honest tiebreaker on disk and
    it puts a 7'4" centre behind a wing listed at the same letter.

    Falls back to rebound rate alone when the file has no position at all.
    """
    reb = p.get("reb") or 0.0
    within = min(0.99, reb / 0.20)          # 0.0 (perimeter) .. ~1.0 (glass-eater)
    pos = (p.get("position") or "").strip().lower().replace("-", "")
    if pos in _POS_RANK:
        return _POS_RANK[pos] + within
    return (0 if reb < 0.06 else 1 if reb < 0.09 else 2 if reb < 0.12 else 3 if reb < 0.16
            else 4) + within


class Floor:
    """One team's ten-ish bodies, five of them on the court at any moment."""

    def __init__(self, roster, team_minutes=240.0):
        self.roster = list(roster)
        self.by_name = {p["name"]: p for p in self.roster}
        tot = sum((p.get("gmin") or 0) for p in self.roster) or 1.0
        # Fraction of GAME TIME each player should be on the floor - not fraction of the
        # team's 240 man-minutes. Five bodies are out there every possession, so the shares
        # of the ten players sum to 5.0, not 1.0. Dividing by `tot` alone made every target
        # five times too small, which buried the real spread under a term that was identical
        # for everyone and drove the controller toward equal minutes. That was the flat
        # rotation: a 37-minute starter and a 16-minute reserve looked the same to it.
        self.target = {p["name"]: N_SLOTS * (p.get("gmin") or 0) / tot for p in self.roster}
        self.rank = {p["name"]: _size_rank(p) for p in self.roster}
        self.played = {p["name"]: 0 for p in self.roster}     # possessions on the floor
        self.stint = {p["name"]: 0 for p in self.roster}
        self.rest = {p["name"]: MIN_REST_POSS for p in self.roster}
        self.total_poss = 0
        self.subs = 0
        self.sub_log = []
        self.on = self._opening_five()
        for n in self.on:
            self.stint[n] = 0

    def _opening_five(self):
        """Starters: the five biggest minute targets, spread across the size axis."""
        pool = sorted(self.roster, key=lambda p: -self.target.get(p["name"], 0))
        # DEPTH CHART FIRST: if the pre-game step marked starters (ESPN chart, next man up
        # already slid in for a scratch), they open the game. Short of five: fill as before.
        ds = [p["name"] for p in pool if p.get("depth_start") and self.target.get(p["name"], 0) > 0]
        if ds:
            chosen = ds[:N_SLOTS]
            for p in pool:
                if len(chosen) >= N_SLOTS:
                    break
                if p["name"] not in chosen:
                    chosen.append(p["name"])
            return sorted(chosen, key=lambda n: self.rank[n])
        chosen, used_groups = [], []
        for p in pool:
            if len(chosen) >= N_SLOTS:
                break
            # Spread on the POSITION GROUP, not the exact rank. Ranks are continuous now
            # (position + rebound tiebreak), so no two players ever share one and this filter
            # would have quietly become a no-op that starts the top five minute-getters
            # regardless of whether any of them is a centre.
            g = int(self.rank[p["name"]])
            if g not in used_groups or len(pool) < N_SLOTS * 2:
                chosen.append(p["name"]); used_groups.append(g)
        for p in pool:                       # top up if the spread left us short
            if len(chosen) >= N_SLOTS:
                break
            if p["name"] not in chosen:
                chosen.append(p["name"])
        return sorted(chosen, key=lambda n: self.rank[n])

    # ── clock ────────────────────────────────────────────────────────────────
    def tick(self):
        self.total_poss += 1
        for n in self.played:
            if n in self.on:
                self.played[n] += 1
                self.stint[n] += 1
                self.rest[n] = 0
            else:
                self.rest[n] += 1

    def share(self, name):
        return self.played[name] / self.total_poss if self.total_poss else 0.0

    def hunger(self, name):
        """How far behind his intended minutes this player is. Negative = overplayed."""
        return self.target.get(name, 0.0) - self.share(name)

    # ── substitutions ────────────────────────────────────────────────────────
    def maybe_sub(self, locked=()):
        """Swap the most overplayed man on the floor for the hungriest on the bench.

        `locked` are players a coach has pinned on (or off) - a bench call sets min_mult 0,
        which zeroes the target, so they simply never come up hungry.
        """
        if self.total_poss < MIN_STINT_POSS:
            return []
        gone = getattr(self, "fouled", ())
        bench = [p["name"] for p in self.roster
                 if p["name"] not in self.on and self.target.get(p["name"], 0) > 0 and p["name"] not in gone]
        if not bench:
            return []
        moves = []
        for _ in range(MAX_SWAPS_PER_CHECK):
            out = min((n for n in self.on if n not in locked
                       and self.stint[n] >= MIN_STINT_POSS),
                      key=self.hunger, default=None)
            if out is None:
                break
            cand = [n for n in bench if n not in self.on and n not in locked
                    and self.rest[n] >= MIN_REST_POSS]
            if not cand:
                break
            inn = max(cand, key=self.hunger)
            if self.hunger(inn) - self.hunger(out) < SUB_HYSTERESIS:
                break
            self.on[self.on.index(out)] = inn
            self.stint[inn] = 0
            self.rest[inn] = 0
            self.stint[out] = 0
            self.rest[out] = 0
            self.subs += 1
            moves.append((out, inn))
            self.sub_log.append({"poss": self.total_poss, "out": out, "in": inn})
        if moves:
            self.on.sort(key=lambda n: self.rank[n])
        return moves

    # ── foul-outs (court.py, 2026-10-17) ─────────────────────────────────────
    def foul_out(self, name):
        """Six fouls: gone for the game. If he is on the floor, the next man at his spot (nearest
        size rank on the bench with minutes, then the biggest minute target) comes in now.
        Returns the replacement's name, or None."""
        if not hasattr(self, "fouled"):
            self.fouled = set()
        if name in self.fouled:
            return None
        self.fouled.add(name)
        self.target[name] = 0.0
        if name not in self.on:
            return None
        bench = [p["name"] for p in self.roster if p["name"] not in self.on and p["name"] not in self.fouled]
        if not bench:
            return None
        live = [n for n in bench if self.target.get(n, 0) > 0] or bench
        r0 = self.rank.get(name, 2.0)
        inn = min(live, key=lambda n: (abs(self.rank.get(n, 2.0) - r0), -self.target.get(n, 0)))
        self.on[self.on.index(name)] = inn
        self.stint[inn] = 0; self.rest[inn] = 0; self.stint[name] = 0; self.rest[name] = 0
        self.subs += 1
        self.sub_log.append({"poss": self.total_poss, "out": name, "in": inn, "why": "fouled out"})
        self.on.sort(key=lambda n: self.rank[n])
        return inn

    # ── what the possession engine asks for ──────────────────────────────────
    def on_court(self):
        return [self.by_name[n] for n in self.on]

    def defender_for(self, slot_index):
        """The opposing slot guarding this one. Same index on the size axis."""
        return self.on[min(slot_index, len(self.on) - 1)] if self.on else None

    def slot_of(self, name):
        return self.on.index(name) if name in self.on else None

    def minutes(self, game_minutes=48.0):
        """Counted floor time, not a season share. This is what the box should print."""
        if not self.total_poss:
            return {n: 0.0 for n in self.played}
        return {n: round(game_minutes * self.played[n] / self.total_poss, 1)
                for n in self.played}


# ── matchup history ──────────────────────────────────────────────────────────
def matchup_edge(shooter_file, defender_name, min_poss=25):
    """How this shooter has actually done against this defender, relative to himself.

    Returns a multiplier on shot quality, or None when the pair has no meaningful history.
    Built from season matchup data the tracker already collects and nothing has ever read:
    possessions, points and field goals for that exact pair.

    Bounded hard. A 40-possession sample is a whisper, not a law, and the whole project's
    rule is that nothing invents points - this can only tilt a shot a few percent.
    """
    hist = shooter_file.get("matchup_history") or []
    if not hist or not defender_name:
        return None
    key = _norm(defender_name)
    row = next((h for h in hist if _norm(h.get("defender")) == key), None)
    if not row:
        return None
    try:
        poss = float(row.get("poss") or 0)
        fga = float(row.get("fga") or 0)
        pts = float(row.get("pts") or 0)
    except (TypeError, ValueError):
        return None
    if poss < min_poss or fga < 10:
        return None
    # points per shot against this defender vs a league-ish baseline of ~1.05
    pps = pts / fga
    base = 1.05
    raw = pps / base
    # shrink toward 1.0 by sample size: 100 possessions gets you about half the signal
    w = min(1.0, poss / 200.0)
    edge = 1.0 + (raw - 1.0) * w
    return max(0.88, min(1.12, edge))
