#!/usr/bin/env python3
"""
jengine.py — the Line Bookie game engine / Brain 1 (read-only over the team folders).
Team-level projection: expected pace, points, spread, total, win probability.

Usage:
  python jengine.py --game <home> <away> [--neutral] [--playoff]
  python jengine.py --game <home> <away> --out-home name1,name2
  python jengine.py --list
  python jengine.py --selftest
"""

import os
import sys
import json
import math
from pathlib import Path

# ── Paths ────────────────────────────────────────────────────────────────────
# Was: KALSHI_DIR = <this script's folder> / "kalshi". That only ever worked because
# Windows is case-insensitive - the scripts sat in ...\bots\ and asked for ...\bots\kalshi,
# which quietly resolved to ...\bots\Kalshi. Move one file and it breaks silently, handing
# back empty dicts instead of raising. kalshi_paths resolves the root properly, from any
# working directory, before or after the reorg.
_BASE = Path(os.path.dirname(os.path.abspath(__file__)))
try:
    from line_bookie import P as _P
    KALSHI_DIR = _P.bb_data         # basketball\data (teams/backtest/odds/narratives/referees)
    BASKETBALL_DIR = _P.sports_basketball
    TEAMS_CONFIG_FILE = _P.teams_config
    LOGS_DIR = _P.bb_logs
except ImportError:                                    # standalone fallback
    def _find_root(start):
        for c in [start, *list(start.parents)[:4]]:
            try:
                if (c / "line_bookie.py").is_file():
                    return c
            except OSError:
                pass
        return start
    _ROOT = Path(os.environ.get("KALSHI_ROOT") or _find_root(_BASE))
    KALSHI_DIR = _ROOT / "basketball" / "data"
    BASKETBALL_DIR = KALSHI_DIR / "teams"
    LOGS_DIR = _ROOT / "basketball" / "logs"
    TEAMS_CONFIG_FILE = BASKETBALL_DIR / "_TEAMS_CONFIG.json"


def team_dir(folder: str) -> Path:
    return BASKETBALL_DIR / folder


# ── Model constants ──────────────────────────────────────────────────────────
HOME_COURT_PTS = 2.6
MARGIN_SD = 11.6
B2B_PENALTY_PTS = 1.6
ALTITUDE_PENALTY_PTS = 1.5
HIGH_ALTITUDE = {"nuggets", "jazz"}
# Playoff deflation — historical average, deliberately NOT fit to one series
# (Spurs-Knicks wanted ~0.91, Thunder-Spurs wanted ~0.99). 0.98 * 0.975 = 0.9555.
PLAYOFF_PACE_MULT = 0.98
PLAYOFF_EFF_MULT = 0.975
# Half the playoff gap from 1.0. Does not change the playoff constants above.
CUP_PACE_MULT = 1.0 - (1.0 - PLAYOFF_PACE_MULT) / 2.0
CUP_EFF_MULT = 1.0 - (1.0 - PLAYOFF_EFF_MULT) / 2.0
FALLBACK_LG_EFF = 114.0
FALLBACK_LG_PACE = 99.5


def _load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default if default is not None else {}


def load_teams_config() -> dict:
    return _load_json(TEAMS_CONFIG_FILE, default={}).get("teams", {})


def _slug(s: str) -> str:
    return "".join(c for c in (s or "").lower() if c.isalnum())


# ── Team model ───────────────────────────────────────────────────────────────
class Team:
    __slots__ = ("folder", "name", "off_rating", "def_rating", "pace",
                 "four_factors", "standings", "onoff", "market")

    def __init__(self, folder, name=None):
        self.folder = folder
        self.name = name or folder
        self.off_rating = None
        self.def_rating = None
        self.pace = None
        self.four_factors = {}
        self.standings = {}
        self.onoff = {}
        self.market = {}

    @property
    def loaded(self) -> bool:
        return None not in (self.off_rating, self.def_rating, self.pace)

    def swing_for(self, player_key: str):
        pk = _slug(player_key)
        for k, v in self.onoff.items():
            if _slug(k) == pk:
                return v.get("net_swing"), v.get("on_share")
        return None


def load_team(folder: str, display_name: str = "") -> Team:
    t = Team(folder, display_name)
    off = _load_json(team_dir(folder) / "playbook" / "offensive_scheme.json")
    deff = _load_json(team_dir(folder) / "playbook" / "defensive_scheme.json")
    team = _load_json(team_dir(folder) / "team.json")
    t.off_rating = off.get("off_rating")
    t.pace = off.get("pace")
    t.four_factors = off.get("four_factors") or {}
    t.def_rating = deff.get("defensive_rating")
    t.standings = team.get("standings") or {}
    t.market = team.get("market_lines") or {}
    for r in (team.get("onoff_ripple") or []):
        nm = r.get("player")
        if nm:
            t.onoff[nm] = {"net_swing": r.get("net_swing"), "on_share": r.get("on_share")}
    return t


def load_league() -> dict:
    return {folder: load_team(folder, meta.get("display_name", folder))
            for folder, meta in load_teams_config().items()}


def league_baselines(teams: dict) -> tuple:
    effs = [t.off_rating for t in teams.values() if t.off_rating is not None]
    paces = [t.pace for t in teams.values() if t.pace is not None]
    return (sum(effs) / len(effs) if effs else FALLBACK_LG_EFF,
            sum(paces) / len(paces) if paces else FALLBACK_LG_PACE)


# ── Math ─────────────────────────────────────────────────────────────────────
def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def american_from_prob(p: float):
    if p <= 0 or p >= 1:
        return None
    if p >= 0.5:
        return round(-100 * p / (1 - p))
    return round(100 * (1 - p) / p)


# ── The engine ───────────────────────────────────────────────────────────────
def project_game(home: Team, away: Team, teams: dict, *,
                 neutral: bool = False, home_out=None, away_out=None,
                 home_b2b: bool = False, away_b2b: bool = False, playoff: bool = False,
                 cup: bool = False,
                 lg_eff: float = None, lg_pace: float = None) -> dict:
    """Project one game. playoff=True applies playoff pace/efficiency deflation.

    cup=True is half of that gap. If both are set, playoff wins. Odds are not read here.
    """
    if not home.loaded or not away.loaded:
        missing = [t.folder for t in (home, away) if not t.loaded]
        raise ValueError(f"missing ratings for: {missing} — run team_tracker --playbook first")

    if lg_eff is None or lg_pace is None:
        lg_eff, lg_pace = league_baselines(teams)

    exp_pace = home.pace * away.pace / lg_pace
    eff_home = home.off_rating + (away.def_rating - lg_eff)
    eff_away = away.off_rating + (home.def_rating - lg_eff)

    if playoff:
        exp_pace *= PLAYOFF_PACE_MULT
        eff_home *= PLAYOFF_EFF_MULT
        eff_away *= PLAYOFF_EFF_MULT
    elif cup:
        exp_pace *= CUP_PACE_MULT
        eff_home *= CUP_EFF_MULT
        eff_away *= CUP_EFF_MULT

    pts_home = eff_home / 100.0 * exp_pace
    pts_away = eff_away / 100.0 * exp_pace

    adj = {"home_court": 0.0, "altitude": 0.0, "home_b2b": 0.0,
           "away_b2b": 0.0, "home_injury": 0.0, "away_injury": 0.0}

    if not neutral:
        pts_home += HOME_COURT_PTS / 2.0
        pts_away -= HOME_COURT_PTS / 2.0
        adj["home_court"] = HOME_COURT_PTS
        if home.folder in HIGH_ALTITUDE:
            pts_away -= ALTITUDE_PENALTY_PTS
            adj["altitude"] = -ALTITUDE_PENALTY_PTS

    if home_b2b:
        pts_home -= B2B_PENALTY_PTS
        adj["home_b2b"] = -B2B_PENALTY_PTS
    if away_b2b:
        pts_away -= B2B_PENALTY_PTS
        adj["away_b2b"] = -B2B_PENALTY_PTS

    hi, hi_notes = _injury_points(home, home_out, exp_pace)
    ai, ai_notes = _injury_points(away, away_out, exp_pace)
    pts_home -= hi
    pts_away -= ai
    adj["home_injury"], adj["away_injury"] = -hi, -ai

    margin = pts_home - pts_away
    total = pts_home + pts_away
    win_home = normal_cdf(margin / MARGIN_SD)

    proj = {
        "home": home.folder, "away": away.folder,
        "neutral": neutral, "playoff": playoff, "cup": bool(cup) and not playoff,
        "exp_pace": round(exp_pace, 1),
        "pts_home": round(pts_home, 1), "pts_away": round(pts_away, 1),
        "margin": round(margin, 1), "spread_home": round(-margin, 1),
        "total": round(total, 1),
        "win_prob_home": round(win_home, 4), "win_prob_away": round(1 - win_home, 4),
        "fair_ml_home": american_from_prob(win_home),
        "fair_ml_away": american_from_prob(1 - win_home),
        "adjustments": {k: round(v, 2) for k, v in adj.items() if v},
        "injury_notes": {"home": hi_notes, "away": ai_notes},
        "eff_home": round(eff_home, 1), "eff_away": round(eff_away, 1),
        "lg_eff": round(lg_eff, 1), "lg_pace": round(lg_pace, 1),
    }
    proj["market_edge"] = _market_edge(home, away, proj)
    return proj


def _injury_points(team: Team, out_list, exp_pace: float):
    if not out_list:
        return 0.0, []
    lost_per100, notes = 0.0, []
    for pk in out_list:
        got = team.swing_for(pk)
        if not got or got[0] is None or got[1] is None:
            notes.append(f"{pk}: no on-off data (skipped)")
            continue
        net_swing, on_share = got
        contrib = on_share * net_swing
        lost_per100 += contrib
        notes.append(f"{pk}: -{round(contrib/100.0*exp_pace, 1)} pts (swing {net_swing}, share {on_share})")
    return lost_per100 / 100.0 * exp_pace, notes


def _market_edge(home: Team, away: Team, proj: dict) -> dict:
    m = home.market or {}
    gl = (m.get("game_lines") or {})
    if not (m.get("home_team") and m.get("away_team")):
        return {}
    edge = {}
    tot = (gl.get("total") or {}).get("line")
    if tot is not None:
        edge["total"] = {"model": proj["total"], "market": tot,
                         "lean": "over" if proj["total"] > tot else "under",
                         "diff": round(proj["total"] - tot, 1)}
    sp = (gl.get("spread") or {}).get("home_line")
    if sp is not None:
        edge["spread"] = {"model_home": proj["spread_home"], "market_home": sp,
                          "diff": round(proj["spread_home"] - sp, 1)}
    return edge


# ── CLI ──────────────────────────────────────────────────────────────────────
def _fmt(proj: dict) -> str:
    L = [f"  {proj['away']}  @  {proj['home']}"
         + ("   (neutral)" if proj["neutral"] else "")
         + ("   [playoff]" if proj.get("playoff") else "")
         + ("   [nba cup]" if proj.get("cup") else "")]
    L.append(f"  projected pace: {proj['exp_pace']} poss")
    L.append(f"  {proj['home']:>14}  {proj['pts_home']:>6}   (eff {proj['eff_home']})")
    L.append(f"  {proj['away']:>14}  {proj['pts_away']:>6}   (eff {proj['eff_away']})")
    L.append(f"  spread (home): {proj['spread_home']:+}    total: {proj['total']}")
    L.append(f"  win prob: {proj['home']} {proj['win_prob_home']*100:.1f}%  |  "
             f"{proj['away']} {proj['win_prob_away']*100:.1f}%")
    L.append(f"  fair ML: {proj['home']} {proj['fair_ml_home']}  |  {proj['away']} {proj['fair_ml_away']}")
    if proj.get("adjustments"):
        L.append(f"  adjustments: {proj['adjustments']}")
    for side in ("home", "away"):
        for n in proj["injury_notes"][side]:
            L.append(f"  injury[{side}]: {n}")
    if proj.get("market_edge"):
        L.append(f"  market edge: {proj['market_edge']}")
    return "\n".join(L)


def main(argv):
    if "--selftest" in argv:
        return _selftest()
    teams = load_league()
    if "--list" in argv:
        ok = sorted(f for f, t in teams.items() if t.loaded)
        bad = sorted(f for f, t in teams.items() if not t.loaded)
        print(f"loadable ({len(ok)}): {', '.join(ok)}")
        if bad:
            print(f"missing ratings ({len(bad)}): {', '.join(bad)}")
        return 0
    if "--game" in argv:
        i = argv.index("--game")
        try:
            home_f, away_f = argv[i + 1], argv[i + 2]
        except IndexError:
            print("usage: python jengine.py --game <home> <away>"); return 2

        def _optlist(flag):
            if flag in argv and len(argv) > argv.index(flag) + 1:
                return [x for x in argv[argv.index(flag) + 1].split(",") if x]
            return []

        if home_f not in teams or away_f not in teams:
            print(f"unknown team(s). try --list. got: {home_f}, {away_f}"); return 2
        try:
            proj = project_game(teams[home_f], teams[away_f], teams,
                                neutral="--neutral" in argv,
                                playoff="--playoff" in argv,
                                cup=("--cup" in argv and "--playoff" not in argv),
                                home_out=_optlist("--out-home"), away_out=_optlist("--out-away"),
                                home_b2b="--home-b2b" in argv, away_b2b="--away-b2b" in argv)
        except ValueError as e:
            print(f"cannot project: {e}"); return 1
        print(_fmt(proj))
        return 0
    print(__doc__)
    return 0


# ── selftest ─────────────────────────────────────────────────────────────────
def _mk(folder, off, deff, pace, ripple=None):
    t = Team(folder, folder)
    t.off_rating, t.def_rating, t.pace = off, deff, pace
    for r in (ripple or []):
        t.onoff[r["player"]] = {"net_swing": r["net_swing"], "on_share": r["on_share"]}
    return t


def _selftest():
    teams = {f"t{i}": _mk(f"t{i}", 114, 114, 100) for i in range(5)}
    lg_eff, lg_pace = league_baselines(teams)
    assert abs(lg_eff - 114) < 1e-9 and abs(lg_pace - 100) < 1e-9

    a, b = _mk("a", 114, 114, 100), _mk("b", 114, 114, 100)
    tt = {"a": a, "b": b}
    p = project_game(a, b, tt, neutral=True)
    assert p["margin"] == 0.0 and abs(p["win_prob_home"] - 0.5) < 1e-6
    assert abs(p["total"] - 228.0) < 1e-6 and abs(p["exp_pace"] - 100.0) < 1e-6

    p2 = project_game(a, b, tt, neutral=False)
    assert abs(p2["margin"] - HOME_COURT_PTS) < 1e-6 and p2["win_prob_home"] > 0.5
    assert abs(p2["total"] - 228.0) < 1e-6

    good, bad = _mk("good", 120, 110, 100), _mk("bad", 108, 118, 100)
    tt2 = {"good": good, "bad": bad, **teams}
    le, lp = league_baselines(tt2)
    pg = project_game(good, bad, tt2, neutral=True, lg_eff=le, lg_pace=lp)
    assert pg["margin"] > 15 and pg["win_prob_home"] > 0.85

    fast, slow = _mk("fast", 114, 114, 106), _mk("slow", 114, 114, 94)
    ttf = {"fast": fast, "slow": slow}
    pf = project_game(fast, _mk("f2", 114, 114, 106), ttf, neutral=True, lg_eff=114, lg_pace=100)
    ps = project_game(slow, _mk("s2", 114, 114, 94), ttf, neutral=True, lg_eff=114, lg_pace=100)
    assert pf["exp_pace"] > 100 and ps["exp_pace"] < 100

    star = [{"player": "Star Guy", "net_swing": 12.0, "on_share": 0.70}]
    ws = _mk("ws", 114, 114, 100, ripple=star)
    base = project_game(ws, b, {"ws": ws, "b": b}, neutral=True)
    hurt = project_game(ws, b, {"ws": ws, "b": b}, neutral=True, home_out=["Star Guy"])
    assert abs((base["pts_home"] - hurt["pts_home"]) - 8.4) < 0.2
    assert hurt["win_prob_home"] < base["win_prob_home"]

    pb = project_game(a, b, tt, neutral=True, home_b2b=True)
    assert abs((0.0 - pb["margin"]) - B2B_PENALTY_PTS) < 1e-6

    reg = project_game(a, b, tt, neutral=True)
    po = project_game(a, b, tt, neutral=True, playoff=True)
    assert po["total"] < reg["total"]
    assert abs(po["total"] - reg["total"] * PLAYOFF_PACE_MULT * PLAYOFF_EFF_MULT) < 0.2
    assert abs(po["margin"]) < 1e-6
    cu = project_game(a, b, tt, neutral=True, cup=True)
    assert abs(cu["total"] - reg["total"] * CUP_PACE_MULT * CUP_EFF_MULT) < 0.2
    assert cu.get("cup") is True and cu.get("playoff") is False

    assert american_from_prob(0.5) == -100
    assert american_from_prob(0.75) == -300 and american_from_prob(0.25) == 300
    print("jengine selftest: ALL PASS (playoff mode included)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
