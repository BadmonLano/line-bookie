#!/usr/bin/env python3
"""
fields.py — what stats do we ACTUALLY have stored per player? Audits a real player file against
a reference column list (StatMuse-style box columns) and shows exactly what's present/missing.

Usage:
  python fields.py                 # picks a well-populated player automatically
  python fields.py --team pistons
  python fields.py --player "Cade Cunningham"
"""
import sys, json, glob, os
from pathlib import Path
import jengine as sim

# StatMuse team-stats columns -> where we'd expect to find them
REF = [
    ("GP",   ["season_stats.averages.gp", "game_logs(count)"]),
    ("GS",   ["season_stats.averages.gs", "game_logs[].starter"]),
    ("MIN",  ["season_stats.averages.min", "game_logs[].min"]),
    ("PTS",  ["season_stats.averages.pts", "game_logs[].pts"]),
    ("REB",  ["season_stats.averages.reb", "game_logs[].reb"]),
    ("AST",  ["season_stats.averages.ast", "game_logs[].ast"]),
    ("STL",  ["season_stats.averages.stl", "game_logs[].stl"]),
    ("BLK",  ["season_stats.averages.blk", "game_logs[].blk"]),
    ("FGM",  ["season_stats.averages.fgm", "game_logs[].fgm"]),
    ("FGA",  ["season_stats.averages.fga", "game_logs[].fga"]),
    ("FG%",  ["season_stats.averages.fg_pct"]),
    ("3PM",  ["season_stats.averages.tpm", "game_logs[].tpm"]),
    ("3PA",  ["season_stats.averages.tpa", "game_logs[].tpa"]),
    ("3P%",  ["season_stats.averages.tp_pct"]),
    ("FTM",  ["season_stats.averages.ftm", "game_logs[].ftm"]),
    ("FTA",  ["season_stats.averages.fta", "game_logs[].fta"]),
    ("FT%",  ["season_stats.averages.ft_pct"]),
    ("TS%",  ["season_stats.advanced.ts_pct"]),
    ("OREB", ["season_stats.averages.oreb", "game_logs[].oreb", "season_stats.advanced.oreb_pct(rate only)"]),
    ("DREB", ["season_stats.averages.dreb", "game_logs[].dreb", "season_stats.advanced.dreb_pct(rate only)"]),
    ("TOV",  ["season_stats.averages.tov", "game_logs[].tov"]),
    ("PF",   ["season_stats.averages.pf", "game_logs[].pf"]),
]


def dig(obj, path):
    """resolve a dotted path; supports 'game_logs[].x' and '(count)' markers."""
    if "(count)" in path:
        base = path.split("(")[0].strip(".")
        v = dig(obj, base)
        return len(v) if isinstance(v, list) else None
    if "[]" in path:
        head, _, tail = path.partition("[].")
        logs = dig(obj, head)
        if isinstance(logs, list):
            for g in logs:
                if isinstance(g, dict) and tail in g and g[tail] is not None:
                    return g[tail]
        return None
    cur = obj
    for part in path.split("."):
        part = part.split("(")[0]
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def pick_player(team=None, name=None):
    folders = [team] if team else list(sim.load_teams_config().keys())
    best, best_score = None, -1
    for f in folders:
        pdir = sim.team_dir(f) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = sim._load_json(pf, default={})
            if name and (p.get("name") or "").lower() != name.lower():
                continue
            score = len(p.get("game_logs") or []) + (10 if (p.get("season_stats") or {}).get("advanced") else 0)
            if score > best_score:
                best, best_score = (p, f, pf.name), score
        if name and best:
            break
    return best


def main(argv):
    team = name = None
    if "--team" in argv:
        team = argv[argv.index("--team") + 1]
    if "--player" in argv:
        name = argv[argv.index("--player") + 1]
    got = pick_player(team, name)
    if not got:
        print("no player file found. check the folder path / team name.")
        return 1
    p, folder, fname = got
    print("=" * 74)
    print(f"  FIELD AUDIT — {p.get('name')}  ({folder}/{fname})")
    print(f"  game_logs: {len(p.get('game_logs') or [])}")
    print("=" * 74)
    print(f"  {'column':<7}{'have?':<7}{'found at'}")
    missing = []
    for col, paths in REF:
        hit = None
        for path in paths:
            v = dig(p, path)
            if v is not None:
                hit = (path, v)
                break
        if hit:
            val = hit[1]
            if isinstance(val, float):
                val = round(val, 3)
            print(f"  {col:<7}{'YES':<7}{hit[0]}  = {val}")
        else:
            missing.append(col)
            print(f"  {col:<7}{'--':<7}{' | '.join(paths)}")
    print("\n  " + "-" * 70)
    if missing:
        print(f"  MISSING ({len(missing)}): {', '.join(missing)}")
    else:
        print("  nothing missing — every reference column is stored.")
    # what we have that a box score does NOT
    ss = p.get("season_stats") or {}
    extra = [k for k in ("advanced", "derived", "shooting", "clutch", "on_off") if ss.get(k)]
    other = [k for k in ("note_card", "matchup_history", "reach", "injury_status", "market_props") if p.get(k)]
    print(f"  BEYOND a box score: season_stats[{', '.join(extra) or '-'}]"
          f"{('  + ' + ', '.join(other)) if other else ''}")
    print("\n  raw keys in one game_log entry:")
    logs = p.get("game_logs") or []
    if logs:
        print("    " + ", ".join(sorted(logs[0].keys())))
    print("  keys in season_stats.averages:")
    avg = ss.get("averages") or {}
    print("    " + (", ".join(sorted(avg.keys())) if isinstance(avg, dict) and avg else "-"))
    print("=" * 74)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))