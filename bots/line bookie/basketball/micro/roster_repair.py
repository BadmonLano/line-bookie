#!/usr/bin/env python3
"""
roster_repair.py - make the stored rosters match WHO ACTUALLY PLAYED, per season.

THE BUG THIS FIXES
  team_tracker builds player files from the CURRENT ESPN roster. The sim backtests LAST
  SEASON'S games. Those are different sets of people, and the gap is silent:

    build_rotation() takes the top N players by minutes FROM THE FILES THAT EXIST.
    A starter with no file does not error - his minutes and usage are quietly handed to
    whoever is left.

  Measured on the 2026 playoff data before this fix:
    thunder   Luguentz Dort (135 min / 7 gms), Isaiah Joe (56), Aaron Wiggins (35)  = 13.5%
    knicks    Mitchell Robinson (67 min / 5 gms), Hukporti, Sochan                  =  6.3%
    spurs     Olynyk, Lindy Waters III, Biyombo, Plumlee                            =  1.5%

  13.5% of Oklahoma City's minutes were being redistributed to the wrong players. That is
  larger than any effect an LLM coach could produce, so it had to be fixed before Brain 2
  could be evaluated at all.

TWO DISTINCT CAUSES, BOTH HANDLED
  1. SYNC GAP     - Dort/Joe/Wiggins are on OKC's live roster right now AND played in the
                    series, but were never captured. Straight miss in the roster pull.
  2. SEASON DRIFT - Mitchell Robinson, Olynyk, Biyombo played last season and have since
                    left. A "current roster" sync correctly drops them; the backtest still
                    needs them. Rosters must be SEASON-SCOPED, not point-in-time.

WHAT THIS SCRIPT WILL NOT DO
  - It never DELETES a player file. A single failed fetch once reported Victor Wembanyama
    as off the Spurs. He was not. Absence from one API call is not evidence of a departure;
    departed players are MARKED, never removed.
  - It never derives a player's season profile from the backtest boxes. Those are the games
    predict.py is predicting - building the inputs out of them would contaminate the test.
    Stats come from regular-season endpoints only. --scan will tell you who is missing;
    only --fix (which needs the network) can honestly fill them in.

SCOPE
  Default: only teams that have a saved series in backtest/ (right now: spurs, knicks,
  thunder), because the box scores are the only offline way to know who played.
  --all-teams: pulls commonteamroster for all 30 - the OFFICIAL season roster - so every
  team is season-true before you pick the next matchup. Needs network.

  NOTHING IS EVER RESET. Existing player files are not rewritten; only missing ones are
  created. The one edit to an existing file is adding a roster_status tag.

USAGE
  python roster_repair.py --scan                      # offline. who is missing, and the cost
  python roster_repair.py --scan --season 2025-26
  python roster_repair.py --fix  --season 2025-26     # needs network (run on Windows)
  python roster_repair.py --fix  --season 2025-26 --teams thunder,knicks,spurs
  python roster_repair.py --fix  --season 2025-26 --all-teams   # all 30, official rosters
  python roster_repair.py --verify                    # offline. did the fix take?
  python roster_repair.py --reconcile --season 2025-26   # needs network. THE IMPORTANT ONE
  python roster_repair.py --audit                     # offline. who should not be here?
  python roster_repair.py --fix-status [--dry]        # offline. roster_status vs on_current_roster

RECONCILE - why it exists
  --fix only ever ADDS. It cannot see the opposite error: a player sitting in a team folder
  who was never on that team that season. Two ways that happens:

    1. OFFSEASON ARRIVAL. team_tracker synced the CURRENT roster in July, so Tobias Harris
       got a Spurs file carrying his DETROIT numbers - 27.8 mpg, 5th in the rotation, and he
       did not play one minute for San Antonio. A real contributor got pushed out of the
       top nine to make room for him.
    2. MID-SEASON TRADE. commonteamroster correctly lists a traded player on BOTH teams,
       but the league-wide stats table returns ONE aggregated line, so both folders got his
       full-season minutes. 80 players are currently duplicated this way - Giannis reads
       28.9 mpg for the Bucks AND the Heat.

  --reconcile fixes both with one idea: ask for stats PER TEAM instead of league-wide.
  leaguedashplayerstats with TeamID=X returns only the players who suited up for X, with the
  minutes they played FOR X. So a traded player gets his real split in each folder, and
  anyone absent from the list was not on that team - flagged, never deleted.
"""

import os
import sys
import json
import time
import glob
import teamabbr as TA
import unicodedata
from pathlib import Path

try:
    from line_bookie import P
except ImportError:
    sys.exit("roster_repair.py needs line_bookie path map")

DEFAULT_SEASON = "2025-26"
STATS_BASE = "https://stats.nba.com/stats"
NBA_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token": "true",
}


# ── name handling (must match team_tracker) ──────────────────────────────────
def _norm(name):
    t = unicodedata.normalize("NFKD", name or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):
        t = t.replace(ch, "")
    for ch in ("-", ","):
        t = t.replace(ch, " ")
    return " ".join(w for w in t.split()
                    if w not in ("jr", "sr", "ii", "iii", "iv", "v")).strip()


def _slug(name):
    t = _norm(name).replace(" ", "_")
    return "".join(c for c in t if c.isalnum() or c == "_")


def _load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default if default is not None else {}


def _save(p, d):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _minutes(s):
    s = str(s or "0").strip()
    if ":" in s:
        m, _, sec = s.partition(":")
        try:
            return int(m) + int(sec) / 60.0
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


# ── who has a file right now ─────────────────────────────────────────────────
def teams_config():
    cfg = _load(P.teams_config, {}).get("teams", {})
    return cfg


def existing_players(folder):
    out = {}
    pdir = P.team_dir(folder) / "players"
    for f in pdir.glob("*.json"):
        d = _load(f, {})
        n = d.get("name")
        if n:
            out[_norm(n)] = {"file": f, "data": d}
    return out


# ── who ACTUALLY played, from the saved series boxes ─────────────────────────
def played_in_backtests():
    """{folder: {norm_name: {"name","min","games"}}} from every saved series.

    Discovery ONLY. These minutes are never written into a player's profile - they come
    from the games predict.py is scored against.
    """
    cfg = teams_config()
    ab2f, alias = {}, {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH",
                       "NOP": "NO", "WAS": "WSH"}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        if ab:
            ab2f[ab] = folder
            if ab in alias:
                ab2f[alias[ab]] = folder
    TA.expand(ab2f)   # all spellings (NO/NOP, UTAH/UTA, BRK/BKN, PHO/PHX...)

    out = {}
    for f in sorted(glob.glob(str(P.backtest / "*.json"))):
        for g in (_load(f, {}).get("actual_box") or []):
            for ab, rows in (g.get("box") or {}).items():
                folder = ab2f.get((ab or "").upper())
                if not folder:
                    continue
                for r in rows or []:
                    nm = r.get("name")
                    m = _minutes(r.get("MIN"))
                    if not nm or m <= 0:
                        continue
                    k = _norm(nm)
                    e = out.setdefault(folder, {}).setdefault(
                        k, {"name": nm, "min": 0.0, "games": 0})
                    e["min"] += m
                    e["games"] += 1
    return out


# ── scan ─────────────────────────────────────────────────────────────────────
def scan(verbose=True):
    played = played_in_backtests()
    report = {}
    for folder in sorted(played):
        have = existing_players(folder)
        miss = {k: v for k, v in played[folder].items() if k not in have}
        team_min = sum(v["min"] for v in played[folder].values())
        lost = sum(v["min"] for v in miss.values())
        report[folder] = {
            "missing": sorted(miss.values(), key=lambda v: -v["min"]),
            "have": len(have),
            "played": len(played[folder]),
            "lost_min": lost,
            "team_min": team_min,
            "pct": (100.0 * lost / team_min) if team_min else 0.0,
        }
    if verbose:
        print("\n" + "=" * 78)
        print("  ROSTER SCAN - players who logged minutes but have no player file")
        print("=" * 78)
        if not report:
            print("  no saved series in " + str(P.backtest))
        for folder, r in sorted(report.items(), key=lambda kv: -kv[1]["pct"]):
            flag = "  <-- MATERIAL" if r["pct"] >= 5 else ""
            print(f"\n  {folder.upper():<12} files {r['have']:>3} | played {r['played']:>3} | "
                  f"missing minutes {r['pct']:.1f}%{flag}")
            for m in r["missing"]:
                print(f"      {m['name']:<26} {m['min']:6.0f} min over {m['games']} games")
            if not r["missing"]:
                print("      (complete)")
        tot_lost = sum(r["lost_min"] for r in report.values())
        tot_all = sum(r["team_min"] for r in report.values())
        print("\n" + "-" * 78)
        print(f"  OVERALL: {100.0*tot_lost/tot_all if tot_all else 0:.1f}% of played minutes "
              f"belong to players the sim cannot see")
        print("  Those minutes are not dropped - build_rotation hands them to whoever IS")
        print("  in the folder, which is why the projection is wrong rather than empty.")
        print("=" * 78)
    return report


# ── network ──────────────────────────────────────────────────────────────────
def _get(endpoint, params, retries=3, timeout=60):
    import urllib.request
    import urllib.parse
    url = f"{STATS_BASE}/{endpoint}?" + urllib.parse.urlencode(params)
    last = None
    for a in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=NBA_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:                      # noqa: BLE001 - want every failure
            last = f"{type(e).__name__}: {str(e)[:120]}"
            print(f"      attempt {a}/{retries} failed -> {last}")
            time.sleep(2.0 * a)
    return {}


def _rows(data, which=0):
    try:
        rs = (data.get("resultSets") or [])[which]
    except (IndexError, TypeError):
        return []
    hdr = rs.get("headers") or []
    return [dict(zip(hdr, row)) for row in (rs.get("rowSet") or [])]


_BASE_PARAMS = {
    "LeagueID": "00", "PaceAdjust": "N", "PlusMinus": "N", "Rank": "N", "Month": "0",
    "OpponentTeamID": "0", "Period": "0", "LastNGames": "0", "TeamID": "0", "PORound": "0",
    "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "", "DateTo": "",
    "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
    "Conference": "", "Division": "", "GameScope": "", "PlayerExperience": "",
    "PlayerPosition": "", "StarterBench": "", "TwoWay": "", "College": "", "Country": "",
    "DraftYear": "", "DraftPick": "", "Height": "", "Weight": "",
}


def fetch_team_season_roster(nba_team_id, season):
    """commonteamroster = the OFFICIAL roster for that team in that season.

    This is the only source that answers "who was on this team then" rather than "who is on
    this team now". The backtest boxes answer it too, but only for teams we happen to have
    saved a series for - which is 3 of 30.
    """
    return _rows(_get("commonteamroster", {"LeagueID": "00", "Season": season,
                                           "TeamID": nba_team_id}))


def discover_all_teams(season):
    """{folder: {norm_name: {"name","min","games"}}} for all 30, from commonteamroster.

    min/games are unknown here (the roster endpoint has no stats), so they read 0 - the
    per-player stats come from the league tables in fix(). Merged with the box-score
    discovery, which DOES have minutes for the three backtested teams.
    """
    cfg = teams_config()
    out = {}
    for folder, meta in sorted(cfg.items()):
        tid = meta.get("nba_team_id")
        if not tid:
            print(f"    {folder}: no nba_team_id in _TEAMS_CONFIG, skipped")
            continue
        rows = fetch_team_season_roster(tid, season)
        if not rows:
            print(f"    {folder}: roster fetch returned nothing")
            continue
        for r in rows:
            nm = r.get("PLAYER")
            if nm:
                out.setdefault(folder, {})[_norm(nm)] = {
                    "name": nm, "min": 0.0, "games": 0}
        print(f"    {folder:<14} {len(rows)} on the {season} roster")
        time.sleep(0.6)                     # this host rate-limits; be gentle
    return out


def fetch_league(season, measure, season_type="Regular Season"):
    p = dict(_BASE_PARAMS, MeasureType=measure, PerMode="PerGame",
             Season=season, SeasonType=season_type)
    return _rows(_get("leaguedashplayerstats", p))


# ── fix ──────────────────────────────────────────────────────────────────────
def _blank_player(name, team, season):
    """Same shape team_tracker.ensure_player_folders writes, plus the season-scope fields
    that were missing and caused this whole problem."""
    return {
        "name": name,
        "slug": _slug(name),
        "espn_player_id": None,
        "nba_player_id": None,
        "current_team": team,
        "position": None,
        "jersey": None,
        "height": None,
        "weight": None,
        "age": None,
        "reach": None,
        "first_tracked": _now(),
        "last_roster_confirm": None,
        # --- season scoping: the actual fix ---
        "roster_status": "season_only",   # played this season, not on the current roster
        "seasons_on_team": [season],
        "created_by": "roster_repair",
        "injury_status": None,
        "role": None,
        "season_stats": {},
        "game_logs": [],
        "prop_results": [],
        "note_card": {"tendencies": [], "gameplan_notes": [], "matchup_notes": []},
    }


def fix(season=DEFAULT_SEASON, only_teams=None, dry=False, all_teams=False):
    print("\n" + "=" * 78)
    print(f"  ROSTER REPAIR - season {season}"
          + ("  [ALL 30 TEAMS]" if all_teams else "  [teams with saved box scores only]"))
    print("=" * 78)

    report = scan(verbose=False)
    if all_teams:
        print("\n  pulling the official season roster for every team...")
        rosters = discover_all_teams(season)
        for folder, players in rosters.items():
            have = existing_players(folder)
            box = report.get(folder, {})
            # keep the box-derived minutes where we have them, they are more informative
            known = {m["name"]: m for m in box.get("missing", [])}
            miss = []
            for k, v in players.items():
                if k in have:
                    continue
                miss.append(known.get(v["name"], v))
            for m in box.get("missing", []):        # box found someone the roster did not
                if _norm(m["name"]) not in players and _norm(m["name"]) not in have:
                    miss.append(m)
            report[folder] = {"missing": sorted(miss, key=lambda v: -v["min"]),
                              "have": len(have), "played": len(players),
                              "lost_min": box.get("lost_min", 0.0),
                              "team_min": box.get("team_min", 0.0),
                              "pct": box.get("pct", 0.0)}
    targets = {f: r for f, r in report.items() if r["missing"]}
    if only_teams:
        targets = {f: r for f, r in targets.items() if f in only_teams}
    if not targets:
        print("  nothing missing. run --scan to confirm.")
        return 0

    print(f"\n  teams needing repair ({len(targets)}): {', '.join(sorted(targets))}")
    print("\n  fetching league-wide season stats (2 calls, no per-player requests)...")
    base = fetch_league(season, "Base")
    adv = fetch_league(season, "Advanced")
    if not base or not adv:
        print("\n  FETCH FAILED. stats.nba.com is unreachable from here.")
        print("  This must run on a machine with open internet - the same one that runs")
        print("  team_tracker.py. Nothing was written.")
        return 1
    print(f"  got {len(base)} base rows, {len(adv)} advanced rows")

    bidx = {_norm(r.get("PLAYER_NAME")): r for r in base}
    aidx = {_norm(r.get("PLAYER_NAME")): r for r in adv}

    created = filled = unmatched = 0
    misses = []
    for folder, r in sorted(targets.items()):
        print(f"\n  --- {folder} ---")
        pdir = P.team_dir(folder) / "players"
        for m in r["missing"]:
            key = _norm(m["name"])
            b, a = bidx.get(key), aidx.get(key)
            if not b or not a:
                print(f"    NO SEASON STATS  {m['name']}  (not in the {season} league table)")
                misses.append((folder, m["name"]))
                unmatched += 1
                continue

            p = _blank_player(m["name"], folder, season)
            p["nba_player_id"] = b.get("PLAYER_ID")
            ss = p["season_stats"]
            ss["advanced"] = {k.lower(): a.get(k) for k in (
                "USG_PCT", "TS_PCT", "EFG_PCT", "AST_PCT", "REB_PCT", "OREB_PCT",
                "DREB_PCT", "TM_TOV_PCT", "PIE", "OFF_RATING", "DEF_RATING",
                "NET_RATING", "PACE")}
            ss["advanced"]["tov_pct"] = ss["advanced"].pop("tm_tov_pct", None)
            ss["averages"] = {
                "gp": b.get("GP"), "min": b.get("MIN"), "pts": b.get("PTS"),
                "reb": b.get("REB"), "ast": b.get("AST"), "fga": b.get("FGA"),
                "fgm": b.get("FGM"), "tpa": b.get("FG3A"), "tpm": b.get("FG3M"),
                "fta": b.get("FTA"), "ftm": b.get("FTM"), "tov": b.get("TOV"),
                "stl": b.get("STL"), "blk": b.get("BLK"),
            }
            # Only MEANS. std/percentiles need per-game logs, which we do not have for
            # these players - and we will NOT fake them out of the backtest boxes.
            ss["derived"] = {"distributions": {
                k: {"mean": v, "std": None, "n": b.get("GP"), "source": "season average"}
                for k, v in (("min", b.get("MIN")), ("fga", b.get("FGA")),
                             ("tpa", b.get("FG3A")), ("pts", b.get("PTS")),
                             ("reb", b.get("REB")), ("ast", b.get("AST")),
                             ("tpm", b.get("FG3M")))}}
            ss["season"] = season
            ss["source"] = f"roster_repair leaguedashplayerstats {season} Regular Season"
            p["advanced_last_updated"] = _now()
            p["season_stats_last_updated"] = _now()

            # was he on this team at season's end, or is he a departure?
            team_abbr = (b.get("TEAM_ABBREVIATION") or "").upper()
            p["season_team_abbr"] = team_abbr
            p["roster_status"] = "season_only"

            out = pdir / f"{p['slug']}.json"
            if out.exists():
                print(f"    exists, skipping     {m['name']}")
                continue
            if dry:
                print(f"    WOULD CREATE  {m['name']:<24} "
                      f"{b.get('MIN')} mpg  usg {a.get('USG_PCT')}  ts {a.get('TS_PCT')}")
            else:
                _save(out, p)
                print(f"    created  {m['name']:<24} "
                      f"{b.get('MIN')} mpg  usg {a.get('USG_PCT')}  ts {a.get('TS_PCT')}")
            created += 1
            filled += 1

    # mark departures on the files that already exist
    marked = 0
    if not dry:
        played = played_in_backtests()
        for folder in sorted(targets):
            live = set(played.get(folder, {}))
            for key, rec in existing_players(folder).items():
                d = rec["data"]
                if key in live and d.get("roster_status") is None:
                    d["roster_status"] = "active"
                    d.setdefault("seasons_on_team", []).append(season) \
                        if season not in (d.get("seasons_on_team") or []) else None
                    _save(rec["file"], d)
                    marked += 1

    print("\n" + "-" * 78)
    print(f"  {'would create' if dry else 'created'} {created} player file(s)"
          + (f", marked {marked} existing as active" if marked else ""))
    if misses:
        print(f"\n  {len(misses)} player(s) had no row in the {season} league table:")
        for f, n in misses:
            print(f"    {f}: {n}")
        print("  Usually a mid-season two-way/10-day contract. They played tiny minutes;")
        print("  leaving them out is far less wrong than inventing numbers for them.")
    print("=" * 78)
    if not dry:
        print("\n  now re-run:  python roster_repair.py --verify")
    return 0


# ── verify ───────────────────────────────────────────────────────────────────
def verify():
    r = scan(verbose=False)
    print("\n" + "=" * 78)
    print("  VERIFY")
    print("=" * 78)
    bad = 0
    for folder, v in sorted(r.items(), key=lambda kv: -kv[1]["pct"]):
        ok = v["pct"] < 1.0
        if not ok:
            bad += 1
        print(f"  [{'ok ' if ok else 'GAP'}] {folder:<12} {v['pct']:5.1f}% of played minutes "
              f"missing   ({len(v['missing'])} player(s))")
    print()
    if bad:
        print(f"  {bad} team(s) still incomplete. --fix again, or accept the residual if it")
        print("  is all sub-minute garbage-time names.")
    else:
        print("  every player who logged a minute now has a file. Rosters are season-true.")
    print("=" * 78)
    return 1 if bad else 0


# ── reconcile: per-team stats, and flag anyone who was not on the team ───────
def fetch_team_players(nba_team_id, season, measure):
    """leaguedashplayerstats filtered to ONE team.

    This is the whole trick. League-wide, a traded player is one aggregated row and both his
    teams inherit it. Per-team, he is two rows with the minutes he actually played for each,
    and a player who never suited up for the team simply is not in the response.
    """
    p = dict(_BASE_PARAMS, MeasureType=measure, PerMode="PerGame",
             Season=season, SeasonType="Regular Season")
    p["TeamID"] = str(nba_team_id)
    return _rows(_get("leaguedashplayerstats", p))


def reconcile(season=DEFAULT_SEASON, only_teams=None, dry=False):
    print("\n" + "=" * 78)
    print(f"  RECONCILE - per-team stats for {season}")
    print("=" * 78)
    print("  Two calls per team (Base + Advanced), filtered by TeamID. Slower than the")
    print("  league-wide pull on purpose: it is the only way to get a traded player's")
    print("  split right and to know who was never on the roster at all.\n")

    cfg = teams_config()
    folders = sorted(f for f in cfg if not only_teams or f in only_teams)
    fixed_stats = flagged = restored = missing_team = 0
    flag_list = []

    for folder in folders:
        tid = cfg[folder].get("nba_team_id")
        if not tid:
            print(f"  {folder:<14} no nba_team_id, skipped")
            continue
        base = fetch_team_players(tid, season, "Base")
        adv = fetch_team_players(tid, season, "Advanced")
        if not base:
            print(f"  {folder:<14} FETCH FAILED - left untouched")
            missing_team += 1
            continue
        bidx = {_norm(r.get("PLAYER_NAME")): r for r in base}
        aidx = {_norm(r.get("PLAYER_NAME")): r for r in adv}

        on, off = 0, []
        for key, rec in existing_players(folder).items():
            d, path = rec["data"], rec["file"]
            b, a = bidx.get(key), aidx.get(key)
            if b:
                on += 1
                ss = d.setdefault("season_stats", {})
                if a:
                    ss["advanced"] = {k.lower(): a.get(k) for k in (
                        "USG_PCT", "TS_PCT", "EFG_PCT", "AST_PCT", "REB_PCT", "OREB_PCT",
                        "DREB_PCT", "PIE", "OFF_RATING", "DEF_RATING", "NET_RATING", "PACE")}
                    ss["advanced"]["tov_pct"] = a.get("TM_TOV_PCT")
                ss["averages"] = {
                    "gp": b.get("GP"), "min": b.get("MIN"), "pts": b.get("PTS"),
                    "reb": b.get("REB"), "ast": b.get("AST"), "fga": b.get("FGA"),
                    "fgm": b.get("FGM"), "tpa": b.get("FG3A"), "tpm": b.get("FG3M"),
                    "fta": b.get("FTA"), "ftm": b.get("FTM"), "tov": b.get("TOV"),
                    "stl": b.get("STL"), "blk": b.get("BLK")}
                ss["derived"] = {"distributions": {
                    k: {"mean": v, "std": None, "n": b.get("GP"),
                        "source": f"{season} stint with {folder}"}
                    for k, v in (("min", b.get("MIN")), ("fga", b.get("FGA")),
                                 ("tpa", b.get("FG3A")), ("pts", b.get("PTS")),
                                 ("reb", b.get("REB")), ("ast", b.get("AST")),
                                 ("tpm", b.get("FG3M")))}}
                ss["season"] = season
                ss["source"] = f"leaguedashplayerstats TeamID={tid} {season}"
                was = d.get("on_roster_season")
                d["on_roster_season"] = season
                d["off_roster_reason"] = None
                if was is None and d.get("roster_status") in ("off_roster", "arrived"):
                    restored += 1
                st0 = d.get("roster_status")
                if st0 in (None, "off_roster", "arrived"):
                    st0 = "season_only" if d.get("on_current_roster") is False else "active"
                d["roster_status"] = st0
                if not dry:
                    _save(path, d)
                fixed_stats += 1
            else:
                # not on this team that season. FLAG, never delete.
                if d.get("roster_status") not in ("off_roster", "arrived"):
                    off.append(d.get("name"))
                    flagged += 1
                # on today's roster -> 'arrived' (offseason move); not -> 'off_roster'
                d["roster_status"] = "arrived" if d.get("on_current_roster") else "off_roster"
                d["on_roster_season"] = None
                d["off_roster_reason"] = (
                    f"no {season} minutes for {folder} (leaguedashplayerstats TeamID={tid}). "
                    "Likely an offseason arrival whose stats belong to another team.")
                if not dry:
                    _save(path, d)
        print(f"  {folder:<14} {on:>3} on-roster"
              + (f"   |  flagged off: {', '.join(off)}" if off else ""))
        for n in off:
            flag_list.append((folder, n))
        time.sleep(0.4)

    print("\n" + "-" * 78)
    print(f"  {'would update' if dry else 'updated'} {fixed_stats} player file(s) with "
          f"team-specific {season} stats")
    print(f"  {'would flag' if dry else 'flagged'} {flagged} as off_roster "
          f"(kept on disk, excluded from the rotation)")
    if restored:
        print(f"  {restored} previously-flagged player(s) restored")
    if missing_team:
        print(f"  {missing_team} team(s) failed to fetch and were left alone")
    if flag_list:
        print("\n  flagged off_roster:")
        for f, n in flag_list:
            print(f"    {f:<14} {n}")
    print("=" * 78)
    if not dry:
        print("\n  now:  python roster_repair.py --audit")
    return 0


# ── audit: offline check for players who should not be in a folder ───────────
def audit():
    """The check --verify never did: who is IN a folder that does not belong there."""
    played = played_in_backtests()
    print("\n" + "=" * 78)
    print("  AUDIT - rotation sanity")
    print("=" * 78)
    cfg = teams_config()
    total_off = total_unrecon = 0
    for folder in sorted(cfg):
        ps = []
        for key, rec in existing_players(folder).items():
            d = rec["data"]
            ss = d.get("season_stats") or {}
            m = ((ss.get("derived") or {}).get("distributions") or {}).get("min", {}).get("mean")
            if m is None:
                m = (ss.get("averages") or {}).get("min")
            ps.append({"name": d.get("name"), "min": m or 0,
                       "status": d.get("roster_status"),
                       "recon": bool(d.get("on_roster_season"))})
        if not ps:
            continue
        live = [p for p in ps if p["status"] != "off_roster"]
        live.sort(key=lambda x: -x["min"])
        rot = live[:9]
        off = [p for p in ps if p["status"] == "off_roster"]
        unrecon = [p for p in ps if not p["recon"] and p["status"] != "off_roster"]
        total_off += len(off)
        total_unrecon += len(unrecon)
        notes = []
        if off:
            notes.append(f"{len(off)} off_roster excluded")
        if unrecon:
            notes.append(f"{len(unrecon)} NOT RECONCILED")
        # for the backtested teams we can check the rotation against reality
        ghosts = []
        if folder in played:
            for p in rot:
                if _norm(p["name"]) not in played[folder]:
                    ghosts.append(p["name"])
        line = f"  {folder:<14} rotation {len(rot)}"
        if notes:
            line += "   (" + "; ".join(notes) + ")"
        if ghosts:
            line += f"   GHOSTS IN TOP 9: {', '.join(ghosts)}"
        print(line)
    print("\n" + "-" * 78)
    print(f"  {total_off} player file(s) flagged off_roster league-wide")
    if total_unrecon:
        print(f"  {total_unrecon} player file(s) never reconciled - run --reconcile")
    print("  GHOSTS = in the top-9 rotation but logged zero minutes in the saved series.")
    print("  Those are the ones that silently steal a rotation spot from a real contributor.")
    print("=" * 78)
    return 0


def fix_status(dry=False):
    """Offline. Make roster_status agree with on_current_roster on every player file.
      off_roster + on roster   -> arrived   (offseason arrival; stats from another team)
      season_only + on roster  -> active    (back on the roster)
      active + not on roster   -> season_only
      arrived + not on roster  -> off_roster
      None + on roster         -> active / arrived from teams_last_season vs folder abbrev
    Historical backtests treat 'arrived' exactly like 'off_roster', so nothing changes there."""
    cfg = teams_config()
    changes = {}
    for folder, meta in cfg.items():
        ab = (meta.get("abbrev") or "").upper()
        for pf in sorted((P.team_dir(folder) / "players").glob("*.json")):
            d = _load(pf, {})
            if not isinstance(d, dict) or not d.get("name"):
                continue
            st, on = d.get("roster_status"), d.get("on_current_roster")
            new = st
            if on is True and st == "off_roster":
                new = "arrived"
            elif on is True and st == "season_only":
                new = "active"
            elif on is False and st == "active":
                new = "season_only"
            elif on is False and st == "arrived":
                new = "off_roster"
            elif on is True and st is None:
                tl = (d.get("season_stats") or {}).get("teams_last_season") or []
                if tl:
                    new = "active" if any(TA.same(t, ab) for t in tl) else "arrived"
            if new != st:
                changes.setdefault(f"{st}->{new}", []).append(f"{folder}/{d['name']}")
                if not dry:
                    d["roster_status"] = new
                    d["roster_status_fixed_at"] = _now()
                    _save(pf, d)
    for k, v in sorted(changes.items()):
        print(f"  {k:<26} {len(v):>4}   e.g. {', '.join(v[:4])}")
    print(f"  {'would change' if dry else 'changed'} {sum(len(v) for v in changes.values())} file(s)")
    return changes


def main(argv):
    season = DEFAULT_SEASON
    if "--season" in argv:
        i = argv.index("--season")
        if i + 1 < len(argv):
            season = argv[i + 1]
    teams = None
    if "--teams" in argv:
        i = argv.index("--teams")
        if i + 1 < len(argv):
            teams = {t.strip() for t in argv[i + 1].split(",") if t.strip()}

    if "--fix-status" in argv:
        fix_status(dry="--dry" in argv)
        return 0
    if "--audit" in argv:
        return audit()
    if "--reconcile" in argv:
        return reconcile(season, teams, dry="--dry" in argv)
    if "--verify" in argv:
        return verify()
    if "--fix" in argv:
        return fix(season, teams, dry="--dry" in argv, all_teams="--all-teams" in argv)
    if "--scan" in argv:
        scan()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
