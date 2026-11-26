#!/usr/bin/env python3
"""
transfer.py — how much of a player's production is HIS, and how much is the TEAM's umbrella?

Natural experiment: some players played for 2+ teams in the same season. Same guy, same year,
different system. Splitting their game logs by team measures directly how much each rate TRAVELS
with the player vs. gets reshaped by the team he's on.

For each multi-team player it computes, per team stint:
    TS%          efficiency (pts / (2*(FGA + 0.44*FTA)))       <- how much does the SYSTEM lift it?
    SHOTS/36     shot volume rate (FGA + 0.44*FTA + TOV)/36    <- his usage appetite
    REB/36, AST/36
and reports the SWING between stints. Small swing = the weight is the player's (carries on trade).
Big swing = the weight is the team's (must be re-based when he moves).

Reads the team folders' player game_logs. READ-ONLY.

Usage:
  python transfer.py                 # every multi-team player found across the league
  python transfer.py --min-games 8   # require this many games per stint (default 5)
"""

import os
import sys
import statistics
from pathlib import Path

import jengine as sim


def _f(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return None


def _stint_rates(games):
    """Aggregate a set of game logs into rate stats."""
    mins = pts = fga = fta = tov = reb = ast = 0.0
    n = 0
    for g in games:
        m = _f(g.get("min"))
        if m is None or m <= 0:
            continue
        n += 1
        mins += m
        pts += _f(g.get("pts")) or 0
        fga += _f(g.get("fga")) or 0
        fta += _f(g.get("fta")) or 0
        tov += _f(g.get("tov")) or 0
        reb += _f(g.get("reb")) or 0
        ast += _f(g.get("ast")) or 0
    if not n or mins <= 0:
        return None
    tsa = fga + 0.44 * fta
    return {
        "gp": n, "min_pg": mins / n,
        "ts": (pts / (2 * tsa)) if tsa else None,
        "shots36": (fga + 0.44 * fta + tov) / mins * 36,
        "reb36": reb / mins * 36,
        "ast36": ast / mins * 36,
        "pts36": pts / mins * 36,
    }


def _collect():
    """{player_name: {team_abbrev: [game logs]}} for players whose logs span 2+ teams."""
    out = {}
    for folder in sim.load_teams_config():
        pdir = sim.team_dir(folder) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = sim._load_json(pf, default={})
            nm = p.get("name")
            logs = p.get("game_logs") or []
            if not nm or not logs:
                continue
            by_team = {}
            for g in logs:
                t = g.get("team")
                if t:
                    by_team.setdefault(t, []).append(g)
            if len(by_team) >= 2:
                out[nm] = by_team
    return out


def _pct(x):
    return f"{x*100:.0f}%" if x is not None else "  -"


def run(min_games=5):
    players = _collect()
    if not players:
        print("no multi-team players found in the folders (need game_logs with a 'team' field).")
        return 1

    print("=" * 88)
    print("  TRANSFER TEST — same player, same season, different teams")
    print("  does the weight travel with the PLAYER, or does the TEAM umbrella reshape it?")
    print("=" * 88)

    swings = {"ts": [], "shots36": [], "reb36": [], "ast36": []}
    shown = 0
    for nm in sorted(players):
        stints = []
        for team, games in players[nm].items():
            r = _stint_rates(games)
            if r and r["gp"] >= min_games:
                stints.append((team, r))
        if len(stints) < 2:
            continue
        shown += 1
        stints.sort(key=lambda x: -x[1]["gp"])
        print(f"\n  {nm}")
        print(f"    {'team':<7}{'GP':>3}{'MIN':>6}{'TS%':>7}{'SHOTS/36':>10}{'REB/36':>8}{'AST/36':>8}{'PTS/36':>8}")
        for team, r in stints:
            print(f"    {team:<7}{r['gp']:>3}{r['min_pg']:>6.1f}{_pct(r['ts']):>7}"
                  f"{r['shots36']:>10.1f}{r['reb36']:>8.1f}{r['ast36']:>8.1f}{r['pts36']:>8.1f}")
        # swing between the two biggest stints
        (t1, a), (t2, b) = stints[0], stints[1]
        line = "    swing: "
        for k, label in (("ts", "TS"), ("shots36", "SHOTS"), ("reb36", "REB"), ("ast36", "AST")):
            av, bv = a.get(k), b.get(k)
            if av is None or bv is None or not av:
                continue
            rel = abs(av - bv) / ((av + bv) / 2)
            swings[k].append(rel)
            line += f"{label} {rel*100:>4.0f}%   "
        print(line)

    if not shown:
        print(f"\n  no player had 2 stints of >= {min_games} games. try --min-games 3")
        return 0

    print("\n" + "=" * 88)
    print(f"  VERDICT across {shown} multi-team players — average swing between teams:")
    for k, label in (("shots36", "SHOT VOLUME (usage appetite)"), ("ts", "TS% (efficiency)"),
                     ("reb36", "REBOUNDING"), ("ast36", "ASSISTS")):
        vals = swings[k]
        if not vals:
            continue
        m = statistics.mean(vals) * 100
        tag = "TRAVELS with the player" if m <= 12 else ("mixed" if m <= 25 else "RESHAPED by the team")
        print(f"    {label:<32} {m:>5.0f}%   -> {tag}")
    print("\n  read: low swing = that weight is the PLAYER's, carry it on a trade unchanged.")
    print("        high swing = that weight belongs to the TEAM's system, re-base it when he moves.")
    print("=" * 88)
    return 0


def main(argv):
    mg = 5
    if "--min-games" in argv:
        try:
            mg = int(argv[argv.index("--min-games") + 1])
        except (IndexError, ValueError):
            pass
    return run(mg)


if __name__ == "__main__":
    sys.exit(main(sys.argv))