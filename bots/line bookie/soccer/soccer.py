#!/usr/bin/env python3
r"""
soccer.py - Line Bookie soccer sub bot. Thin entry over the micro sub bots in micro\.

  python soccer.py menu                          Soccer menu (same as line_bookie.py -> 2 Soccer)
  python soccer.py status                        folders, league/club/player counts, data + tunables
  python soccer.py play <league> <home> <away> [--away-league L] [--sims N] [--seed N] [--cup]
                         [--coach] [--provider gork|offline|grok_claude|...] [--agent] [--owner]
                                                 sim (+ coached match) -> packets, cards, inboxes
  python soccer.py fixtures <league> [days]      upcoming league + cup fixtures (ET)
  python soccer.py update [--status|--job NAME|--due]   hands-off updater (sc_updater)
  python soccer.py calib [targets|check|fit] [league] [sims]
  python soccer.py tune [status|pending|apply ID|reject ID|rollback ID]
  python soccer.py autopsy | shadow
  python soccer.py data [all|understat L Y|matches L S|cups|colors]
  python soccer.py sim [soccer_sim args]         passthrough: fetch | proof | selftest | refresh
  python soccer.py selftest                      offline engine self-test (soccer_sim)
  python soccer.py run <micro_script> [args]

Leagues: epl la_liga bundesliga ligue_1 mls. Clubs by folder name (arsenal, real_madrid, ...).
Everything soccer lives under this folder: micro\ data\<league>\<club>\ config\ packets\ cache\ logs\ diag\.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MICRO = HERE / "micro"
DATA = HERE / "data"


def micro(script: str, args: list) -> int:
    f = MICRO / (script if script.endswith(".py") else script + ".py")
    if not f.is_file():
        print(f"  no micro sub bot {f.name} in {MICRO}"); return 2
    return subprocess.call([sys.executable, str(f), *args], cwd=str(MICRO))


def status() -> int:
    print(f"  soccer  {HERE}")
    print(f"  micro sub bots: {len(list(MICRO.glob('*.py')))}")
    for lg in sorted(d for d in DATA.iterdir() if d.is_dir() and not d.name.startswith("_")) if DATA.is_dir() else []:
        clubs = [c for c in lg.iterdir() if c.is_dir()]
        players = sum(len(list((c / "players").glob("*.json"))) for c in clubs)
        print(f"    {lg.name:<11} {len(clubs):>3} clubs  {players:>4} players")
    sh = DATA / "_shared"
    print(f"  shared data files: {len(list(sh.glob('*.json'))) if sh.is_dir() else 0}  (Understat, ESPN match stats, cups, colours)")
    print(f"  tunables: {'yes' if (HERE / 'config' / 'tunables.json').exists() else 'no'}   "
          f"targets: {'yes' if (HERE / 'config' / 'targets.json').exists() else 'no'}")
    return 0


def _opt(a, name, default=None):
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else default


def play(a: list) -> int:
    sys.path.append(str(MICRO))
    import sc_flow as F
    import sc_menu as SMN
    if len(a) < 3:
        print(__doc__); return 2
    lg, home, away = a[0], a[1], a[2]
    sims = _opt(a, "--sims"); seed = _opt(a, "--seed")
    cup = "--cup" in a
    pkt = F.run_sim(lg, home, away, _opt(a, "--away-league"), comp="Cup tie" if cup else None, knockout=cup,
                    sims=int(sims) if sims else None, seed=int(seed) if seed else None)
    SMN.show_sim(pkt)
    co = None
    if "--coach" in a or "--provider" in a:
        co = F.coach_match(pkt, _opt(a, "--provider"), seed=int(seed) if seed else None)
        SMN.show_coached(pkt, co)
    if "--agent" in a:
        print("  agent:", F.send_to_agent(pkt, co))
    if "--owner" in a:
        print("  owner:", F.send_to_owner(pkt, co))
    print(f"  packet: {pkt['path']}")
    return 0


def main(a: list) -> int:
    if not a or a[0] in ("-h", "--help"):
        print(__doc__); return 0
    cmd, rest = a[0], a[1:]
    if cmd == "status":
        return status()
    if cmd == "menu":
        sys.path.append(str(MICRO))
        import sc_menu
        sc_menu.soccer_menu()
        return 0
    if cmd == "play":
        return play(rest)
    if cmd == "fixtures" and rest:
        sys.path.append(str(MICRO))
        import sc_match as SM
        for f in SM.fixtures(rest[0], int(rest[1]) if len(rest) > 1 else 7):
            print(f"  {f['date'].strftime('%a %m-%d %H:%M ET')}  {f['home']} v {f['away']}  {f['comp'] or 'league'}  event {f['event']}")
        return 0
    if cmd == "update":
        return micro("sc_updater", rest or ["--status"])
    if cmd == "calib":
        return micro("sc_calib", rest or ["check"])
    if cmd == "tune":
        return micro("sc_tune", rest or ["status"])
    if cmd == "autopsy":
        return micro("sc_autopsy", rest)
    if cmd == "shadow":
        return micro("sc_shadow", rest)
    if cmd == "data":
        return micro("sc_data", rest or ["help"])
    if cmd == "selftest":
        return micro("soccer_sim", ["selftest"])
    if cmd == "sim":
        return micro("soccer_sim", rest)
    if cmd == "run" and rest:
        return micro(rest[0], rest[1:])
    print(__doc__); return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
