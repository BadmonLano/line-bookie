#!/usr/bin/env python3
r"""
basketball.py - Line Bookie basketball sub bot. Thin entry over the micro sub bots in micro\.

  python basketball.py                              interactive menu (same as line_bookie.py -> Basketball)
  python basketball.py status                       folders, team count, player stat coverage
  python basketball.py sim <home> <away> [opts]     sims -> packet + card in packets\games\
        opts: --sims N --mode regular|cup|playoff --rotation N --injuries live|none|manual
              --neutral --date YYYY-MM-DD --seed N --log-closing / --no-closing --no-card
        teams: folder, abbreviation or name; scheduled game is matched by date when found
  python basketball.py coach <home> <away> [opts]   sim + hand-off to the coaches (compact brief)
        --provider heuristic (default, offline) | live (xAI calls; asks first, or --yes)
        --brief compact|legacy (default: config.json coach_brief, compact)
        --sides coin_flip|fixed|alternate  --send (write the agent package to the inbox)
        --owner (sim or coach: write a summary + the card PNGs to the owner inbox, workspace\owner_inbox)
        coached runs auto-save Opening-Night-style cards to packets\cards\<season>\<date>_<AWAY>@<HOME>\
        with share.url (X post intent; open it, then drag the PNG into the post)
  python basketball.py update [updater args]        --status | --job <name|all> [--dry] | --due | --loop
  python basketball.py tune --status | --apply <proposal.json|id> [--by who] | --rollback <change id>
        guarded engine tuning from the autopsy (bounds, backup, calibration + backtest, auto-rollback)
  python basketball.py sim-legacy <home> <away> [jgame args]   old jgame --game CLI (appends closing_lines)
  python basketball.py coachpack                    old opening-night coachpack
  python basketball.py data [team_tracker args]     data spine (e.g. --all, --audit, --advanced)
  python basketball.py cards [--packet <dir>]       render PNG box cards for a packet
  python basketball.py audit                        per-team player stat coverage
  python basketball.py run <micro_script> [args]    run any micro sub bot by name

Everything basketball lives under this folder: micro\ data\ packets\ cache\ logs\ diag\ _archive\.
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MICRO = HERE / "micro"
TEAMS = HERE / "data" / "teams"


def micro(script: str, args: list) -> int:
    f = MICRO / (script if script.endswith(".py") else script + ".py")
    if not f.is_file():
        print(f"  no micro sub bot {f.name} in {MICRO}"); return 2
    return subprocess.call([sys.executable, str(f), *args], cwd=str(MICRO))


EST_FILE = HERE / "data" / "estimates" / "rookie_estimates.json"
CORE = ("min", "pts", "reb", "ast", "stl", "blk", "tov", "pf", "fga", "fg_pct", "tpa", "tp_pct", "fta", "ft_pct")


def _estimates() -> dict:
    try:
        return (json.loads(EST_FILE.read_text(encoding="utf-8")) or {}).get("players") or {}
    except Exception:
        return {}


def _tier(p: dict) -> str:
    """full = averages + advanced (usage/TS) + shooting zones + synergy play types + game logs."""
    ss = p.get("season_stats") or {}
    av = ss.get("averages") or {}
    adv = ss.get("advanced") or {}
    nc = p.get("note_card") or {}
    has_av = bool(av.get("gp")) and all(av.get(k) is not None for k in CORE)
    full = (has_av and adv.get("usg_pct") is not None and bool((ss.get("shooting") or {}).get("zones"))
            and bool(nc.get("play_types")) and bool(p.get("game_logs")))
    if full:
        return "full"
    if has_av or p.get("game_logs"):
        return "partial"
    return "empty"


def _sim_source(p: dict, key: str, est: dict) -> str:
    """How jgame will play him: nba (stats.nba.com advanced), derived (own ESPN averages),
    estimated (rookie_estimates), or standin (generic replacement)."""
    ss = p.get("season_stats") or {}
    if (ss.get("advanced") or {}).get("usg_pct") is not None:
        return "nba"
    av = ss.get("averages") or {}
    if (av.get("min") or 0) > 0 and (av.get("gp") or ss.get("gp") or 0) >= 3 and av.get("fga") is not None \
            and av.get("fta") is not None and av.get("tov") is not None:
        return "derived"
    if key in est:
        return "estimated"
    return "standin"


def coverage(verbose: bool = True) -> dict:
    est = _estimates()
    keys = ("full", "partial", "empty", "nba", "derived", "estimated", "standin")
    tot = dict.fromkeys(keys, 0); tot["players"] = 0
    rows = []
    for t in sorted(d for d in TEAMS.iterdir() if d.is_dir() and not d.name.startswith("_")):
        c = dict.fromkeys(keys, 0)
        for f in (t / "players").glob("*.json"):
            try:
                p = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not p.get("on_current_roster"):
                continue
            c[_tier(p)] += 1
            c[_sim_source(p, f"{t.name}/{f.stem}", est)] += 1
        rows.append((t.name, c))
        for k in keys:
            tot[k] += c[k]
        tot["players"] += c["full"] + c["partial"] + c["empty"]
    if verbose:
        print(f"  {'':<14}{'--- stat files ---':^20} {'--- how the sim plays him ---':^34}")
        print(f"  {'team':<14}{'full':>6}{'part':>6}{'empty':>7}  {'nba':>6}{'derived':>8}{'est':>6}{'stand-in':>10}")
        for n, c in rows + [("TOTAL", tot)]:
            print(f"  {n:<14}{c['full']:>6}{c['partial']:>6}{c['empty']:>7}  {c['nba']:>6}{c['derived']:>8}"
                  f"{c['estimated']:>6}{c['standin']:>10}")
        print(f"  ({tot['players']} current-roster players; season_only stubs / departed files not counted)")
    return tot


def status() -> int:
    teams = [d for d in TEAMS.iterdir() if d.is_dir() and not d.name.startswith("_")] if TEAMS.is_dir() else []
    print(f"  basketball  {HERE}")
    print(f"  micro sub bots: {len(list(MICRO.glob('*.py')))}   teams: {len(teams)}")
    for sub in ("data", "packets", "cache", "logs", "diag", "_archive"):
        d = HERE / sub
        n = sum(1 for x in d.rglob("*") if x.is_file()) if d.is_dir() else 0
        print(f"    {sub:<9} {n:>5} files")
    t = coverage(verbose=False)
    print(f"  current-roster players {t['players']}: stat files full {t['full']} / partial {t['partial']} / "
          f"empty {t['empty']}; sim plays them as nba {t['nba']} / derived {t['derived']} / "
          f"estimated {t['estimated']} / stand-in {t['standin']}")
    return 0


def _opt(a, flag, default=None, cast=str):
    if flag in a:
        i = a.index(flag)
        if i + 1 < len(a):
            try:
                return cast(a[i + 1])
            except ValueError:
                return default
    return default


def game_cmd(cmd, rest):
    """sim / coach through micro/gameflow.py (no subprocess, no jgame CLI)."""
    sys.path.insert(0, str(MICRO))
    import gameflow as GF
    import updater as UP
    if len(rest) < 2:
        print(f"  usage: basketball.py {cmd} <home> <away> [opts]  (see -h)"); return 2
    h, a = GF.resolve_team(rest[0]), GF.resolve_team(rest[1])
    if not h or not a or h == a:
        print(f"  could not resolve teams {rest[0]!r} / {rest[1]!r}"); return 2
    date = _opt(rest, "--date")
    if date:
        pool = GF.games_on(date)
    else:                                   # 2026-11-26: the NEXT scheduled meeting (in progress counts), not the first
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        cut = _dt.now(_tz.utc) - _td(hours=4)
        pool = sorted((x for x in UP.all_games() if x["tip"] and not x["completed"] and x["tip"] >= cut), key=lambda x: x["tip"])
    g = next((x for x in pool if x["home"] == h and x["away"] == a), None)
    if g is None and not date:
        print(f"  no upcoming {a} @ {h} game in the schedule; simming a neutral-date game (use --date YYYY-MM-DD to pick one)")
    elif g is not None and not date:
        print(f"  next {a} @ {h}: {g['tip'].astimezone().strftime('%Y-%m-%d %H:%M')} (event {g['event_id']})")
    log = True if "--log-closing" in rest else (False if "--no-closing" in rest else None)
    p = GF.run_sim(h, a, sims=_opt(rest, "--sims", 1000, int), mode=_opt(rest, "--mode", "regular"),
                   rotation=_opt(rest, "--rotation", None, int), injuries=_opt(rest, "--injuries", "live"),
                   neutral="--neutral" in rest, game_date=date,
                   event_id=g["event_id"] if g else None, tip=g["tip"] if g else None,
                   seed=_opt(rest, "--seed", 0, int), log_closing=log, cards="--no-card" not in rest)
    import bb_menu as M
    M.show_sim(p)
    if cmd == "sim":
        if "--owner" in rest:
            print(f"  wrote {GF.send_to_owner(p)}")
        if p.get("share_url"):
            print(f"  share  {p['share_url']}")
        return 0
    prov = _opt(rest, "--provider", "heuristic")
    brief = _opt(rest, "--brief", None) or GF.coach_mode()
    sides = GF.assign_sides(p, how=_opt(rest, "--sides"))
    print(f"  briefing {brief}; side draw ({sides['how']}): Grok -> {sides['grok']}, Gork -> {sides['gork']}")
    if prov == "live" and "--yes" not in rest:
        n = "2 calls (one per coach, +1 only to repair a bad reply)" if brief == "compact" else "2 pre-game + 1 per timeout (6-12)"
        if not sys.stdin.isatty():
            print("  live coaching makes xAI API calls; rerun with --yes to confirm"); return 2
        if input(f"  live coaching makes xAI API calls: {n}. Make the API calls now? (y/n) [n] ").strip().lower() not in ("y", "yes"):
            print("  not called."); return 2
    c = GF.coach_game(p, provider=prov, sides=sides, brief=brief)
    M.show_coached(c, p)
    if c["ok"] and "--send" in rest:
        print(f"  wrote {GF.send_to_agent(p, c)}")
    if "--owner" in rest:
        print(f"  wrote {GF.send_to_owner(p, c if c['ok'] else None)}")
    link = GF.share_link(p, c if c["ok"] else None)
    if link:
        print(f"  share  {link}")
    return 0 if c["ok"] else 1


def main(a: list) -> int:
    if not a:
        sys.path.insert(0, str(MICRO))
        import bb_menu
        try:
            bb_menu.basketball_menu()
        except bb_menu.Back:
            pass
        return 0
    if a[0] in ("-h", "--help"):
        print(__doc__); return 0
    cmd, rest = a[0], a[1:]
    if cmd == "status":
        return status()
    if cmd == "audit":
        coverage(); return 0
    if cmd in ("sim", "coach"):
        return game_cmd(cmd, rest)
    if cmd == "tune":
        return micro("tune", rest)
    if cmd == "update":
        return micro("updater", rest or ["--status"])
    if cmd == "menu":
        return main([])
    if cmd == "sim-legacy":
        if len(rest) < 2:
            print("  usage: basketball.py sim-legacy <home> <away> [jgame args]"); return 2
        extra = rest[2:]
        if "--roster" not in extra:
            extra += ["--roster", "current"]
        return micro("jgame", ["--game", rest[0], rest[1], *extra])
    if cmd == "coachpack":
        return micro("coachpack", rest)
    if cmd == "data":
        return micro("team_tracker", rest)
    if cmd == "cards":
        return micro("cards", rest)
    if cmd == "run" and rest:
        return micro(rest[0], rest[1:])
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
