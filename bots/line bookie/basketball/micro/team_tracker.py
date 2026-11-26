#!/usr/bin/env python3
"""
team_tracker.py — Kalshi team-specialization data spine (Stage 1)

The philosophy: don't bet on all of basketball. Know a few teams COLD. This bot
builds and maintains a living knowledge base per tracked team — rosters, player
folders, matchup history — that the simulator will later read to beat Kalshi's prices.

STAGE 1 (this file): the data spine.
  - Load the team registry (_TEAMS_CONFIG.json)
  - Pull each team's roster from ESPN
  - Write team.json (registry + roster list) and a players/<name>.json per player
  - Player-keyed folders (folder follows the human, so trades just move the folder)

Later stages add: player stat backfill, matchup splits, roster re-sync, news,
the matchup packet, and the simulator. This stage just proves we can populate the
tree from real data.

Run:
  python team_tracker.py --once warriors      # one team, one pass (includes stat backfill)
  python team_tracker.py --once all           # all active teams, one pass (includes stat backfill)
  python team_tracker.py --status all         # light pass: roster, injuries, status news, schedule dates/postponements
  python team_tracker.py                      # loop: status every 5 min, stat backfill on the 6h cadence

Clone-by-config: to track a new team, add it to _TEAMS_CONFIG.json. Same code runs.
Data tree lives under <Kalshi root>/sports/basketball/<team>/, the same root jengine
resolves through kalshi_paths. This file lives in bots/. Do not mkdir bots/kalshi.
"""

import os
import re
import sys
import json
import math
import time
import asyncio
import statistics
import unicodedata
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone, timedelta

try:
    import httpx
except ImportError:
    print("httpx required: pip install httpx")
    sys.exit(1)

# ── Paths ────────────────────────────────────────────────────────────────────
# Same root jengine uses (kalshi_paths). The old `_BASE / "kalshi"` path does not
# exist — Windows used to hide that — and mkdir-ing it would create the wrong tree.
_BASE = Path(os.path.dirname(os.path.abspath(__file__)))
try:
    from line_bookie import P as _P
    KALSHI_DIR = _P.bb_data         # basketball\data
    BASKETBALL_DIR = _P.sports_basketball
    TEAMS_CONFIG_FILE = _P.teams_config
    DIAG_DIR = _P.bb_diag
    BOTS_ENV = _P.env_file
except ImportError:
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
    DIAG_DIR = _ROOT / "basketball" / "diag"
    BOTS_ENV = _ROOT.parent / ".env"
    TEAMS_CONFIG_FILE = BASKETBALL_DIR / "_TEAMS_CONFIG.json"

# ── Sources ──────────────────────────────────────────────────────────────────
ESPN_BASE = "https://site.api.espn.com/apis/site/v2/sports"
# ESPN NBA roster path: basketball/nba/teams/<espn_team_id>/roster

# The site API (above) exposes rosters but NOT coaches — that was the empty-head-coach
# bug. The head coach lives ONLY in the core API, as a two-step lookup:
#   seasons/{yr}/teams/{id}/coaches -> {items:[{$ref}]}  then fetch the $ref for the record
#   (firstName/lastName/experience; NO displayName). Verified against live ESPN 2026 = Kerr.
ESPN_CORE_BASE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"

# Player game logs + season stats live on yet another host (the common/v3 web API), NOT
# the site API used for rosters. Verified against live ESPN (Curry 3975).
ESPN_WEB_BASE = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"

# Stage 2: pull last-season game logs + averages into each player folder. On by default;
# set TEAM_TRACKER_STATS=0 (or pass --no-stats) to run a roster/coach sync without the
# heavier per-player stat pulls.
STATS_BACKFILL_ENABLED = os.getenv("TEAM_TRACKER_STATS", "1") not in ("0", "false", "False", "no")

# Pass 2: official NBA Synergy play-type tendencies (the "2K layer") from stats.nba.com.
# Same headers kalshi_bot already uses. stats.nba.com blocks datacenter IPs, is header-strict,
# and is SLOW/flaky — so the fetcher uses long timeouts + retry/backoff + gentle pacing and
# tolerates partial failure (self-heals on the next loop). Run via `--synergy`.
STATS_NBA_BASE = "https://stats.nba.com/stats"
NBA_HEADERS = {
    "User-Agent":         "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept":             "application/json",
    "Accept-Language":    "en-US,en;q=0.9",
    "Referer":            "https://www.nba.com/",
    "Origin":             "https://www.nba.com",
    "x-nba-stats-origin": "stats",
    "x-nba-stats-token":  "true",
}
# The 11 offensive Synergy play types (confirmed live). One league-wide call each.
SYNERGY_OFFENSIVE_TYPES = [
    "Transition", "Isolation", "PRBallHandler", "PRRollman", "Postup", "Spotup",
    "Handoff", "Cut", "OffScreen", "OffRebound", "Misc",
]
# Defensive grouping is tracked for the on-ball/guarding play types (no Transition/Cut/
# OffRebound/Misc defense at player level). Any that return empty are tolerated.
SYNERGY_DEFENSIVE_TYPES = [
    "Isolation", "PRBallHandler", "PRRollman", "Postup", "Spotup", "Handoff", "OffScreen",
]

REFRESH_INTERVAL_S = int(os.getenv("TEAM_TRACKER_INTERVAL_S", str(6 * 3600)))  # 6h default

# Light status pass: roster membership, injuries, status-changing news, and
# schedule date/postponement refresh for games already stored. Floor is 5
# minutes. Do not poll faster than that. The heavy stat backfill stays on
# REFRESH_INTERVAL_S and is not part of --status. The light pass does not
# create games that are not already on the team file.
_STATUS_FLOOR_S = 5 * 60


def _status_interval_s() -> int:
    raw = os.getenv("TEAM_TRACKER_STATUS_INTERVAL_S", str(_STATUS_FLOOR_S))
    try:
        val = int(raw)
    except (TypeError, ValueError):
        val = _STATUS_FLOOR_S
    return _STATUS_FLOOR_S if val < _STATUS_FLOOR_S else val


STATUS_INTERVAL_S = _status_interval_s()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(msg: str, team: str = ""):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tag = f"[{team}] " if team else ""
    print(f"[{stamp}] [team_tracker] {tag}{msg}", flush=True)


def _save_json(path: Path, data: dict):
    """Atomic write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_json(path: Path, default=None):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        _log(f"load err {path.name}: {e}")
    return default if default is not None else {}


def _player_slug(name: str) -> str:
    """Turn a player name into a stable file slug. 'Stephen Curry' -> 'stephen_curry'.
    Player-keyed so the folder follows the human across trades."""
    return (
        name.lower()
        .replace(".", "")
        .replace("'", "")
        .replace("-", "_")
        .replace(" ", "_")
        .strip("_")
    )


# ── Config ───────────────────────────────────────────────────────────────────
def load_teams_config() -> dict:
    cfg = _load_json(TEAMS_CONFIG_FILE, default={})
    teams = cfg.get("teams", {})
    if not teams:
        _log(f"WARNING: no teams in {TEAMS_CONFIG_FILE} — nothing to track")
    return teams


# ── ESPN ─────────────────────────────────────────────────────────────────────
async def espn_get(path: str) -> dict:
    """Reuses the same pattern kalshi_bot uses. Returns {} on any failure."""
    url = f"{ESPN_BASE}/{path}"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url)
            if r.status_code == 200:
                return r.json()
            _log(f"espn non-200 ({r.status_code}) for {path}")
    except Exception as e:
        _log(f"espn err {path}: {e}")
    return {}


async def espn_core_get(url: str) -> dict:
    """GET an absolute ESPN core API URL. The coaches endpoints return $ref links that are
    absolute (and emitted as http://), so this upgrades http->https and fetches directly.
    Returns {} on any failure — same fail-quiet contract as espn_get."""
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    # The core API 403s the default httpx UA — send a browser UA (the site API doesn't need it).
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url, headers=headers)
            if r.status_code == 200:
                return r.json()
            _log(f"espn core non-200 ({r.status_code}) for {url}")
    except Exception as e:
        _log(f"espn core err {url}: {e}")
    return {}


async def espn_web_get(path: str) -> dict:
    """GET the ESPN common/v3 web API (athlete gamelog + season stats live here — a
    different host than the site API used for rosters). Browser UA for safety. Returns {}
    on any failure — same fail-quiet contract as the other ESPN helpers."""
    url = f"{ESPN_WEB_BASE}/{path}"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url, headers=headers)
            if r.status_code == 200:
                return r.json()
            _log(f"espn web non-200 ({r.status_code}) for {path}")
    except Exception as e:
        _log(f"espn web err {path}: {e}")
    return {}


def _team_ref_matches(team_ref: str, espn_team_id: str) -> bool:
    """True if an ESPN team $ref points at exactly espn_team_id. Boundary-aware: a plain
    substring check would match /teams/9 inside /teams/99 (or 90, 91...) and wave through
    the wrong coach. The id in a ref is always followed by '?' , '/' or end-of-string."""
    marker = f"/teams/{espn_team_id}"
    idx = team_ref.find(marker)
    if idx == -1:
        return False
    tail = team_ref[idx + len(marker):]
    return tail == "" or tail[0] in "?/"


def _espn_season_candidates() -> list:
    """NBA seasons are labeled by the year they END (2025-26 -> 2026). In the offseason the
    upcoming season may not be populated with coaches yet, so try the most likely year
    first, then its neighbors. Order: current-guess, next, previous."""
    now = datetime.now(timezone.utc)
    primary = now.year + 1 if now.month >= 10 else now.year
    seen, out = set(), []
    for y in (primary, primary + 1, primary - 1):
        if y not in seen:
            seen.add(y)
            out.append(y)
    return out


async def resolve_espn_team_id(abbrev: str) -> str:
    """Resolve an ESPN team ID from the live teams list by abbreviation, rather than
    trusting a hardcoded ID (which can be wrong — the whole reason this exists). Returns
    the ID as a string, or '' if not found. ESPN teams endpoint:
    basketball/nba/teams -> { sports:[{leagues:[{teams:[{team:{id,abbreviation,...}}]}]}] }"""
    data = await espn_get("basketball/nba/teams")
    if not data:
        return ""
    try:
        leagues = (data.get("sports") or [{}])[0].get("leagues") or [{}]
        teams = leagues[0].get("teams") or []
        want = abbrev.strip().upper()
        for entry in teams:
            team = entry.get("team") or {}
            ab = (team.get("abbreviation") or "").upper()
            if ab == want:
                return str(team.get("id", ""))
        # some abbrevs differ (GS vs GSW, NY vs NYK, SA vs SAS) — try a looser match
        for entry in teams:
            team = entry.get("team") or {}
            ab = (team.get("abbreviation") or "").upper()
            if ab and (ab.startswith(want[:2]) or want.startswith(ab[:2])):
                return str(team.get("id", ""))
    except Exception as e:
        _log(f"resolve_espn_team_id err: {e}")
    return ""


async def fetch_team_roster(espn_team_id: str, verify_name_contains: str = "") -> tuple:
    """Pull a team's active roster from ESPN. Returns (players, team_name_seen).
    team_name_seen lets the caller verify the roster actually belongs to the team it
    asked for — catching a wrong ID before we write another team's roster into the
    wrong folder (the Charlotte-in-Timberwolves bug)."""
    data = await espn_get(f"basketball/nba/teams/{espn_team_id}/roster")
    if not data:
        return [], ""

    # the roster response echoes the team it belongs to — grab its name for verification
    team_name_seen = ""
    tinfo = data.get("team") or {}
    if isinstance(tinfo, dict):
        team_name_seen = tinfo.get("displayName") or tinfo.get("name") or ""

    athletes = data.get("athletes", [])
    players = []

    def _extract(a: dict):
        pos = a.get("position") or {}
        return {
            "espn_player_id": str(a.get("id", "")),
            "name": a.get("fullName") or a.get("displayName") or "",
            "display_name": a.get("displayName") or a.get("fullName") or "",
            "position": pos.get("abbreviation") or pos.get("name") or "",
            "jersey": a.get("jersey", ""),
            "age": a.get("age"),
            "height": a.get("displayHeight") or a.get("height"),
            "weight": a.get("displayWeight") or a.get("weight"),
            "status": (a.get("status") or {}).get("type") if isinstance(a.get("status"), dict) else a.get("status"),
        }

    for entry in athletes:
        if isinstance(entry, dict) and "items" in entry:
            for a in entry.get("items", []):
                if isinstance(a, dict) and (a.get("fullName") or a.get("displayName")):
                    players.append(_extract(a))
        elif isinstance(entry, dict) and (entry.get("fullName") or entry.get("displayName")):
            players.append(_extract(entry))

    return players, team_name_seen


# ── Folder population ────────────────────────────────────────────────────────
def team_dir(folder: str) -> Path:
    return BASKETBALL_DIR / folder


def write_team_registry(team_key: str, meta: dict, roster: list):
    """Write/refresh team.json — the team's registry. Roster is stored as a list of
    {name, slug, position, jersey, espn_player_id} so we always know who's on the
    team and which player file belongs to whom."""
    tdir = team_dir(meta["folder"])
    tdir.mkdir(parents=True, exist_ok=True)
    team_file = tdir / "team.json"

    existing = _load_json(team_file, default={})

    roster_list = [
        {
            "name": p["name"],
            "slug": _player_slug(p["name"]),
            "position": p["position"],
            "jersey": p["jersey"],
            "espn_player_id": p["espn_player_id"],
            "height": p.get("height"),   # already fetched by _extract — now kept
            "weight": p.get("weight"),
            "age": p.get("age"),
        }
        for p in roster if p.get("name")
    ]

    registry = {
        "team_key": team_key,
        "display_name": meta["display_name"],
        "abbrev": meta["abbrev"],
        "espn_team_id": meta["espn_team_id"],
        "nba_team_id": meta.get("nba_team_id"),
        "roster": roster_list,
        "roster_size": len(roster_list),
        "roster_last_synced": _now_iso(),
        # preserve anything already accumulated (news, gameplans, matchup_results)
        "news": existing.get("news", []),
        "gameplans": existing.get("gameplans", []),
        "matchup_results": existing.get("matchup_results", []),
    }
    _save_json(team_file, registry)
    return roster_list


def ensure_player_folders(meta: dict, roster_list: list) -> tuple:
    """Create a players/<slug>.json for each rostered player if it doesn't exist.
    Player-keyed: the file follows the human. On a trade the same file just moves
    to the new team's folder (handled in a later stage's sync). Returns (created, existing)."""
    pdir = team_dir(meta["folder"]) / "players"
    pdir.mkdir(parents=True, exist_ok=True)

    created, existing_count = [], 0
    for p in roster_list:
        pfile = pdir / f"{p['slug']}.json"
        if pfile.exists():
            # refresh the roster-derived fields, keep accumulated data
            pdata = _load_json(pfile, default={})
            pdata["current_team"] = meta["folder"]
            pdata["position"] = p["position"]
            pdata["jersey"] = p["jersey"]
            pdata["espn_player_id"] = p["espn_player_id"]
            pdata["height"] = p.get("height")
            pdata["weight"] = p.get("weight")
            pdata["age"] = p.get("age")
            pdata.setdefault("reach", None)   # wingspan — needs combine source, stub for audit
            pdata["last_roster_confirm"] = _now_iso()
            _save_json(pfile, pdata)
            existing_count += 1
        else:
            # fresh player folder — the schema everything downstream reads/writes
            pdata = {
                "name": p["name"],
                "slug": p["slug"],
                "espn_player_id": p["espn_player_id"],
                "current_team": meta["folder"],
                "position": p["position"],
                "jersey": p["jersey"],
                "height": p.get("height"),
                "weight": p.get("weight"),
                "age": p.get("age"),
                "reach": None,                  # wingspan — needs combine source (not in ESPN)
                "first_tracked": _now_iso(),
                "last_roster_confirm": _now_iso(),
                # --- filled by later stages ---
                "injury_status": None,          # active / out / questionable (Brave/ESPN)
                "role": None,                   # starter / rotation / bench (usage-derived)
                "season_stats": {},             # last-season floor, then live accumulates
                "game_logs": [],                # per-game lines
                "prop_results": [],             # how props on this player have resolved
                "note_card": {                  # the qualitative film-room layer
                    "tendencies": [],
                    "gameplan_notes": [],
                    "matchup_notes": [],
                },
            }
            _save_json(pfile, pdata)
            created.append(p["slug"])
    return created, existing_count


# ── Player stats backfill (Stage 2) ──────────────────────────────────────────
# ESPN game-log floor: per-player last-season game lines (the DISTRIBUTION props are
# priced on) + season averages (the prior/floor). Verified against real ESPN JSON
# (Curry 3975): the Regular Season games are SPLIT across month buckets inside the
# "Regular Season" seasonType, so we concat events across ALL its categories — reading
# only categories[0] would silently truncate to one month. Integrity check: the game
# count must equal the season-averages GP.

# Map gamelog stat columns by NAME (not position) so an ESPN column reorder can't scramble
# the data. Made-attempted combos get split into two fields.
_GL_COMBOS = {
    "fieldGoalsMade-fieldGoalsAttempted":                     ("fgm", "fga"),
    "threePointFieldGoalsMade-threePointFieldGoalsAttempted": ("tpm", "tpa"),
    "freeThrowsMade-freeThrowsAttempted":                     ("ftm", "fta"),
}
_GL_SINGLES = {
    "minutes": "min", "fieldGoalPct": "fg_pct", "threePointPct": "tp_pct",
    "freeThrowPct": "ft_pct", "totalRebounds": "reb", "assists": "ast",
    "blocks": "blk", "steals": "stl", "fouls": "pf", "turnovers": "tov", "points": "pts",
}
# Season-averages columns (from the /stats endpoint 'averages' category labels).
_AVG_LABEL_MAP = {
    "GP": "gp", "GS": "gs", "MIN": "min", "FG%": "fg_pct", "3P%": "tp_pct",
    "FT%": "ft_pct", "OR": "oreb", "DR": "dreb", "REB": "reb", "AST": "ast",
    "BLK": "blk", "STL": "stl", "PF": "pf", "TO": "tov", "PTS": "pts",
}
_AVG_COMBO_LABEL = {"FG": ("fgm", "fga"), "3PT": ("tpm", "tpa"), "FT": ("ftm", "fta")}


def _num(s):
    """Parse an ESPN stat cell to a number. '' / '--' / '-' -> None. '36' -> 36, '25.0' -> 25.0."""
    if s is None:
        return None
    t = str(s).strip()
    if t in ("", "--", "-"):
        return None
    try:
        f = float(t)
        return int(f) if f.is_integer() else f
    except ValueError:
        return None


def _split_made_att(cell):
    """'4-16' -> (4, 16). '' / '--' -> (None, None)."""
    if not cell or "-" not in str(cell):
        return None, None
    a, _, b = str(cell).partition("-")
    return _num(a), _num(b)


def _map_game_stats(names: list, stats: list) -> dict:
    """Zip gamelog names+stats into our clean per-game schema, splitting made-attempted combos."""
    out = {}
    for nm, val in zip(names, stats):
        if nm in _GL_COMBOS:
            mk, ak = _GL_COMBOS[nm]
            out[mk], out[ak] = _split_made_att(val)
        elif nm in _GL_SINGLES:
            out[_GL_SINGLES[nm]] = _num(val)
    return out


def _stat_dist(vals: list) -> dict:
    """Distribution of a per-game stat: mean/std/min/max + quartiles. This is what prop
    pricing needs — the SHAPE, not just the average (P(over 25.5) depends on variance)."""
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    n = len(vals)
    d = {"mean": round(statistics.mean(vals), 2), "n": n,
         "min": min(vals), "max": max(vals)}
    if n >= 2:
        d["std"] = round(statistics.pstdev(vals), 2)
    if n >= 4:
        try:
            q = statistics.quantiles(vals, n=4)   # p25, p50 (median), p75
            d["p25"], d["p50"], d["p75"] = round(q[0], 1), round(q[1], 1), round(q[2], 1)
        except statistics.StatisticsError:
            pass
    return d


def _derived_metrics(games: list) -> dict:
    """Compute the cheap-but-high-value derived block from a player's game logs: per-stat
    DISTRIBUTIONS (for prop pricing), free-throw rate, assist-to-turnover ratio, and
    home/road splits. All from data already in the folder — no external call."""
    played = [g for g in games if g.get("min") is not None]
    if not played:
        return {}

    def col(k):
        return [g.get(k) for g in played if isinstance(g.get(k), (int, float))]

    distributions = {k: _stat_dist(col(k)) for k in
                     ("pts", "reb", "ast", "tpm", "stl", "blk", "min", "fga", "tpa")}
    fga, fta = sum(col("fga")), sum(col("fta"))
    ast, tov = sum(col("ast")), sum(col("tov"))

    def split(gs):
        if not gs:
            return None
        out = {k: round(sum(x.get(k) or 0 for x in gs) / len(gs), 1)
               for k in ("pts", "reb", "ast", "tpm", "min")}
        out["gp"] = len(gs)
        return out

    return {
        "distributions": distributions,
        "ft_rate":        round(fta / fga, 3) if fga else None,   # free-throw rate (FTA/FGA)
        "ast_to_ratio":   round(ast / tov, 2) if tov else None,
        "home_split":     split([g for g in played if g.get("home_away") == "home"]),
        "road_split":     split([g for g in played if g.get("home_away") == "away"]),
    }


def _avg_from_games(games: list) -> dict:
    """Compute the season floor from the COMPLETE game log (the source of truth) rather than
    ESPN's averages row — which is per-team and comes back partial for multi-team players.
    Counting stats are summed / GP; shooting pcts are computed from summed makes/attempts
    (the correct way — never a mean of per-game percentages)."""
    played = [g for g in games if g.get("min") is not None]
    gp = len(played)
    if gp == 0:
        return {"gp": 0}

    def _s(k):
        return sum(g.get(k) or 0 for g in played)

    def _per(k):
        return round(_s(k) / gp, 1)

    fgm, fga = _s("fgm"), _s("fga")
    tpm, tpa = _s("tpm"), _s("tpa")
    ftm, fta = _s("ftm"), _s("fta")
    return {
        "gp":  gp,
        "min": _per("min"), "pts": _per("pts"), "reb": _per("reb"), "ast": _per("ast"),
        "stl": _per("stl"), "blk": _per("blk"), "tov": _per("tov"), "pf": _per("pf"),
        "fgm": round(fgm / gp, 1), "fga": round(fga / gp, 1),
        "fg_pct": round(100 * fgm / fga, 1) if fga else None,
        "tpm": round(tpm / gp, 1), "tpa": round(tpa / gp, 1),
        "tp_pct": round(100 * tpm / tpa, 1) if tpa else None,
        "ftm": round(ftm / gp, 1), "fta": round(fta / gp, 1),
        "ft_pct": round(100 * ftm / fta, 1) if fta else None,
    }


def _derive_role(avgs: dict, gs=None, gp=None) -> str:
    """Role from last-season usage. Games-started takes priority (a guy who started a
    majority is a starter even at modest minutes — Draymond/Horford at ~27/21 mpg),
    then fall back to a minutes ladder. None if no minutes."""
    m = (avgs or {}).get("min")
    if not isinstance(m, (int, float)):
        return None
    try:
        if gs is not None and gp and float(gp) > 0 and float(gs) / float(gp) >= 0.5:
            return "starter"
    except (TypeError, ValueError):
        pass
    if m >= 28:
        return "starter"
    if m >= 18:
        return "rotation"
    if m >= 10:
        return "bench"
    return "deep_bench"


async def fetch_player_gamelog(espn_player_id: str) -> dict:
    """Pull a player's most-recent-season REGULAR-season game log. Returns
    {season_year, season_display, games:[...]} or {} on failure/no data (rookies with no
    NBA history return {}). Each game carries date/opponent/home_away/result + the box line."""
    if not espn_player_id:
        return {}
    data = await espn_web_get(f"athletes/{espn_player_id}/gamelog")
    if not data:
        return {}
    names = data.get("names") or []
    meta = data.get("events") or {}
    # the PURE Regular Season bucket — not "Play In Regular Season", not Preseason
    rs = None
    for st in (data.get("seasonTypes") or []):
        dn = st.get("displayName") or ""
        if dn.endswith("Regular Season") and "Play In" not in dn:
            rs = st
            break
    if rs is None:
        return {}
    season_display = (rs.get("displayName") or "").replace(" Regular Season", "").strip()
    try:
        # NBA season labels span two consecutive years, so end year = start + 1
        season_year = int(season_display.split("-")[0]) + 1
    except Exception:
        season_year = None

    games, teams = [], []
    for cat in (rs.get("categories") or []):        # month buckets — concat ALL of them
        for ev in (cat.get("events") or []):
            eid = ev.get("eventId")
            gmeta = meta.get(str(eid)) or {}
            tobj = gmeta.get("team") or {}
            note = gmeta.get("eventNote") or ""
            # ESPN files the All-Star game inside the February RS bucket. Drop it (and any
            # exhibition): the team object flags it with isAllStar, eventNote backs it up.
            # An All-Star line is a 40-pt no-defense exhibition — it would inflate the floor.
            if tobj.get("isAllStar") or "All-Star" in note or "All Star" in note or "Rising Stars" in note:
                continue
            opp = gmeta.get("opponent") or {}
            tm = tobj.get("abbreviation")
            game = {
                "event_id":      eid,
                "date":          (gmeta.get("gameDate") or "")[:10],
                "team":          tm,   # which team he played for (multi-team seasons carry both)
                "opponent":      opp.get("abbreviation"),
                "opponent_name": opp.get("displayName"),
                "home_away":     "away" if (gmeta.get("atVs") == "@") else "home",
                "result":        gmeta.get("gameResult"),
                "score":         gmeta.get("score"),
            }
            game.update(_map_game_stats(names, ev.get("stats") or []))
            # Defensive: drop any did-not-play row (no minutes) so 0-everything lines can't
            # pollute the distribution. (Verified none present today, but ESPN varies.)
            if game.get("min") is None:
                continue
            games.append(game)
            if tm and tm not in teams:
                teams.append(tm)
    games.sort(key=lambda g: g.get("date") or "")
    return {"season_year": season_year, "season_display": season_display,
            "games": games, "teams": teams}


async def fetch_player_season_stats(espn_player_id: str) -> dict:
    """Pull season averages (the floor/prior). Returns the most-recent season's averages
    plus a compact per-season history (free from the same payload — feeds role-change /
    confidence-decay logic later). {} on failure/no data."""
    if not espn_player_id:
        return {}
    data = await espn_web_get(f"athletes/{espn_player_id}/stats")
    if not data:
        return {}
    avg = next((c for c in (data.get("categories") or []) if c.get("name") == "averages"), None)
    if not avg:
        return {}
    labels = avg.get("labels") or []
    rows = avg.get("statistics") or []
    if not rows:
        return {}

    def _row_avgs(stats):
        d = {}
        for lab, val in zip(labels, stats):
            if lab in _AVG_COMBO_LABEL:
                mk, ak = _AVG_COMBO_LABEL[lab]
                d[mk], d[ak] = _split_made_att(val)
            elif lab in _AVG_LABEL_MAP:
                d[_AVG_LABEL_MAP[lab]] = _num(val)
        return d

    def _yr(r):
        return (r.get("season") or {}).get("year") or 0

    latest = max(rows, key=_yr)
    history = []
    for r in rows:
        by_label = dict(zip(labels, r.get("stats") or []))
        history.append({
            "season_year":    _yr(r),
            "season_display": (r.get("season") or {}).get("displayName"),
            "gp":  _num(by_label.get("GP")),
            "min": _num(by_label.get("MIN")),
            "pts": _num(by_label.get("PTS")),
            "reb": _num(by_label.get("REB")),
            "ast": _num(by_label.get("AST")),
        })
    return {
        "source":         "espn_stats",
        "season_year":    _yr(latest),
        "season_display": (latest.get("season") or {}).get("displayName"),
        "position":       latest.get("position"),
        "averages":       _row_avgs(latest.get("stats") or []),
        "season_history": history,
    }


async def backfill_player_stats(meta: dict, roster_list: list) -> dict:
    """Fill each rostered player's season_stats (averages floor) + game_logs (last-season
    per-game distribution) from ESPN. Idempotent: overwrites ONLY those two blocks with the
    freshest pull and preserves everything else in the player file (note_card, prop_results,
    injury_status, role, accumulated data). Player-keyed — writes into the player's own file.
    Rookies / no-history players are skipped gracefully (empty pull, file untouched)."""
    pdir = team_dir(meta["folder"]) / "players"
    folder = meta.get("folder", "")
    filled, logs_total, multiteam, empties = 0, 0, [], []
    for p in roster_list:
        pid, slug = p.get("espn_player_id"), p.get("slug")
        if not pid or not slug:
            continue
        pfile = pdir / f"{slug}.json"
        pdata = _load_json(pfile, default={})

        gl = await fetch_player_gamelog(pid)
        ss = await fetch_player_season_stats(pid)   # ESPN's own numbers, kept for reference + history

        games = gl.get("games", []) if gl else []
        teams = gl.get("teams", []) if gl else []

        # PRESERVE sub-blocks written by other passes (--advanced, --shooting) so a roster
        # re-sync / the 6h loop doesn't wipe the stats.nba.com enrichment. season_stats is
        # rebuilt here, so anything living under it must be carried forward explicitly.
        _prev_ss = pdata.get("season_stats") or {}
        _carry = {k: _prev_ss[k] for k in ("advanced", "shooting", "clutch") if _prev_ss.get(k)}

        if gl:
            floor = _avg_from_games(games)
            pdata["game_logs"] = games
            pdata["season_stats"] = {
                "source":            "computed_from_gamelog",   # self-consistent w/ game_logs
                "season_year":       gl.get("season_year"),
                "season_display":    gl.get("season_display"),
                "gp":                floor.get("gp"),
                "teams_last_season": teams,
                "multi_team":        len(teams) > 1,
                "averages":          floor,
                "derived":           _derived_metrics(games),   # distributions, FT rate, ast/TO, splits
                # ESPN's reported averages (partial for multi-team players) kept for reference
                "espn_reported":     (ss or {}).get("averages"),
                "history":           (ss or {}).get("season_history"),
                **_carry,
            }
        elif ss:
            # stats but no gamelog (unusual) — fall back to ESPN's averages
            pdata["season_stats"] = {
                "source":         "espn_stats_only",
                "season_year":    ss.get("season_year"),
                "season_display": ss.get("season_display"),
                "gp":             (ss.get("averages") or {}).get("gp"),
                "averages":       ss.get("averages"),
                "history":        ss.get("season_history"),
                **_carry,
            }
        _ss = pdata.get("season_stats") or {}
        _avgs = _ss.get("averages") or {}
        _gs = (_ss.get("espn_reported") or {}).get("gs")   # games-started (ESPN /stats)
        pdata["role"] = _derive_role(_avgs, _gs, _avgs.get("gp"))
        pdata["stats_last_backfilled"] = _now_iso()

        if len(teams) > 1:
            multiteam.append(f"{slug} ({','.join(teams)})")

        if ss or gl:
            _save_json(pfile, pdata)
            filled += 1
            logs_total += len(games)
        else:
            empties.append(slug)
        await asyncio.sleep(0.35)   # be polite to ESPN's free API

    _log(f"stats backfill: {filled}/{len(roster_list)} players filled | {logs_total} game logs", team=folder)
    if multiteam:
        _log(f"multi-team last season (full log kept, floor computed from all games): "
             f"{'; '.join(multiteam[:6])}{'...' if len(multiteam) > 6 else ''}", team=folder)
    if empties:
        _log(f"no ESPN stats (rookie/no-history): {', '.join(empties[:8])}{'...' if len(empties) > 8 else ''}", team=folder)
    return {"players_filled": filled, "game_logs": logs_total,
            "no_history": len(empties), "multi_team": len(multiteam)}


# ── Season context: schedule + injuries (auto-updates every sync) ────────────
# Both wired into track_team, so the 6h loop refreshes them for free — schedules shift
# (postponements/reschedules) and injuries change daily. Built now; self-populates as the
# 2026-27 schedule posts and injuries appear.

SCHEDULE_SEASON_TYPES = ("1", "2", "5", "3")   # preseason, regular (incl. NBA Cup), play-in, playoffs


async def fetch_team_schedule(espn_team_id: str, display_name: str = "", season_year=None) -> list:
    """Pull preseason, regular-season, play-in and playoff schedules, merged by ESPN event id.

    The bare schedule endpoint defaults to preseason in the offseason, so request each
    season type explicitly. A failed/empty one does not discard the others, and the
    merged result retains every event returned by any endpoint. Play-in (5) and playoff (3)
    games appear as soon as ESPN lists them (empty until then). season_year = ESPN's label
    (the year the season ENDS, 2027 for 2026-27); None = ESPN's current default.
    """
    events_by_id = {}
    events_without_id = []
    for season_type in SCHEDULE_SEASON_TYPES:
        q = f"seasontype={season_type}" + (f"&season={int(season_year)}" if season_year else "")
        try:
            data = await espn_get(f"basketball/nba/teams/{espn_team_id}/schedule?{q}")
        except Exception:                           # noqa: BLE001  one type failing never drops the rest
            data = {}
        data = data if isinstance(data, dict) else {}
        for ev in (data.get("events") or []):
            event_id = str(ev.get("id") or "")
            if event_id:
                events_by_id[event_id] = ev
            else:
                events_without_id.append(ev)

    games = []
    for ev in list(events_by_id.values()) + events_without_id:
        comp = (ev.get("competitions") or [{}])[0]
        competitors = comp.get("competitors") or []
        us_ha, opp = None, None
        for c in competitors:
            tm = c.get("team") or {}
            is_us = (str(tm.get("id") or "") == str(espn_team_id)) or \
                    (display_name and tm.get("displayName") == display_name)
            if is_us:
                us_ha = c.get("homeAway")
            else:
                opp = tm
        st = (ev.get("status") or {}).get("type") or {}
        games.append({
            "event_id":    ev.get("id"),
            "date":        ev.get("date"),
            "opponent":    (opp or {}).get("abbreviation"),
            "opponent_name": (opp or {}).get("displayName"),
            "home_away":   us_ha,
            "season_type": (ev.get("seasonType") or {}).get("name"),
            "status":        st.get("description"),
            "status_detail": st.get("shortDetail") or st.get("detail"),
            "status_name":   st.get("name"),
            "completed":     st.get("completed"),
            "short_name":    ev.get("shortName"),
        })
    games.sort(key=lambda g: g.get("date") or "")
    return games


# Arena geo for travel/altitude/timezone context. (lat, lon, altitude_ft, tz_index) where
# tz_index: ET=0, CT=1, MT=2, PT=3. City-level precision is plenty for travel distance.
_ARENAS = {
    "ATL": (33.76, -84.40, 1050, 0), "BOS": (42.37, -71.06, 20, 0), "BKN": (40.68, -73.97, 30, 0),
    "CHA": (35.23, -80.84, 750, 0),  "CHI": (41.88, -87.67, 600, 1), "CLE": (41.50, -81.69, 650, 0),
    "DAL": (32.79, -96.81, 430, 1),  "DEN": (39.75, -105.00, 5280, 2), "DET": (42.34, -83.05, 600, 0),
    "GS":  (37.77, -122.39, 20, 3),  "HOU": (29.75, -95.36, 50, 1),  "IND": (39.76, -86.16, 715, 0),
    "LAC": (34.04, -118.27, 300, 3), "LAL": (34.04, -118.27, 300, 3), "MEM": (35.14, -90.05, 260, 1),
    "MIA": (25.78, -80.19, 10, 0),   "MIL": (43.04, -87.92, 600, 1),  "MIN": (44.98, -93.28, 830, 1),
    "NO":  (29.95, -90.08, 5, 1),    "NY":  (40.75, -73.99, 40, 0),   "OKC": (35.46, -97.52, 1200, 1),
    "ORL": (28.54, -81.38, 100, 0),  "PHI": (39.90, -75.17, 40, 0),   "PHX": (33.45, -112.07, 1090, 2),
    "POR": (45.53, -122.67, 50, 3),  "SAC": (38.58, -121.50, 30, 3),  "SA":  (29.42, -98.49, 650, 1),
    "TOR": (43.64, -79.38, 250, 0),  "UTAH": (40.77, -111.90, 4265, 2), "WSH": (38.90, -77.02, 25, 0),
}
_ARENA_ALIASES = {"GSW": "GS", "NYK": "NY", "SAS": "SA", "UTA": "UTAH", "NOP": "NO",
                  "WAS": "WSH", "BRK": "BKN", "PHO": "PHX"}
try:   # every spelling -> ESPN key (adds CHO, NOH, NJN, ...)
    import teamabbr as _TA
    _ARENA_ALIASES.update({k: v for k, v in _TA.TO_ESPN.items() if k != v})
except Exception:
    pass


def _arena(abbrev: str):
    if not abbrev:
        return None
    a = abbrev.upper()
    return _ARENAS.get(_ARENA_ALIASES.get(a, a))


def _haversine_mi(lat1, lon1, lat2, lon2) -> int:
    r = 3958.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(x)))


def _add_travel_context(schedule: list, meta: dict) -> list:
    """Stamp altitude, travel_miles (from the previous game's city), and timezones_crossed
    onto each game. Location = our arena if home, opponent's if away."""
    my = meta.get("abbrev")
    prev = None
    for g in schedule:
        loc = my if g.get("home_away") == "home" else g.get("opponent")
        arena = _arena(loc)
        if not arena:
            g["altitude_ft"] = g["high_altitude"] = g["travel_miles"] = g["timezones_crossed"] = None
            continue
        lat, lon, alt, tz = arena
        g["altitude_ft"] = alt
        g["high_altitude"] = alt >= 3000        # Denver / Utah
        if prev:
            plat, plon, ptz = prev
            g["travel_miles"] = _haversine_mi(plat, plon, lat, lon)
            g["timezones_crossed"] = abs(tz - ptz)
        else:
            g["travel_miles"] = g["timezones_crossed"] = None
        prev = (lat, lon, tz)
    return schedule


def _add_rest_context(schedule: list) -> list:
    """Stamp rest_days, back_to_back, and games_last_5_days onto each scheduled game — the
    fatigue signal (computed from the dates we already have)."""
    def _d(g):
        ds = (g.get("date") or "")[:10]
        try:
            return datetime.fromisoformat(ds).date() if ds else None
        except ValueError:
            return None
    dated = [(_d(g), g) for g in schedule]
    all_dates = [dt for dt, _ in dated if dt]
    prev = None
    for dt, g in dated:
        if dt and prev:
            rest = (dt - prev).days - 1
            g["rest_days"], g["back_to_back"] = max(0, rest), (rest <= 0)
        else:
            g["rest_days"], g["back_to_back"] = None, False
        g["games_last_5_days"] = sum(1 for x in all_dates if 1 <= (dt - x).days <= 5) if dt else None
        if dt:
            prev = dt
    return schedule


def write_team_schedule(meta: dict, schedule: list):
    """Store the schedule on team.json (overwrites — schedules change; that's the point)."""
    team_file = team_dir(meta["folder"]) / "team.json"
    tdata = _load_json(team_file, default={})
    schedule = _carry_postponed(tdata.get("schedule") or [], schedule)
    schedule = _add_rest_context(schedule)
    schedule = _add_travel_context(schedule, meta)
    tdata["schedule"] = schedule
    tdata["schedule_last_synced"] = _now_iso()
    _save_json(team_file, tdata)


def _looks_postponed(game: dict) -> bool:
    """True when ESPN's own status text says postponed, ppd, delayed, or cancelled."""
    if not isinstance(game, dict):
        return False
    blob = " ".join(str(game.get(k) or "") for k in ("status", "status_detail", "status_name", "short_name")).lower()
    return any(m in blob for m in ("postpon", "ppd", "cancelled", "canceled", "suspended", "delayed"))


def _carry_postponed(previous: list, fresh_games: list) -> list:
    """Mark date changes on a full ESPN slate. Does not add games ESPN did not return."""
    prev_by = {}
    for g in previous or []:
        if isinstance(g, dict) and g.get("event_id"):
            prev_by[str(g.get("event_id"))] = g
    out = []
    for g in fresh_games or []:
        if not isinstance(g, dict):
            continue
        g = dict(g)
        old = prev_by.get(str(g.get("event_id") or ""))
        if old and old.get("date") and g.get("date") and old.get("date") != g.get("date"):
            g["postponed"] = True
            g["previous_date"] = old.get("date")
            g["postponed_reason"] = "date changed"
        elif old and old.get("postponed") and old.get("previous_date"):
            g["postponed"] = True
            g["previous_date"] = old.get("previous_date")
            if old.get("postponed_reason"):
                g["postponed_reason"] = old.get("postponed_reason")
        if _looks_postponed(g):
            g["postponed"] = True
            g.setdefault("postponed_reason", g.get("status") or g.get("status_detail") or "postponed")
        out.append(g)
    return out


def merge_schedule_dates(existing: list, fresh: list) -> tuple:
    """Merge fresh events into the stored schedule by event id.

    Stored games ESPN omits are preserved, and fresh games not already stored are
    appended. A changed date, or status text of postponed/ppd/delayed/cancelled,
    sets postponed.
    """
    by_id = {}
    for g in fresh or []:
        if isinstance(g, dict) and g.get("event_id"):
            by_id[str(g.get("event_id"))] = g
    changes = []
    out = []
    for g in existing or []:
        if not isinstance(g, dict):
            continue
        g = dict(g)
        eid = str(g.get("event_id") or "")
        src = by_id.get(eid) if eid else None
        if not src:
            out.append(g)
            continue
        old_date = g.get("date")
        new_date = src.get("date") or old_date
        date_changed = bool(old_date and new_date and old_date != new_date)
        if new_date:
            g["date"] = new_date
        for key in ("status", "status_detail", "status_name", "completed", "short_name"):
            if src.get(key) is not None:
                g[key] = src.get(key)
        word = _looks_postponed(g) or _looks_postponed(src)
        if date_changed or word:
            g["postponed"] = True
            if date_changed:
                g["previous_date"] = old_date
            if word and not date_changed:
                g["postponed_reason"] = src.get("status") or src.get("status_detail") or "postponed"
            elif date_changed and word:
                g["postponed_reason"] = src.get("status") or "date changed"
            else:
                g["postponed_reason"] = "date changed"
            changes.append({
                "event_id": eid,
                "from": old_date,
                "to": new_date,
                "reason": g.get("postponed_reason"),
            })
        elif g.get("previous_date"):
            g["postponed"] = True
        out.append(g)

    # The light pass must also pull newly published games (notably regular-season
    # games when the prior file only contained preseason). Preserve all stored games,
    # then append every fresh event not already present by event id.
    known_ids = {
        str(g.get("event_id")) for g in out
        if isinstance(g, dict) and g.get("event_id")
    }
    for src in fresh or []:
        if not isinstance(src, dict):
            continue
        event_id = str(src.get("event_id") or "")
        if event_id and event_id in known_ids:
            continue
        out.append(dict(src))
        if event_id:
            known_ids.add(event_id)

    return out, changes


async def refresh_schedule_on_status(meta: dict) -> dict:
    """Light-pass schedule refresh. Empty ESPN payload leaves the file alone.

    Does not create a schedule that is not already stored, and does not add
    event ids the file does not already have.
    """
    fresh = await fetch_team_schedule(meta["espn_team_id"], meta.get("display_name", ""))
    folder = meta.get("folder") or ""
    if not fresh:
        _log("schedule refresh empty or failed — stored dates left as-is", team=folder)
        return {"ok": False, "changes": [], "reason": "empty"}
    team_file = team_dir(meta["folder"]) / "team.json"
    tdata = _load_json(team_file, default={})
    existing = tdata.get("schedule") or []
    if not existing:
        _log("no stored schedule — light pass does not create games", team=folder)
        return {"ok": True, "changes": [], "reason": "no stored schedule"}
    merged, changes = merge_schedule_dates(existing, fresh)
    merged = _add_rest_context(merged)
    merged = _add_travel_context(merged, meta)
    tdata["schedule"] = merged
    tdata["schedule_last_synced"] = _now_iso()
    _save_json(team_file, tdata)
    if changes:
        for ch in changes:
            _log(
                f"schedule postponed/date {ch['event_id']}: {ch['from']} -> {ch['to']} ({ch['reason']})",
                team=folder,
            )
    else:
        _log(
            f"schedule dates checked ({len(existing)} stored, {len(fresh)} from ESPN), no date change",
            team=folder,
        )
    return {"ok": True, "changes": changes}


def write_team_record(meta: dict):
    """Derive last-season record + the streak the team finished on, from the roster's game
    logs (dedup by game; pick the team abbrev that appears most as 'ours')."""
    pdir = team_dir(meta["folder"]) / "players"
    if not pdir.exists():
        return
    games, abbrev_counts = {}, {}
    for pf in pdir.glob("*.json"):
        for g in (_load_json(pf, default={}).get("game_logs") or []):
            eid, res, tm, dt = g.get("event_id"), g.get("result"), g.get("team"), g.get("date")
            if not eid or not res:
                continue
            abbrev_counts[tm] = abbrev_counts.get(tm, 0) + 1
            games[eid] = (dt or "", res, tm)
    if not games:
        return
    our = max(abbrev_counts, key=abbrev_counts.get)
    ours = sorted((d, r) for (d, r, t) in games.values() if t == our)
    if not ours:
        return
    w = sum(1 for _, r in ours if r == "W")
    l = sum(1 for _, r in ours if r == "L")
    streak, last = 0, None
    for _, r in reversed(ours):
        if last is None or r == last:
            streak += 1
            last = r
        else:
            break
    team_file = team_dir(meta["folder"]) / "team.json"
    td = _load_json(team_file, default={})
    td["last_season_record"] = {"wins": w, "losses": l, "games": len(ours),
                                "final_streak": f"{last}{streak}" if last else None}
    _save_json(team_file, td)


async def fetch_league_news(limit: int = 50):
    """ESPN NBA news (league-wide). None if the request fails so callers do not wipe stored news."""
    data = await espn_get(f"basketball/nba/news?limit={limit}")
    if not data or "articles" not in data:
        return None
    arts = []
    for a in (data.get("articles") or []):
        arts.append({
            "headline":    a.get("headline"),
            "description": a.get("description"),
            "published":   a.get("published"),
            "type":        a.get("type"),
            "url":         ((a.get("links") or {}).get("web") or {}).get("href"),
            "byline":      a.get("byline"),
        })
    return arts


def _attach_team_news(meta: dict, articles: list) -> int:
    """Store only status-changing ESPN headlines for this team.

    Narrative pieces (previews, quotes, fantasy) are dropped. Transactions already
    stored by the status pass are left in place when this is called from the heavy sync.
    """
    kept = []
    for a in articles or []:
        text = f"{a.get('headline') or ''} {a.get('description') or ''}"
        kind = _status_change_kind(text)
        if not kind:
            continue
        item = dict(a)
        item["status_kind"] = kind
        item["source"] = "espn_news"
        kept.append(item)
    return _store_team_status_news(meta, kept, None)



def _espn_athlete_id(ath) -> str:
    """Athlete id as ESPN returns it. The injuries feed often has no athlete.id;
    the id is in the player-card link (/id/5105571/). Do not use the injury row id."""
    if not isinstance(ath, dict):
        return ""
    if ath.get("id") not in (None, ""):
        return str(ath.get("id"))
    for link in ath.get("links") or []:
        if not isinstance(link, dict):
            continue
        href = str(link.get("href") or "")
        m = re.search(r"/id/(\d+)", href)
        if m:
            return m.group(1)
    return ""


async def fetch_league_injuries() -> dict:
    """League-wide injuries -> {espn_athlete_id: {status, type, detail, return_date, comment}}.
    Matching by ESPN athlete id (which our players carry) is more robust than by name.
    Empty in the offseason — the mechanism just no-ops until injuries appear."""
    data = await espn_get("basketball/nba/injuries")
    if not data or "injuries" not in data:
        _log("espn injuries request failed — statuses left unchanged")
        return {}
    by_id = {}
    raw_rows = 0
    missing_id = 0
    for bucket in (data.get("injuries") or []):
        for inj in (bucket.get("injuries") or []):
            raw_rows += 1
            ath = inj.get("athlete") or {}
            aid = _espn_athlete_id(ath)
            if not aid:
                missing_id += 1
                continue
            det = inj.get("details") or {}
            by_id[aid] = {
                "status":      inj.get("status"),            # Out / Day-To-Day / etc
                "type":        (inj.get("type") or {}).get("description"),
                "detail":      det.get("detail") or det.get("type"),
                "location":    det.get("location"),
                "return_date": det.get("returnDate"),
                "comment":     inj.get("shortComment"),
                "as_of":       inj.get("date"),
            }
    if raw_rows and not by_id:
        _log(f"espn injuries returned {raw_rows} rows but no athlete ids — statuses left unchanged")
    elif missing_id:
        _log(f"espn injuries rows={raw_rows} ids={len(by_id)} missing_id={missing_id}")
    return by_id


def apply_injuries(meta: dict, roster_list: list, league_inj: dict) -> int:
    """Set injury_status on each rostered player. If the league report has data (season is
    live), players not listed are marked 'Active'; in the offseason (empty report) status is
    left as-is (None) rather than fabricating 'Active' for players who aren't playing."""
    has_data = bool(league_inj)
    pdir = team_dir(meta["folder"]) / "players"
    flagged = 0
    for p in roster_list:
        slug = p.get("slug")
        aid = str(p.get("espn_player_id") or "")
        pfile = pdir / f"{slug}.json"
        if not pfile.exists():
            continue
        pdata = _load_json(pfile, default={})
        inj = league_inj.get(aid)
        if inj:
            pdata["injury_status"] = inj.get("status") or "Injured"
            pdata["injury_detail"] = inj
            flagged += 1
        elif has_data:
            pdata["injury_status"] = "Active"
            pdata["injury_detail"] = None
        else:
            continue   # offseason — leave untouched
        _save_json(pfile, pdata)
    return flagged


# ── Pass 2: Synergy play-type tendencies (the "2K layer") ────────────────────
# stats.nba.com play-type data = frequency (POSS_PCT) + efficiency (PPP / PERCENTILE) per
# play type. This is the tendency layer 2K is built on — pulled from the OFFICIAL source.
# One league-wide call per play type returns every player; we map to tracked players by name.

async def nba_stats_get(endpoint: str, params: dict, retries: int = 3, timeout: float = 60.0) -> dict:
    """GET a stats.nba.com endpoint with the NBA headers. This host is slow + flaky +
    rate-limit-happy, so: long timeout, retry with backoff, gentle. Returns {} on failure
    (caller tolerates partial — the loop self-heals next cycle)."""
    url = f"{STATS_NBA_BASE}/{endpoint}"
    for attempt in range(1, retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout, headers=NBA_HEADERS) as client:
                r = await client.get(url, params=params)
                if r.status_code == 200:
                    return r.json()
                _log(f"nba stats non-200 ({r.status_code}) {endpoint} {params.get('PlayType','')}")
        except Exception as e:
            _log(f"nba stats {endpoint} {params.get('PlayType','')} attempt {attempt}/{retries}: {str(e)[:80]}")
        await asyncio.sleep(2.0 * attempt)   # backoff: 2s, 4s, 6s
    return {}


def _rows_from_resultset(data: dict, which: int = 0) -> list:
    """stats.nba.com returns {resultSets:[{headers:[...], rowSet:[[...]]}]}. Zip each row
    against the headers BY NAME (robust to any column reorder) into a list of dicts."""
    try:
        rs = (data.get("resultSets") or [])[which]
    except (IndexError, TypeError):
        return []
    headers = rs.get("headers") or []
    return [dict(zip(headers, row)) for row in (rs.get("rowSet") or [])]


def _norm_name(name: str) -> str:
    """Normalize a player name for matching ESPN roster names to NBA stats names.
    Lowercase, drop punctuation and Jr/Sr/II/III/IV suffixes, collapse whitespace."""
    # strip diacritics first: NBA uses native spellings (Porziņģis, Jokić, Dončić) while
    # ESPN uses plain ASCII (Porzingis, Jokic, Doncic) — decompose + drop combining marks
    t = unicodedata.normalize("NFKD", name or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for ch in (".", "'", "’"):     # drop periods/apostrophes so O.G.->OG, D'Angelo->Dangelo
        t = t.replace(ch, "")
    for ch in ("-", ","):               # hyphens/commas -> space so Karl-Anthony->karl anthony
        t = t.replace(ch, " ")
    toks = [w for w in t.split() if w not in ("jr", "sr", "ii", "iii", "iv", "v")]
    return " ".join(toks).strip()


def _current_nba_season() -> str:
    """Most-recent NBA season string, e.g. '2025-26'. Season is labeled by its start year;
    it runs Oct->June, so before October we're still referencing the prior season."""
    now = datetime.now(timezone.utc)
    start = now.year if now.month >= 10 else now.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


async def fetch_synergy(grouping: str, play_types: list, season: str) -> dict:
    """Fetch play types league-wide for one grouping ('offensive' or 'defensive'). Returns a
    dict keyed by normalized player name -> {player_id, player_name, team_abbr,
    play_types:{TYPE:{poss_pct,ppp,percentile,...}}}. For defense, poss_pct = how often he
    defends that action and ppp = points ALLOWED per possession (lower = better). Missing/
    timed-out play types are simply absent (partial tolerated)."""
    index, got, missed = {}, [], []
    for ptype in play_types:
        data = await nba_stats_get("synergyplaytypes", {
            "LeagueID": "00", "PerMode": "PerGame", "PlayType": ptype,
            "PlayerOrTeam": "P", "SeasonType": "Regular Season",
            "SeasonYear": season, "TypeGrouping": grouping,
        })
        rows = _rows_from_resultset(data)
        if not rows:
            missed.append(ptype)
            await asyncio.sleep(1.5)
            continue
        got.append(ptype)
        for r in rows:
            key = _norm_name(r.get("PLAYER_NAME"))
            if not key:
                continue
            entry = index.setdefault(key, {
                "player_id":   r.get("PLAYER_ID"),
                "player_name": r.get("PLAYER_NAME"),
                "team_abbr":   r.get("TEAM_ABBREVIATION"),
                "play_types":  {},
            })
            entry["play_types"][ptype] = {
                "poss_pct":   r.get("POSS_PCT"),      # frequency — how often this action
                "ppp":        r.get("PPP"),           # points per poss (allowed, for defense)
                "percentile": r.get("PERCENTILE"),    # league rank at this play type
                "fg_pct":     r.get("FG_PCT"),
                "efg_pct":    r.get("EFG_PCT"),
                "poss":       r.get("POSS"),
                "pts":        r.get("PTS"),
                "gp":         r.get("GP"),
            }
        await asyncio.sleep(1.5)   # gentle pacing between calls
    _log(f"synergy {grouping}: {len(got)}/{len(play_types)} play types fetched"
         + (f" | missed: {', '.join(missed)}" if missed else ""))
    return {"index": index, "got": got, "missed": missed, "grouping": grouping}


def _primary_playtypes(play_types: dict, top: int = 3) -> list:
    """Top play types by frequency (POSS_PCT) — a quick 'how he plays' summary for the card."""
    items = [(pt, v.get("poss_pct")) for pt, v in play_types.items() if v.get("poss_pct") is not None]
    items.sort(key=lambda x: x[1], reverse=True)
    return [{"play_type": pt, "poss_pct": pct} for pt, pct in items[:top]]


async def run_synergy():
    """Pass 2 orchestration: fetch league-wide Synergy play types ONCE, then write each
    tracked player's tendency profile into their note_card. Efficient — 11 calls total for
    all teams. Matches players by normalized name; records the NBA player_id it resolves."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 2 (synergy tendencies) starting for season {season}")

    off = await fetch_synergy("offensive", SYNERGY_OFFENSIVE_TYPES, season)
    deff = await fetch_synergy("defensive", SYNERGY_DEFENSIVE_TYPES, season)
    off_idx, def_idx = off["index"], deff["index"]
    if not off_idx and not def_idx:
        _log("synergy: no data returned (stats.nba.com throttling?) — nothing written, will self-heal next run")
        return

    total, matched, unmatched = 0, 0, []
    for team_key, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pfile in pdir.glob("*.json"):
            pdata = _load_json(pfile, default={})
            name = pdata.get("name") or ""
            if not name:
                continue
            total += 1
            key = _norm_name(name)
            oh, dh = off_idx.get(key), def_idx.get(key)
            if not oh and not dh:
                unmatched.append(pdata.get("slug") or name)
                continue
            note = pdata.setdefault("note_card", {})
            if oh:
                note["play_types"] = oh["play_types"]                       # offense
                note["primary_playtypes"] = _primary_playtypes(oh["play_types"])
            if dh:
                note["defense_play_types"] = dh["play_types"]              # defense (ppp = allowed)
                note["primary_defense"] = _primary_playtypes(dh["play_types"])
            note["synergy_season"] = season
            pdata["nba_player_id"] = (oh or dh)["player_id"]   # bootstrap the NBA id
            pdata["synergy_last_updated"] = _now_iso()
            _save_json(pfile, pdata)
            matched += 1

    _log(f"Pass 2 complete: {matched}/{total} players matched (offense {len(off_idx)}, defense {len(def_idx)})"
         + (f" | unmatched: {', '.join(unmatched[:8])}{'...' if len(unmatched) > 8 else ''}" if unmatched else ""))
    return {"matched": matched, "total": total, "unmatched": unmatched,
            "offense_got": off["got"], "defense_got": deff["got"],
            "offense_missed": off["missed"], "defense_missed": deff["missed"]}


# ── Pass 3: team playbook scheme (official stats.nba.com pull) ────────────────
# TEAM-level numbers that quantify the scheme: pace + ratings + four factors (advanced),
# and play-type frequency for offense AND defense (team synergy). Fills the playbook holders
# with real data. Explicit switch/blitz/coverage labels stay curation (not public anywhere).
# Mapped by nba_team_id (from config) — no name-matching. Run via `--playbook`.

async def fetch_team_advanced(season: str) -> dict:
    """leaguedashteamstats (Advanced) -> {team_id: {pace, off/def/net rating, four factors}}."""
    data = await nba_stats_get("leaguedashteamstats", {
        "MeasureType": "Advanced", "PerMode": "PerGame", "LeagueID": "00", "Season": season,
        "SeasonType": "Regular Season", "PaceAdjust": "N", "PlusMinus": "N", "Rank": "N",
        "Month": "0", "OpponentTeamID": "0", "Period": "0", "LastNGames": "0", "TeamID": "0",
        "PORound": "0", "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "",
        "DateTo": "", "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
        "Conference": "", "Division": "", "GameScope": "", "PlayerExperience": "",
        "PlayerPosition": "", "StarterBench": "", "TwoWay": "",
    })
    by_team = {}
    for r in _rows_from_resultset(data):
        tid = str(r.get("TEAM_ID") or "")
        if not tid:
            continue
        by_team[tid] = {
            "pace":       r.get("PACE"),
            "off_rating": r.get("OFF_RATING"),
            "def_rating": r.get("DEF_RATING"),
            "net_rating": r.get("NET_RATING"),
            "efg_pct":    r.get("EFG_PCT"),
            "ts_pct":     r.get("TS_PCT"),
            "tov_pct":    r.get("TM_TOV_PCT"),
            "oreb_pct":   r.get("OREB_PCT"),
            "dreb_pct":   r.get("DREB_PCT"),
            "ast_pct":    r.get("AST_PCT"),
            "pie":        r.get("PIE"),
            "gp":         r.get("GP"), "w": r.get("W"), "l": r.get("L"),
        }
    return by_team


async def fetch_team_synergy(grouping: str, play_types: list, season: str) -> dict:
    """Team-level play-type distribution (PlayerOrTeam=T). Returns {team_id: {TYPE: {...}}}."""
    index, got, missed = {}, [], []
    for ptype in play_types:
        data = await nba_stats_get("synergyplaytypes", {
            "LeagueID": "00", "PerMode": "PerGame", "PlayType": ptype, "PlayerOrTeam": "T",
            "SeasonType": "Regular Season", "SeasonYear": season, "TypeGrouping": grouping,
        })
        rows = _rows_from_resultset(data)
        if not rows:
            missed.append(ptype)
            await asyncio.sleep(1.5)
            continue
        got.append(ptype)
        for r in rows:
            tid = str(r.get("TEAM_ID") or "")
            if not tid:
                continue
            index.setdefault(tid, {})[ptype] = {
                "poss_pct":   r.get("POSS_PCT"),
                "ppp":        r.get("PPP"),
                "percentile": r.get("PERCENTILE"),
                "efg_pct":    r.get("EFG_PCT"),
                "poss":       r.get("POSS"),
                "pts":        r.get("PTS"),
            }
        await asyncio.sleep(1.5)
    _log(f"team synergy {grouping}: {len(got)}/{len(play_types)} play types"
         + (f" | missed: {', '.join(missed)}" if missed else ""))
    return index


DEF_EXTRA_TYPES = ["Transition", "Cut", "OffRebound", "Misc"]


async def run_def_extra(season: str = None):
    """Team-level defensive PPP for the play types player-level Synergy defense does not cover
    (Transition, Cut, OffRebound, Misc) -> defensive_scheme.json opponent_play_types_extra.
    A SEPARATE key on purpose: the sim reads opponent_play_types only, so this fills the coach
    briefing's 'they allow' column without moving the calibrated engine. (2026-10-17)"""
    teams = load_teams_config()
    seasons = [season] if season else [_current_nba_season()]
    if not season:
        y = int(seasons[0][:4]) - 1
        seasons.append(f"{y}-{str(y + 1)[-2:]}")
    idx, used = {}, None
    for s in seasons:
        idx = await fetch_team_synergy("defensive", DEF_EXTRA_TYPES, s)
        if idx:
            used = s
            break
    if not idx:
        _log("def-extra: no data (blocked/throttled or season not started) - nothing written")
        return 0
    n = 0
    for tk, meta in teams.items():
        tid = str(meta.get("nba_team_id") or "")
        if not tid or tid not in idx:
            continue
        deff = team_dir(meta["folder"]) / "playbook" / "defensive_scheme.json"
        dd = _load_json(deff, default={})
        dd["opponent_play_types_extra"] = idx[tid]
        dd["opponent_play_types_extra_meta"] = {"season": used, "source": "stats.nba.com team synergy defensive",
                                                "note": "coach briefing only; engine reads opponent_play_types",
                                                "updated": _now_iso()}
        _save_json(deff, dd)
        n += 1
    _log(f"def-extra: {n} teams written ({used})")
    return n


async def run_playbook():
    """Fill the playbook scheme holders from official team data (advanced + team synergy),
    mapped by nba_team_id. Preserves curated fields (favored_sets, switch/blitz labels, notes)."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 3 (playbook scheme) starting for season {season}")

    adv = await fetch_team_advanced(season)
    off_syn = await fetch_team_synergy("offensive", SYNERGY_OFFENSIVE_TYPES, season)
    def_syn = await fetch_team_synergy("defensive", SYNERGY_DEFENSIVE_TYPES, season)
    if not adv and not off_syn and not def_syn:
        _log("playbook: no data (stats.nba.com throttling?) — nothing written, self-heals next run")
        return

    filled = 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        tid = str(meta.get("nba_team_id") or "")
        if not tid:
            _log(f"{tk}: no nba_team_id in config — skipping playbook", team=meta.get("folder", ""))
            continue
        a = adv.get(tid, {})
        pdir = team_dir(meta["folder"]) / "playbook"
        pdir.mkdir(parents=True, exist_ok=True)

        # offensive_scheme — merge official numbers, keep curated fields
        offf = pdir / "offensive_scheme.json"
        od = _load_json(offf, default={})
        od.update({
            "team": meta["folder"], "source": "stats.nba.com",
            "pace": a.get("pace"), "off_rating": a.get("off_rating"), "net_rating": a.get("net_rating"),
            "four_factors": {"efg_pct": a.get("efg_pct"), "tov_pct": a.get("tov_pct"),
                             "oreb_pct": a.get("oreb_pct"), "ts_pct": a.get("ts_pct"),
                             "ast_pct": a.get("ast_pct")},
            "play_type_frequency": off_syn.get(tid, {}),
            "last_updated": _now_iso(),
        })
        od.setdefault("favored_sets", [])       # curation
        od.setdefault("notes", [])
        _save_json(offf, od)

        # defensive_scheme — official def rating + opponent play-types; explicit coverage stays curation
        deff = pdir / "defensive_scheme.json"
        dd = _load_json(deff, default={})
        dd.update({
            "team": meta["folder"], "source": "stats.nba.com (+curation)",
            "defensive_rating": a.get("def_rating"),
            "opponent_play_types": def_syn.get(tid, {}),
            "last_updated": _now_iso(),
        })
        for k in ("coverage_scheme", "pnr_coverage", "switch_rate", "blitz_rate"):
            dd.setdefault(k, None)               # curation (not public)
        dd.setdefault("matchup_tendencies", [])
        dd.setdefault("notes", [])
        _save_json(deff, dd)

        filled += 1
        _log(f"{tk}: pace {a.get('pace')} | off {a.get('off_rating')} def {a.get('def_rating')} | "
             f"off playtypes {len(off_syn.get(tid, {}))}, def {len(def_syn.get(tid, {}))}",
             team=meta["folder"])

    _log(f"Pass 3 complete: {filled} teams' playbooks filled")
    return {"filled": filled}


# ── Pass 3b: lineup synergy (5-man units) ────────────────────────────────────
# Which 5-man combinations actually work — net rating + minutes per lineup. leaguedashlineups,
# one call per team. Stored top-N by minutes on team.json. Run via `--lineups`.

async def fetch_team_lineups(team_id: str, season: str, top: int = 12) -> list:
    """Team's 5-man lineups (Advanced) -> top-N by minutes with net/off/def rating."""
    data = await nba_stats_get("leaguedashlineups", {
        "GroupQuantity": "5", "MeasureType": "Advanced", "PerMode": "Totals", "PlusMinus": "N",
        "PaceAdjust": "N", "Rank": "N", "LeagueID": "00", "Season": season,
        "SeasonType": "Regular Season", "TeamID": team_id, "Month": "0", "OpponentTeamID": "0",
        "Period": "0", "LastNGames": "0", "PORound": "0", "Outcome": "", "Location": "",
        "SeasonSegment": "", "DateFrom": "", "DateTo": "", "VsConference": "", "VsDivision": "",
        "GameSegment": "", "ShotClockRange": "", "Conference": "", "Division": "", "GameScope": "",
        "PlayerExperience": "", "PlayerPosition": "", "StarterBench": "", "College": "",
        "Country": "", "Height": "", "Weight": "",
    })
    lineups = []
    for r in _rows_from_resultset(data):
        lineups.append({
            "players":    r.get("GROUP_NAME"),
            "gp":         r.get("GP"),
            "min":        r.get("MIN"),
            "net_rating": r.get("NET_RATING"),
            "off_rating": r.get("OFF_RATING"),
            "def_rating": r.get("DEF_RATING"),
        })
    lineups.sort(key=lambda x: (x.get("min") or 0), reverse=True)
    return lineups[:top]


async def run_lineups():
    """Write each team's top 5-man lineups (by minutes) onto team.json. Mapped by nba_team_id."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 3b (lineup synergy) starting for season {season}")
    filled = 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        tid = str(meta.get("nba_team_id") or "")
        if not tid:
            continue
        lineups = await fetch_team_lineups(tid, season)
        if not lineups:
            _log(f"{tk}: no lineup data (throttling?)", team=meta["folder"])
            await asyncio.sleep(1.5)
            continue
        team_file = team_dir(meta["folder"]) / "team.json"
        td = _load_json(team_file, default={})
        td["lineups"] = lineups
        td["lineups_last_updated"] = _now_iso()
        _save_json(team_file, td)
        top = lineups[0]
        filled += 1
        _log(f"{tk}: {len(lineups)} lineups | top ({top.get('min')} min, net {top.get('net_rating')})", team=meta["folder"])
        await asyncio.sleep(1.5)
    _log(f"Pass 3b complete: {filled} teams' lineups filled")
    return {"filled": filled}


# ── Pass 3c: standings (seed / games-back / streak — motivation context) ─────
# Late-season motivation is real signal (contending vs tanking vs play-in fight). ESPN
# standings, one league-wide call, mapped to tracked teams by abbrev. Run via `--standings`.

async def fetch_standings() -> dict:
    """ESPN NBA standings -> {espn_abbrev: {wins, losses, win_pct, seed, games_back, streak,
    conference, home, road, last10}}. Empty in the deep offseason until the season starts."""
    url = "https://site.api.espn.com/apis/v2/sports/basketball/nba/standings"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url)
            if r.status_code != 200:
                _log(f"standings non-200 ({r.status_code})")
                return {}
            data = r.json()
    except Exception as e:
        _log(f"standings err: {str(e)[:80]}")
        return {}
    out = {}
    for conf in (data.get("children") or []):
        conf_name = conf.get("name") or conf.get("abbreviation")
        for e in (((conf.get("standings") or {}).get("entries")) or []):
            team = e.get("team") or {}
            ab = team.get("abbreviation")
            if not ab:
                continue
            sm = {}
            for s in (e.get("stats") or []):
                t = s.get("type") or s.get("name")
                sm[t] = s.get("displayValue") if s.get("displayValue") is not None else s.get("value")
            out[ab] = {
                "wins":       _num(sm.get("wins")),
                "losses":     _num(sm.get("losses")),
                "win_pct":    sm.get("winpercent"),
                "seed":       _num(sm.get("playoffseed")),
                "games_back": sm.get("gamesbehind"),
                "streak":     sm.get("streak"),
                "conference": conf_name,
                "home":       sm.get("home"),
                "road":       sm.get("road"),
                "last10":     sm.get("lasttengames"),
            }
    return out


async def run_standings():
    """Write current standings/seed/streak onto each tracked team's team.json. Matched by
    abbrev (config uses GSW/NYK; ESPN uses GS/NY — resolved via the arena alias map)."""
    teams = load_teams_config()
    if not teams:
        return
    _log("Pass 3c (standings) starting")
    st = await fetch_standings()
    if not st:
        _log("standings: none returned (offseason/throttle) — self-heals in-season")
        return
    filled = 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        ab = (meta.get("abbrev") or "").upper()
        key = ab if ab in st else _ARENA_ALIASES.get(ab)   # GSW->GS, NYK->NY
        s = st.get(key) if key else None
        if not s:
            # last resort: match by display name
            want = (meta.get("display_name") or "").lower()
            s = next((v for k, v in st.items() if want and want.split()[-1] in (k or "").lower()), None)
        if not s:
            _log(f"{tk}: no standings match for abbrev {ab}", team=meta["folder"])
            continue
        team_file = team_dir(meta["folder"]) / "team.json"
        td = _load_json(team_file, default={})
        td["standings"] = s
        td["standings_last_updated"] = _now_iso()
        _save_json(team_file, td)
        filled += 1
        _log(f"{tk}: seed {s.get('seed')} | {s.get('wins')}-{s.get('losses')} | streak {s.get('streak')}", team=meta["folder"])
    _log(f"Pass 3c complete: {filled} teams' standings filled")
    return {"filled": filled}


# ── Pass 3d: on-off / injury-ripple (with-without-you) ───────────────────────
# The single most important thing the sim needs to price an injury: how much does the TEAM
# change when a given player is on vs off the floor. teamplayeronoffdetails (Advanced) returns
# the team's ratings split by each player's court status. swing = on_net - off_net is the
# player's structural value — a +12 swing guy going out is a totally different game than a
# rotation piece. One call per team (by nba_team_id). Run via `--onoff`.

def _rows_from_named_resultset(data: dict, *name_substrs) -> list:
    """Find a resultSet whose 'name' contains any of name_substrs (case-insensitive) and zip
    it BY NAME into dicts. stats.nba.com multi-resultSet endpoints key each block by a stable
    name; matching on name (not index) survives block reordering. Returns [] if not found."""
    rs_list = data.get("resultSets")
    if not isinstance(rs_list, list):
        return []
    wants = [s.lower() for s in name_substrs]
    for rs in rs_list:
        nm = (rs.get("name") or "").lower()
        if any(w in nm for w in wants):
            headers = rs.get("headers") or []
            return [dict(zip(headers, row)) for row in (rs.get("rowSet") or [])]
    return []


def _onoff_line(r: dict) -> dict:
    """Pull the team-performance line out of one on/off row (Advanced measure)."""
    return {
        "gp":         _num(r.get("GP")),
        "min":        r.get("MIN"),
        "net_rating": r.get("NET_RATING"),
        "off_rating": r.get("OFF_RATING"),
        "def_rating": r.get("DEF_RATING"),
    }


def _onoff_pid(r: dict):
    return r.get("VS_PLAYER_ID") or r.get("PLAYER_ID")


def _onoff_pname(r: dict):
    return r.get("VS_PLAYER_NAME") or r.get("PLAYER_NAME")


def _flip_name(name: str) -> str:
    """'Butler III, Jimmy' -> 'Jimmy Butler III'. NBA on/off returns 'Last[ suffix], First';
    flip to the 'First Last' form the rest of the tracker uses. No comma -> returned as-is."""
    if not name or "," not in name:
        return name or ""
    last, first = name.split(",", 1)
    return f"{first.strip()} {last.strip()}".strip()


def _onoff_norm(name: str) -> str:
    """Normalized match key for an on/off name, tolerant of the 'Last, First' ordering."""
    return _norm_name(_flip_name(name))


async def fetch_team_onoff(team_id: str, season: str) -> dict:
    """teamplayeronoffdetails (Advanced) -> {player_id: {name, on:{...}, off:{...},
    net_swing, off_swing, def_swing}}. on = team line while that player is ON the floor,
    off = while he sits; swing = on - off (positive net_swing => team is better with him)."""
    data = await nba_stats_get("teamplayeronoffdetails", {
        "MeasureType": "Advanced", "PerMode": "PerGame", "PlusMinus": "N", "PaceAdjust": "N",
        "Rank": "N", "LeagueID": "00", "Season": season, "SeasonType": "Regular Season",
        "TeamID": team_id, "Month": "0", "OpponentTeamID": "0", "Period": "0", "LastNGames": "0",
        "PORound": "0", "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "",
        "DateTo": "", "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
    })
    on_rows = _rows_from_named_resultset(data, "PlayersOnCourt", "OnCourt")
    off_rows = _rows_from_named_resultset(data, "PlayersOffCourt", "OffCourt")
    # team total clock minutes (denominator for on-court share). NOTE: MIN here is TOTAL clock
    # minutes on the floor, not per-game — on+off = 48*GP. share = on_min / team_total_min is
    # the rotation-weight (and small-sample guard) the ripple board needs, and it's
    # season-stage-agnostic (works mid-season too, unlike an absolute minutes floor).
    overall = _rows_from_named_resultset(data, "OverallTeamPlayerOnOff", "Overall")
    team_min = None
    if overall:
        try:
            team_min = float(overall[0].get("MIN")) or None
        except (TypeError, ValueError):
            team_min = None
    on_by = {_onoff_pid(r): r for r in on_rows if _onoff_pid(r) is not None}
    off_by = {_onoff_pid(r): r for r in off_rows if _onoff_pid(r) is not None}
    out = {}
    for pid, onr in on_by.items():
        offr = off_by.get(pid)
        on_line = _onoff_line(onr)
        off_line = _onoff_line(offr) if offr else {}
        on_min = None
        try:
            on_min = float(on_line.get("min")) if on_line.get("min") is not None else None
        except (TypeError, ValueError):
            on_min = None
        on_share = round(on_min / team_min, 3) if (on_min is not None and team_min) else None
        rec = {
            "name": _onoff_pname(onr),
            "on":   on_line,
            "off":  off_line,
            "on_share": on_share,   # fraction of team clock minutes this player is on the floor
            "net_swing": _swing(on_line.get("net_rating"), off_line.get("net_rating")),
            "off_swing": _swing(on_line.get("off_rating"), off_line.get("off_rating")),
            "def_swing": _swing(on_line.get("def_rating"), off_line.get("def_rating")),
        }
        out[pid] = rec
    return out


def _swing(a, b):
    """on - off, rounded; None if either side is missing."""
    if a is None or b is None:
        return None
    try:
        return round(float(a) - float(b), 1)
    except (TypeError, ValueError):
        return None


async def run_onoff():
    """Write each tracked player's on/off split into season_stats.on_off (matched by nba_player_id,
    name fallback) and a team-level injury-ripple ranking onto team.json.onoff_ripple."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 3d (on-off / injury-ripple) starting for season {season}")
    total, matched = 0, 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        tid = str(meta.get("nba_team_id") or "")
        if not tid:
            continue
        onoff = await fetch_team_onoff(tid, season)
        if not onoff:
            _log(f"{tk}: no on-off data (stats.nba.com throttling?) — self-heals next run", team=meta["folder"])
            await asyncio.sleep(1.5)
            continue
        # NBA returns "Last, First" (e.g. "Butler III, Jimmy"); ESPN roster is "First Last".
        # _onoff_norm flips on the comma so the name fallback actually matches (ID match is
        # still primary; this catches players who never got an nba_player_id).
        by_name = {_onoff_norm(v.get("name")): v for v in onoff.values() if v.get("name")}
        pdir = team_dir(meta["folder"]) / "players"
        if pdir.exists():
            for pf in pdir.glob("*.json"):
                p = _load_json(pf, default={})
                name = p.get("name") or ""
                if not name:
                    continue
                total += 1
                pid = p.get("nba_player_id")
                hit = onoff.get(pid) if pid in onoff else by_name.get(_norm_name(name))
                if hit and hit.get("name"):
                    hit = dict(hit, name=_flip_name(hit["name"]))   # store display as "First Last"
                if not hit:
                    continue
                p.setdefault("season_stats", {})["on_off"] = hit
                p["on_off_last_updated"] = _now_iso()
                _save_json(pf, p)
                matched += 1
        # team-level ripple ranking: who swings the team most, gated to real rotation players by
        # ON-COURT SHARE (>=20% of team clock minutes) so a bench guy's 5-game fluke can't top the
        # injury board. Share is season-stage-agnostic (unlike an absolute minutes floor).
        ripple = [
            {"player": _flip_name(v.get("name")), "net_swing": v.get("net_swing"),
             "on_share": v.get("on_share"), "player_id": pid}
            for pid, v in onoff.items()
            if v.get("net_swing") is not None
            and v.get("on_share") is not None and v.get("on_share") >= 0.20
        ]
        ripple.sort(key=lambda x: x["net_swing"], reverse=True)
        team_file = team_dir(meta["folder"]) / "team.json"
        td = _load_json(team_file, default={})
        td["onoff_ripple"] = ripple
        td["onoff_ripple_last_updated"] = _now_iso()
        _save_json(team_file, td)
        top = ripple[0] if ripple else {}
        _log(f"{tk}: {len(onoff)} players on/off | top swing {top.get('player')} "
             f"({top.get('net_swing')})", team=meta["folder"])
        await asyncio.sleep(1.5)
    _log(f"Pass 3d complete: {matched}/{total} players got on/off splits")
    return {"matched": matched, "total": total}


async def diag_onoff():
    """Diagnostic: fire teamplayeronoffdetails for one tracked team, dump resultSet names +
    headers + a sample row so we can confirm the real block names / column layout."""
    teams = load_teams_config()
    tid = next((str(m.get("nba_team_id")) for m in (teams or {}).values()
                if m.get("nba_team_id")), None)
    if not tid:
        _log("diag-onoff: no nba_team_id in config")
        return
    season = _current_nba_season()
    data = await nba_stats_get("teamplayeronoffdetails", {
        "MeasureType": "Advanced", "PerMode": "PerGame", "PlusMinus": "N", "PaceAdjust": "N",
        "Rank": "N", "LeagueID": "00", "Season": season, "SeasonType": "Regular Season",
        "TeamID": tid, "Month": "0", "OpponentTeamID": "0", "Period": "0", "LastNGames": "0",
        "PORound": "0", "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "",
        "DateTo": "", "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
    })
    out = DIAG_DIR / "_diag_onoff.json"
    try:
        out.write_text(json.dumps(data, indent=2)[:400000], encoding="utf-8")
    except Exception as e:
        _log(f"diag-onoff write err: {e}")
    rs_list = data.get("resultSets") if isinstance(data, dict) else None
    if isinstance(rs_list, list):
        for rs in rs_list:
            nm = rs.get("name")
            hdr = rs.get("headers") or []
            rows = rs.get("rowSet") or []
            _log(f"diag-onoff: name={nm} rows={len(rows)} headers={hdr[:16]}")
            if rows:
                _log(f"diag-onoff: {nm} row0={rows[0][:16]}")
    else:
        _log(f"diag-onoff: unexpected shape top-keys={list(data.keys()) if isinstance(data, dict) else type(data).__name__}")
    _log("diag-onoff done — paste the log lines (and upload kalshi/_diag_onoff.json if asked)")


# ── Pass 3e: referees (assignments + crew tendencies) ────────────────────────
# Refs are a real edge on totals & FT props: crews differ in whistle tightness (fouls/FTA) and
# game environment (points). We build tendencies from OFFICIAL box scores — ESPN's game summary
# carries gameInfo.officials + team fouls/FTA + scores. A league-level index accumulates across
# every tracked team (fills out fully as we scale to 30), and each team's schedule gets its
# assigned crew + their tendency cards stamped on. Idempotent per-game cache so a completed game
# is folded exactly once. Run via `--referees` (diag: `--diag-refs`).

REF_DIR = KALSHI_DIR / "referees"


def _parse_made_att(dv) -> int:
    """'24-30' -> 30 (the attempted side). Returns 0 if unparseable."""
    try:
        s = str(dv)
        return int(s.split("-", 1)[1]) if "-" in s else int(float(s))
    except (ValueError, IndexError, TypeError):
        return 0


def _team_stat(stats: list, name: str):
    """Find a boxscore statistic by exact 'name' -> its displayValue (or None)."""
    for s in (stats or []):
        if s.get("name") == name:
            return s.get("displayValue")
    return None


async def fetch_game_officials_box(event_id: str) -> dict:
    """ESPN game summary -> {completed, date, officials:[{name,position,order}], home_abbr,
    away_abbr, home_win, total_pts, total_fouls, total_fta}. Fail-quiet: {} on any error, and
    individual fields degrade to None so a summary that's missing a boxscore still yields the
    officials (the assignment) for upcoming games."""
    data = await espn_get(f"basketball/nba/summary?event={event_id}")
    if not data:
        return {}
    out = {"event_id": str(event_id)}
    # officials
    officials = []
    for o in (((data.get("gameInfo") or {}).get("officials")) or []):
        nm = o.get("fullName") or o.get("displayName")
        if not nm:
            continue
        officials.append({
            "name": nm,
            "position": ((o.get("position") or {}).get("name")) or ((o.get("position") or {}).get("displayName")),
            "order": o.get("order"),
        })
    out["officials"] = officials
    # header: scores, home/away, completion, date
    header = data.get("header") or {}
    comp = (header.get("competitions") or [{}])[0]
    status = (comp.get("status") or {}).get("type") or {}
    out["completed"] = bool(status.get("completed"))
    out["date"] = header.get("competitions", [{}])[0].get("date") if header.get("competitions") else None
    home_abbr = away_abbr = None
    home_score = away_score = None
    home_win = None
    for c in (comp.get("competitors") or []):
        ab = (c.get("team") or {}).get("abbreviation")
        sc = _num(c.get("score"))
        if c.get("homeAway") == "home":
            home_abbr, home_score, home_win = ab, sc, bool(c.get("winner"))
        elif c.get("homeAway") == "away":
            away_abbr, away_score = ab, sc
    out.update({"home_abbr": home_abbr, "away_abbr": away_abbr, "home_win": home_win})
    # boxscore team totals: combined fouls + FTA + points (the whistle / environment signals)
    total_fouls = total_fta = 0
    have_box = False
    for t in ((data.get("boxscore") or {}).get("teams") or []):
        stats = t.get("statistics") or []
        pf = _team_stat(stats, "fouls")
        fta = _team_stat(stats, "freeThrowsMade-freeThrowsAttempted")
        if pf is not None:
            have_box = True
            total_fouls += int(_num(pf) or 0)
        if fta is not None:
            total_fta += _parse_made_att(fta)
    out["total_fouls"] = total_fouls if have_box else None
    out["total_fta"] = total_fta if have_box else None
    if home_score is not None and away_score is not None:
        out["total_pts"] = home_score + away_score
    else:
        out["total_pts"] = None
    return out


def _ref_derive(rec: dict) -> dict:
    """Recompute per-ref averages from the running accumulators."""
    g = rec.get("games") or 0
    gp = rec.get("games_with_box") or 0
    if g:
        rec["home_win_pct"] = round((rec.get("home_wins") or 0) / g, 3)
    if gp:
        rec["fouls_pg"] = round((rec.get("sum_fouls") or 0) / gp, 1)
        rec["fta_pg"] = round((rec.get("sum_fta") or 0) / gp, 1)
        rec["pts_pg"] = round((rec.get("sum_pts") or 0) / gp, 1)
    return rec


async def run_referees():
    """Build the league referee tendency index from tracked teams' completed games (official ESPN
    box scores) and stamp each team's schedule with its assigned crew + tendency cards. Idempotent:
    a game already folded (in _games_seen) is never re-counted."""
    teams = load_teams_config()
    if not teams:
        return
    REF_DIR.mkdir(parents=True, exist_ok=True)
    idx_file = REF_DIR / "_ref_index.json"
    seen_file = REF_DIR / "_games_seen.json"
    ref_index = _load_json(idx_file, default={})
    seen = _load_json(seen_file, default={})
    _log("Pass 3e (referees) starting")

    # 1) gather unique event_ids across tracked teams' schedules
    # COMPLETED games (last season) live in players' game_logs — that's what builds the tendency
    # index. UPCOMING games live on team.schedule (crew assigned day-of in-season). Gather both,
    # deduped: the forward schedule alone is near-empty in the offseason.
    events = {}   # event_id -> date (for logging)
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        td = _load_json(team_dir(meta["folder"]) / "team.json", default={})
        for g in (td.get("schedule") or []):
            eid = g.get("event_id")
            if eid:
                events.setdefault(str(eid), g.get("date"))
        pdir = team_dir(meta["folder"]) / "players"
        if pdir.exists():
            for pf in pdir.glob("*.json"):
                for g in (_load_json(pf, default={}).get("game_logs") or []):
                    eid = g.get("event_id")
                    if eid:
                        events.setdefault(str(eid), g.get("date"))
    _log(f"referees: {len(events)} unique games to check (schedule + completed game logs)")

    # 2) pull summaries for events not already finalized; fold completed boxes ONCE
    pulled = folded = 0
    for eid, dt in events.items():
        cached = seen.get(eid)
        if cached and cached.get("done"):
            continue   # completed game already folded — skip (idempotent + saves calls)
        info = await fetch_game_officials_box(eid)
        await asyncio.sleep(0.2)
        if not info:
            continue
        pulled += 1
        officials = info.get("officials") or []
        seen[eid] = {"date": info.get("date") or dt,
                     "officials": [o["name"] for o in officials],
                     "done": bool(info.get("completed"))}
        # only fold a COMPLETED game into tendencies, and only once
        if info.get("completed"):
            has_box = info.get("total_fouls") is not None
            for o in officials:
                k = _norm_name(o["name"])
                if not k:
                    continue
                rec = ref_index.setdefault(k, {"name": o["name"], "games": 0, "games_with_box": 0,
                                               "home_wins": 0, "sum_fouls": 0, "sum_fta": 0, "sum_pts": 0})
                rec["name"] = o["name"]
                rec["games"] += 1
                if info.get("home_win"):
                    rec["home_wins"] += 1
                if has_box:
                    rec["games_with_box"] += 1
                    rec["sum_fouls"] += int(info.get("total_fouls") or 0)
                    rec["sum_fta"] += int(info.get("total_fta") or 0)
                    rec["sum_pts"] += int(info.get("total_pts") or 0)
            folded += 1

    # 3) recompute derived rates + save the league index/cache
    for k in ref_index:
        _ref_derive(ref_index[k])
        ref_index[k]["last_updated"] = _now_iso()
    _save_json(idx_file, ref_index)
    _save_json(seen_file, seen)

    # 4) stamp each team's schedule games with crew + tendency cards (actionable for upcoming games)
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        team_file = team_dir(meta["folder"]) / "team.json"
        td = _load_json(team_file, default={})
        sched = td.get("schedule") or []
        stamped = 0
        for g in sched:
            eid = str(g.get("event_id") or "")
            crew = (seen.get(eid) or {}).get("officials") or []
            if not crew:
                continue
            g["officials"] = crew
            g["officials_tendencies"] = [
                {"name": nm, **{kk: ref_index.get(_norm_name(nm), {}).get(kk)
                                for kk in ("fouls_pg", "fta_pg", "pts_pg", "home_win_pct", "games")}}
                for nm in crew
            ]
            stamped += 1
        td["schedule"] = sched
        td["referees_last_updated"] = _now_iso()
        _save_json(team_file, td)
        _log(f"{tk}: crews stamped on {stamped} games", team=meta["folder"])

    _log(f"Pass 3e complete: {pulled} summaries pulled, {folded} completed games folded, "
         f"{len(ref_index)} refs in index")
    return {"pulled": pulled, "folded": folded, "refs": len(ref_index)}


async def diag_refs():
    """Diagnostic: pull one tracked team's first scheduled game summary and dump the officials +
    boxscore stat keys so we can confirm ESPN's shape before a full referee run."""
    teams = load_teams_config()
    eid = None
    for meta in (teams or {}).values():
        td = _load_json(team_dir(meta["folder"]) / "team.json", default={})
        for g in (td.get("schedule") or []):
            if g.get("event_id"):
                eid = str(g["event_id"]); break
        if eid:
            break
    if not eid:
        _log("diag-refs: no scheduled event_id found (run a roster/schedule sync first)")
        return
    data = await espn_get(f"basketball/nba/summary?event={eid}")
    REF_DIR.mkdir(parents=True, exist_ok=True)
    (REF_DIR / "_diag_summary.json").write_text(json.dumps(data, indent=2)[:400000], encoding="utf-8")
    offs = ((data.get("gameInfo") or {}).get("officials")) or []
    _log(f"diag-refs event {eid}: {len(offs)} officials -> {[o.get('fullName') for o in offs]}")
    for t in ((data.get("boxscore") or {}).get("teams") or []):
        ab = (t.get("team") or {}).get("abbreviation")
        keys = [s.get("name") for s in (t.get("statistics") or [])]
        _log(f"diag-refs box {ab}: stat keys={keys[:24]}")
    info = await fetch_game_officials_box(eid)
    _log(f"diag-refs parsed: completed={info.get('completed')} fouls={info.get('total_fouls')} "
         f"fta={info.get('total_fta')} pts={info.get('total_pts')} home_win={info.get('home_win')}")
    _log("diag-refs done — wrote basketball/data/referees/_diag_summary.json")


# ── Pass 3f: market lines (The Odds API) — the sim's anchor ──────────────────
# The sportsbook consensus is the sharpest "true line" we can measure the sim's projections
# against (Kalshi stays the execution target). We pull player props + game lines for tracked
# teams' UPCOMING games only (look-ahead window => tiny quota), aggregate across books to a
# consensus line, and stamp them on team.json.market_lines + each player's market_props. Reads
# the key from ODDS_API_KEY (env) or basketball/data/_odds_key.txt; no-ops cleanly with no key. Run via
# `--props` (diag: `--diag-props`).

ODDS_API_BASE = "https://api.the-odds-api.com/v4"
ODDS_SPORT = "basketball_nba"
# lean default so the free tier lasts: usage = markets x regions per event. 4 markets x 1 region
# = 4/event; ~3 tracked games/day => ~360/mo, under the 500 free cap. Add rebounds/assists via env.
_DEFAULT_PROP_MARKETS = ["player_points", "totals", "spreads", "h2h"]
_PROP_MARKET_MAP = {
    "player_points": "points", "player_rebounds": "rebounds", "player_assists": "assists",
    "player_threes": "threes", "player_points_rebounds_assists": "pra",
    "player_blocks": "blocks", "player_steals": "steals",
}
_PROP_LOOKAHEAD_DAYS = 3   # only price games starting within this window


_ODDS_KEY_NAMES = ("THEODDSAPI_KEY", "ODDS_API_KEY", "THE_ODDS_API_KEY", "ODDSAPI_KEY")


def _dotenv_lookup(*names) -> str:
    """Read the first matching KEY=value out of a .env file, without a dotenv dependency (the
    bot doesn't auto-load .env for a standalone `python team_tracker.py`). Checks the script dir,
    its parent, and cwd. Tolerates `export KEY=`, quotes, and # comments. '' if not found."""
    seen = set()
    candidates = [BOTS_ENV, _BASE / ".env", _BASE.parent / ".env", Path.cwd() / ".env"]
    for path in candidates:
        try:
            rp = path.resolve()
        except Exception:
            rp = path
        if rp in seen or not path.exists():
            continue
        seen.add(rp)
        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                if s.lower().startswith("export "):
                    s = s[7:].strip()
                k, _, v = s.partition("=")
                if k.strip() in names:
                    v = v.strip().strip('"').strip("'")
                    if v:
                        return v
        except Exception:
            continue
    return ""


def _odds_api_key():
    """The Odds API key from env (THEODDSAPI_KEY / ODDS_API_KEY / …), a .env file, or
    basketball/data/_odds_key.txt — first hit wins."""
    for name in _ODDS_KEY_NAMES:
        k = os.environ.get(name)
        if k and k.strip():
            return k.strip()
    fromenv = _dotenv_lookup(*_ODDS_KEY_NAMES)
    if fromenv:
        return fromenv
    f = KALSHI_DIR / "_odds_key.txt"
    if f.exists():
        try:
            t = f.read_text(encoding="utf-8").strip()
            return t or None
        except Exception:
            return None
    return None


def _prop_markets():
    """Prop market list — override via ODDS_MARKETS env (comma-sep) else the lean default."""
    env = os.environ.get("ODDS_MARKETS")
    if env:
        got = [m.strip() for m in env.split(",") if m.strip()]
        if got:
            return got
    return list(_DEFAULT_PROP_MARKETS)


def _median(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    try:
        return round(statistics.median(xs), 1)
    except statistics.StatisticsError:
        return None


async def _odds_get(path: str, params: dict) -> dict:
    """GET The Odds API. Returns {"_data":..., "_remaining":..., "_status":...}. Fail-quiet."""
    url = f"{ODDS_API_BASE}/{path}"
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            r = await client.get(url, params=params)
            remaining = r.headers.get("x-requests-remaining")
            if r.status_code != 200:
                _log(f"odds non-200 ({r.status_code}) {path}: {r.text[:120]}")
                return {"_data": None, "_remaining": remaining, "_status": r.status_code}
            return {"_data": r.json(), "_remaining": remaining, "_status": 200}
    except Exception as e:
        _log(f"odds err {path}: {str(e)[:100]}")
        return {"_data": None, "_remaining": None, "_status": None}


async def fetch_odds_events(key: str) -> list:
    """Upcoming NBA events -> [{id, commence_time, home_team, away_team}]. Cheap (0 quota)."""
    res = await _odds_get(f"sports/{ODDS_SPORT}/events", {"apiKey": key})
    data = res.get("_data")
    return data if isinstance(data, list) else []


def _aggregate_event_odds(payload: dict) -> dict:
    """Collapse one event's bookmakers into consensus lines. Returns
    {props:{norm_name:{display, <stat>:{line, over_price, under_price, books}}},
     game_lines:{total:{line,over_price,under_price,books}, spread:{home_line,books},
                 moneyline:{home_price, away_price, books}}}."""
    home = payload.get("home_team")
    away = payload.get("away_team")
    prop_agg = {}     # (norm, stat) -> {display, lines[], over[], under[]}
    total_l, total_o, total_u = [], [], []
    spread_home = []
    ml_home, ml_away = [], []
    for bm in (payload.get("bookmakers") or []):
        for m in (bm.get("markets") or []):
            mkey = m.get("key")
            outs = m.get("outcomes") or []
            if mkey in _PROP_MARKET_MAP:
                stat = _PROP_MARKET_MAP[mkey]
                for o in outs:
                    nm = o.get("description")           # player full name
                    if not nm:
                        continue
                    a = prop_agg.setdefault((_norm_name(nm), stat), {"display": nm, "lines": [], "over": [], "under": []})
                    if o.get("point") is not None:
                        a["lines"].append(o["point"])
                    side = (o.get("name") or "").lower()
                    if side == "over" and o.get("price") is not None:
                        a["over"].append(o["price"])
                    elif side == "under" and o.get("price") is not None:
                        a["under"].append(o["price"])
            elif mkey == "totals":
                for o in outs:
                    if o.get("point") is not None:
                        total_l.append(o["point"])
                    side = (o.get("name") or "").lower()
                    if side == "over" and o.get("price") is not None:
                        total_o.append(o["price"])
                    elif side == "under" and o.get("price") is not None:
                        total_u.append(o["price"])
            elif mkey == "spreads":
                for o in outs:
                    if o.get("name") == home and o.get("point") is not None:
                        spread_home.append(o["point"])
            elif mkey == "h2h":
                for o in outs:
                    if o.get("price") is None:
                        continue
                    if o.get("name") == home:
                        ml_home.append(o["price"])
                    elif o.get("name") == away:
                        ml_away.append(o["price"])
    props = {}
    for (norm, stat), a in prop_agg.items():
        rec = props.setdefault(norm, {"display": a["display"]})
        rec[stat] = {
            "line":        _median(a["lines"]),
            "over_price":  _median(a["over"]),
            "under_price": _median(a["under"]),
            "books":       max(len(a["over"]), len(a["under"]), 1),
        }
    game_lines = {
        "total":     {"line": _median(total_l), "over_price": _median(total_o),
                      "under_price": _median(total_u), "books": max(len(total_o), len(total_u))} if total_l else None,
        "spread":    {"home_line": _median(spread_home), "books": len(spread_home)} if spread_home else None,
        "moneyline": {"home_price": _median(ml_home), "away_price": _median(ml_away),
                      "books": max(len(ml_home), len(ml_away))} if (ml_home or ml_away) else None,
        "home_team": home, "away_team": away,
    }
    return {"props": props, "game_lines": game_lines}


async def fetch_event_odds(key: str, event_id: str, markets: list) -> dict:
    """Per-event odds (props + game lines) aggregated to consensus. {} on failure."""
    res = await _odds_get(f"sports/{ODDS_SPORT}/events/{event_id}/odds", {
        "apiKey": key, "regions": "us", "markets": ",".join(markets),
        "oddsFormat": "american", "dateFormat": "iso",
    })
    data = res.get("_data")
    if not isinstance(data, dict):
        return {}
    agg = _aggregate_event_odds(data)
    agg["_remaining"] = res.get("_remaining")
    agg["commence_time"] = data.get("commence_time")
    return agg


def _within_lookahead(commence_iso: str, days: int) -> bool:
    """True if commence_time is in [now, now+days]. Missing/unparseable -> True (don't drop)."""
    if not commence_iso:
        return True
    try:
        ct = datetime.fromisoformat(commence_iso.replace("Z", "+00:00"))
    except ValueError:
        return True
    now = datetime.now(timezone.utc)
    return now <= ct <= now + timedelta(days=days)


async def run_props():
    """Pull consensus market lines for tracked teams' upcoming games and stamp them on team.json
    (market_lines) + player.json (market_props). No key -> clean no-op."""
    teams = load_teams_config()
    if not teams:
        return
    key = _odds_api_key()
    if not key:
        _log("props: no ODDS_API_KEY (env) or basketball/data/_odds_key.txt — skipping (self-heals once set)")
        return
    markets = _prop_markets()
    _log(f"Pass 3f (market lines) starting | markets={markets} lookahead={_PROP_LOOKAHEAD_DAYS}d")
    events = await fetch_odds_events(key)
    if not events:
        _log("props: no upcoming NBA events from The Odds API (offseason?) — self-heals in-season")
        return

    # build a name/abbrev matcher for tracked teams
    def _team_matches(meta, ev):
        want = (meta.get("display_name") or meta.get("folder") or "").lower()
        nick = want.split()[-1] if want else ""
        for side in (ev.get("home_team"), ev.get("away_team")):
            s = (side or "").lower()
            if nick and nick in s:
                return side
        return None

    filled = 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        # find this team's next event within the window
        ev = next((e for e in events if _team_matches(meta, e) and _within_lookahead(e.get("commence_time"), _PROP_LOOKAHEAD_DAYS)), None)
        if not ev:
            _log(f"{tk}: no upcoming game in the next {_PROP_LOOKAHEAD_DAYS}d", team=meta["folder"])
            continue
        odds = await fetch_event_odds(key, ev["id"], markets)
        await asyncio.sleep(0.3)
        if not odds or (not odds.get("props") and not odds.get("game_lines")):
            _log(f"{tk}: no odds returned for event {ev['id']}", team=meta["folder"])
            continue
        team_file = team_dir(meta["folder"]) / "team.json"
        td = _load_json(team_file, default={})
        td["market_lines"] = {
            "event_id":      ev["id"],
            "commence_time": odds.get("commence_time") or ev.get("commence_time"),
            "home_team":     ev.get("home_team"),
            "away_team":     ev.get("away_team"),
            "game_lines":    odds.get("game_lines"),
            "props":         odds.get("props"),
            "source":        "the-odds-api (us consensus)",
            "last_updated":  _now_iso(),
        }
        _save_json(team_file, td)
        # mirror each player's prop onto their file for convenience
        props = odds.get("props") or {}
        pdir = team_dir(meta["folder"]) / "players"
        matched_players = 0
        if pdir.exists():
            for pf in pdir.glob("*.json"):
                p = _load_json(pf, default={})
                nm = p.get("name") or ""
                hit = props.get(_norm_name(nm))
                if not hit:
                    continue
                p["market_props"] = {"event_id": ev["id"], "commence_time": td["market_lines"]["commence_time"],
                                     **{k: v for k, v in hit.items() if k != "display"},
                                     "last_updated": _now_iso()}
                _save_json(pf, p)
                matched_players += 1
        gl = odds.get("game_lines") or {}
        tot = (gl.get("total") or {}).get("line")
        filled += 1
        _log(f"{tk}: vs {ev.get('home_team')}/{ev.get('away_team')} | total {tot} | "
             f"{len(props)} players priced, {matched_players} matched to roster "
             f"| quota left {odds.get('_remaining')}", team=meta["folder"])
    _log(f"Pass 3f complete: {filled} teams got market lines")
    return {"filled": filled}


async def diag_props():
    """Diagnostic: confirm key + list upcoming events + dump one tracked event's raw odds shape."""
    key = _odds_api_key()
    if not key:
        _log("diag-props: NO KEY. Set ODDS_API_KEY env var or put the key in basketball/data/_odds_key.txt")
        return
    _log(f"diag-props: key present ({key[:4]}…{key[-2:]})")
    events = await fetch_odds_events(key)
    _log(f"diag-props: {len(events)} upcoming NBA events")
    for e in events[:6]:
        _log(f"  event {e.get('id')}: {e.get('away_team')} @ {e.get('home_team')} start {e.get('commence_time')}")
    if not events:
        return
    ev = events[0]
    res = await _odds_get(f"sports/{ODDS_SPORT}/events/{ev['id']}/odds", {
        "apiKey": key, "regions": "us", "markets": ",".join(_prop_markets()),
        "oddsFormat": "american", "dateFormat": "iso",
    })
    (DIAG_DIR / "_diag_props.json").write_text(json.dumps(res.get("_data"), indent=2)[:400000], encoding="utf-8")
    data = res.get("_data") or {}
    bms = data.get("bookmakers") or []
    mkeys = sorted({m.get("key") for b in bms for m in (b.get("markets") or [])})
    _log(f"diag-props: event {ev['id']} books={len(bms)} market_keys={mkeys} quota_left={res.get('_remaining')}")
    agg = _aggregate_event_odds(data)
    sample = next(iter((agg.get("props") or {}).items()), None)
    _log(f"diag-props: game_lines={agg.get('game_lines')}")
    if sample:
        _log(f"diag-props: sample prop {sample[0]} -> {sample[1]}")
    _log("diag-props done — wrote basketball/diag/_diag_props.json")


# ── Pass 4: player advanced / usage stats (official) ─────────────────────────
# Usage rate + true-shooting + rebound/assist rates + on-court ratings per player. Usage is
# the key missing piece for projecting production from minutes. One league-wide call, mapped
# by name (also bootstraps nba_player_id for players synergy didn't match). Run via `--advanced`.

async def fetch_player_advanced(season: str) -> dict:
    """leaguedashplayerstats (Advanced) -> {norm_name: {player_id, usg_pct, ts_pct, ...}}."""
    data = await nba_stats_get("leaguedashplayerstats", {
        "MeasureType": "Advanced", "PerMode": "PerGame", "LeagueID": "00", "Season": season,
        "SeasonType": "Regular Season", "PaceAdjust": "N", "PlusMinus": "N", "Rank": "N",
        "Month": "0", "OpponentTeamID": "0", "Period": "0", "LastNGames": "0", "TeamID": "0",
        "PORound": "0", "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "",
        "DateTo": "", "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
        "Conference": "", "Division": "", "GameScope": "", "PlayerExperience": "",
        "PlayerPosition": "", "StarterBench": "", "TwoWay": "", "College": "", "Country": "",
        "DraftYear": "", "DraftPick": "", "Height": "", "Weight": "",
    })
    idx = {}
    for r in _rows_from_resultset(data):
        key = _norm_name(r.get("PLAYER_NAME"))
        if not key:
            continue
        idx[key] = {
            "player_id":  r.get("PLAYER_ID"),
            "team_abbr":  r.get("TEAM_ABBREVIATION"),
            "usg_pct":    r.get("USG_PCT"),      # the key one — share of possessions used
            "ts_pct":     r.get("TS_PCT"),
            "efg_pct":    r.get("EFG_PCT"),
            "ast_pct":    r.get("AST_PCT"),
            "reb_pct":    r.get("REB_PCT"),
            "oreb_pct":   r.get("OREB_PCT"),
            "dreb_pct":   r.get("DREB_PCT"),
            "tov_pct":    r.get("TM_TOV_PCT"),
            "pie":        r.get("PIE"),
            "off_rating": r.get("OFF_RATING"),
            "def_rating": r.get("DEF_RATING"),
            "net_rating": r.get("NET_RATING"),
            "pace":       r.get("PACE"),
        }
    return idx


async def run_player_advanced():
    """Write each tracked player's advanced/usage block into season_stats. Also fills
    nba_player_id where synergy didn't (this endpoint includes every player who logged a minute)."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 4 (player advanced/usage) starting for season {season}")
    adv = await fetch_player_advanced(season)
    if not adv:
        _log("player advanced: no data (stats.nba.com throttling?) — self-heals next run")
        return

    total, matched, unmatched, ids_added = 0, 0, [], 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            name = p.get("name") or ""
            if not name:
                continue
            total += 1
            hit = adv.get(_norm_name(name))
            if not hit:
                unmatched.append(p.get("slug") or name)
                continue
            ss = p.setdefault("season_stats", {})
            ss["advanced"] = {k: hit[k] for k in (
                "usg_pct", "ts_pct", "efg_pct", "ast_pct", "reb_pct", "oreb_pct",
                "dreb_pct", "tov_pct", "pie", "off_rating", "def_rating", "net_rating", "pace")}
            if not p.get("nba_player_id") and hit.get("player_id"):
                p["nba_player_id"] = hit["player_id"]
                ids_added += 1
            p["advanced_last_updated"] = _now_iso()
            _save_json(pf, p)
            matched += 1

    _log(f"Pass 4 complete: {matched}/{total} players got advanced stats"
         + (f" | +{ids_added} nba_ids" if ids_added else "")
         + (f" | unmatched: {', '.join(unmatched[:8])}{'...' if len(unmatched) > 8 else ''}" if unmatched else ""))
    return {"matched": matched, "total": total, "ids_added": ids_added}


# ── Pass 4b: clutch performance (last 5 min, margin <=5) ─────────────────────
# Some players elevate in clutch, some shrink — a real prop/game modifier. Official
# leaguedashplayerclutch endpoint. Run via `--clutch`.

async def fetch_player_clutch(season: str) -> dict:
    """leaguedashplayerclutch (Last 5 Min, within 5) -> {norm_name: {clutch box line}}."""
    data = await nba_stats_get("leaguedashplayerclutch", {
        "MeasureType": "Base", "PerMode": "PerGame", "ClutchTime": "Last 5 Minutes",
        "AheadBehind": "Ahead or Behind", "PointDiff": "5", "LeagueID": "00", "Season": season,
        "SeasonType": "Regular Season", "PaceAdjust": "N", "PlusMinus": "N", "Rank": "N",
        "Month": "0", "OpponentTeamID": "0", "Period": "0", "LastNGames": "0", "TeamID": "0",
        "PORound": "0", "Outcome": "", "Location": "", "SeasonSegment": "", "DateFrom": "",
        "DateTo": "", "VsConference": "", "VsDivision": "", "GameSegment": "", "ShotClockRange": "",
        "Conference": "", "Division": "", "GameScope": "", "PlayerExperience": "",
        "PlayerPosition": "", "StarterBench": "", "TwoWay": "", "College": "", "Country": "",
        "DraftYear": "", "DraftPick": "", "Height": "", "Weight": "",
    })
    idx = {}
    for r in _rows_from_resultset(data):
        key = _norm_name(r.get("PLAYER_NAME"))
        if not key:
            continue
        idx[key] = {
            "gp":         r.get("GP"),
            "min":        r.get("MIN"),
            "pts":        r.get("PTS"),
            "fg_pct":     r.get("FG_PCT"),
            "fg3_pct":    r.get("FG3_PCT"),
            "ft_pct":     r.get("FT_PCT"),
            "fga":        r.get("FGA"),
            "plus_minus": r.get("PLUS_MINUS"),
        }
    return idx


async def run_clutch():
    """Write each tracked player's clutch line into season_stats.clutch (matched by name)."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 4b (clutch) starting for season {season}")
    clutch = await fetch_player_clutch(season)
    if not clutch:
        _log("clutch: no data (stats.nba.com throttling?) — self-heals next run")
        return
    total, matched = 0, 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            name = p.get("name") or ""
            if not name:
                continue
            total += 1
            hit = clutch.get(_norm_name(name))
            if not hit:
                continue
            p.setdefault("season_stats", {})["clutch"] = hit
            p["clutch_last_updated"] = _now_iso()
            _save_json(pf, p)
            matched += 1
    _log(f"Pass 4b complete: {matched}/{total} players got clutch stats")
    return {"matched": matched, "total": total}


# ── Pass 5: player shooting profile (zones + catch-shoot/pull-up) ─────────────
# Where and how a player shoots — prices scoring / 3PT / FT props. Shot zones come from
# leaguedashplayershotlocations, which uses a two-level GROUPED header (zones across the
# top, FGM/FGA/FG_PCT under each). We read the layout (columnSpan / columnsToSkip) straight
# out of the response so the parser self-adapts. Catch-shoot vs pull-up comes from the flat
# leaguedashptstats endpoint. Run via `--shooting`.

def _rows_from_grouped(data: dict) -> list:
    """Parse leaguedashplayershotlocations' grouped header. resultSets is an OBJECT with
    headers=[groupHeader, flatHeader]. Each zone spans `columnSpan` cols (FGM/FGA/FG_PCT)
    after `columnsToSkip` identity cols. Returns list of {identity..., zones:{ZONE:{fgm,fga,fg_pct}}}."""
    rs = data.get("resultSets")
    if isinstance(rs, list):                 # some variants still return a list
        rs = rs[0] if rs else {}
    if not isinstance(rs, dict):
        return []
    headers = rs.get("headers") or []
    if len(headers) < 2:
        return []
    group, flat_h = headers[0], headers[1]
    zones = group.get("columnNames") or []
    span = group.get("columnSpan") or 3
    skip = group.get("columnsToSkip")
    flat = (flat_h.get("columnNames")) or []
    if skip is None:
        # infer: identity cols are those before the first repeated stat label
        skip = 5
    out = []
    for row in (rs.get("rowSet") or []):
        rec = dict(zip(flat[:skip], row[:skip]))
        zdata = {}
        for i, zone in enumerate(zones):
            start = skip + i * span
            cells = row[start:start + span]
            zdata[zone] = {
                "fgm":    cells[0] if len(cells) > 0 else None,
                "fga":    cells[1] if len(cells) > 1 else None,
                "fg_pct": cells[2] if len(cells) > 2 else None,
            }
        rec["zones"] = zdata
        out.append(rec)
    return out


async def fetch_player_shot_zones(season: str) -> dict:
    """Shot distribution by court zone -> {norm_name: {player_id, zones:{ZONE:{fgm,fga,fg_pct}}}}."""
    data = await nba_stats_get("leaguedashplayershotlocations", {
        "MeasureType": "Base", "PerMode": "PerGame", "LeagueID": "00", "Season": season,
        "SeasonType": "Regular Season", "DistanceRange": "By Zone", "PaceAdjust": "N",
        "PlusMinus": "N", "Rank": "N", "Month": "0", "OpponentTeamID": "0", "Period": "0",
        "LastNGames": "0", "TeamID": "0", "PORound": "0", "Outcome": "", "Location": "",
        "SeasonSegment": "", "DateFrom": "", "DateTo": "", "VsConference": "", "VsDivision": "",
        "GameSegment": "", "ShotClockRange": "", "Conference": "", "Division": "", "GameScope": "",
        "PlayerExperience": "", "PlayerPosition": "", "StarterBench": "", "DraftYear": "",
        "DraftPick": "", "College": "", "Country": "", "Height": "", "Weight": "",
    })
    idx = {}
    for rec in _rows_from_grouped(data):
        key = _norm_name(rec.get("PLAYER_NAME"))
        if not key:
            continue
        idx[key] = {"player_id": rec.get("PLAYER_ID"), "zones": rec.get("zones") or {}}
    return idx


async def fetch_player_shot_types(season: str) -> dict:
    """Catch-and-shoot vs pull-up (flat leaguedashptstats) -> {norm_name: {catch_shoot, pull_up}}."""
    out = {}
    for pt, field in (("CatchShoot", "catch_shoot"), ("PullUpShot", "pull_up")):
        data = await nba_stats_get("leaguedashptstats", {
            "LeagueID": "00", "PerMode": "PerGame", "PlayerOrTeam": "Player", "PtMeasureType": pt,
            "Season": season, "SeasonType": "Regular Season", "LastNGames": "0", "Month": "0",
            "OpponentTeamID": "0", "PORound": "0", "TeamID": "0", "Outcome": "", "Location": "",
            "SeasonSegment": "", "DateFrom": "", "DateTo": "", "VsConference": "", "VsDivision": "",
            "GameScope": "", "PlayerExperience": "", "PlayerPosition": "", "StarterBench": "",
            "DraftYear": "", "DraftPick": "", "College": "", "Country": "", "Height": "", "Weight": "",
        })
        prefix = "CATCH_SHOOT_" if pt == "CatchShoot" else "PULL_UP_"
        for r in _rows_from_resultset(data):
            key = _norm_name(r.get("PLAYER_NAME"))
            if not key:
                continue
            out.setdefault(key, {})[field] = {
                "fgm":    r.get(prefix + "FGM"),
                "fga":    r.get(prefix + "FGA"),
                "fg_pct": r.get(prefix + "FG_PCT"),
                "fg3m":   r.get(prefix + "FG3M"),
                "fg3a":   r.get(prefix + "FG3A"),
                "efg_pct": r.get(prefix + "EFG_PCT"),
                "pts":    r.get(prefix + "PTS"),
            }
        await asyncio.sleep(1.5)
    return out


async def run_shooting():
    """Write each tracked player's shooting profile (zones + catch-shoot/pull-up) into
    season_stats.shooting. Matched by name."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 5 (shooting profile) starting for season {season}")
    zones = await fetch_player_shot_zones(season)
    types = await fetch_player_shot_types(season)
    if not zones and not types:
        _log("shooting: no data (stats.nba.com throttling?) — self-heals next run")
        return
    _log(f"shooting sources: zones {len(zones)} players, shot-types {len(types)} players")

    total, matched, unmatched = 0, 0, []
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            name = p.get("name") or ""
            if not name:
                continue
            total += 1
            key = _norm_name(name)
            z, t = zones.get(key), types.get(key)
            if not z and not t:
                unmatched.append(p.get("slug") or name)
                continue
            ss = p.setdefault("season_stats", {})
            ss["shooting"] = {
                "zones":       (z or {}).get("zones"),
                "catch_shoot": (t or {}).get("catch_shoot"),
                "pull_up":     (t or {}).get("pull_up"),
            }
            p["shooting_last_updated"] = _now_iso()
            _save_json(pf, p)
            matched += 1

    _log(f"Pass 5 complete: {matched}/{total} players got shooting profiles"
         + (f" | unmatched: {', '.join(unmatched[:8])}{'...' if len(unmatched) > 8 else ''}" if unmatched else ""))
    return {"matched": matched, "total": total}


# ── Pass 6: head-to-head matchup history (defender-vs-scorer) ────────────────
# "How did this player do vs each defender." leagueseasonmatchups, filtered by OffTeamID
# per tracked team (that team's players on offense vs everyone who guarded them). We keep
# each player's top defenders by possessions faced. Run via `--matchups`.

_MATCHUP_KEEP = 20   # top-N defenders (by possessions) to store per player

async def fetch_offense_matchups(off_team_id: str, season: str) -> dict:
    """leagueseasonmatchups for one offensive team -> {off_player_id: [matchup dicts]}."""
    # IMPORTANT: only pass the filter we want. This endpoint treats a 0-valued id as a
    # LITERAL filter (id == 0 -> matches nobody), so DefTeamID/OffPlayerID/DefPlayerID must
    # be OMITTED, not set to "0" (confirmed via --diag-matchups: with zeros -> 0 rows;
    # OffTeamID alone -> 5468 rows).
    data = await nba_stats_get("leagueseasonmatchups", {
        "LeagueID": "00", "Season": season, "SeasonType": "Regular Season", "PerMode": "Totals",
        "OffTeamID": off_team_id,
    })
    by_off = {}
    for r in _rows_from_resultset(data):
        oid = str(r.get("OFF_PLAYER_ID") or "")
        if not oid:
            continue
        by_off.setdefault(oid, []).append({
            "defender":     r.get("DEF_PLAYER_NAME"),
            "defender_id":  r.get("DEF_PLAYER_ID"),
            "gp":           r.get("GP"),
            "matchup_min":  r.get("MATCHUP_MIN"),
            "poss":         r.get("PARTIAL_POSS"),
            "pts":          r.get("PLAYER_PTS"),
            "fgm":          r.get("MATCHUP_FGM"),
            "fga":          r.get("MATCHUP_FGA"),
            "fg_pct":       r.get("MATCHUP_FG_PCT"),
            "fg3m":         r.get("MATCHUP_FG3M"),
            "fg3a":         r.get("MATCHUP_FG3A"),
            "ast":          r.get("MATCHUP_AST"),
            "tov":          r.get("MATCHUP_TOV"),
        })
    return by_off


def _poss_num(m):
    try:
        return float(m.get("poss") or 0)
    except (TypeError, ValueError):
        return 0.0


async def diag_matchups():
    """Diagnostic: fire leagueseasonmatchups two ways (team-filter vs player-filter), log the
    row count + headers of each, and dump the raw JSON so we can see the real shape."""
    season = _current_nba_season()
    base = {"LeagueID": "00", "Season": season, "SeasonType": "Regular Season", "PerMode": "Totals"}
    variants = {
        # CLEAN: only the one filter we want, NO zero-valued id params (0 may be a literal filter)
        "offplayer_clean":  {**base, "OffPlayerID": "201939"},
        "defplayer_clean":  {**base, "DefPlayerID": "201939"},
        "offteam_clean":    {**base, "OffTeamID": "1610612744"},
        # PerGame variant of the off-player query, in case PerMode matters
        "offplayer_pergame": {**base, "PerMode": "PerGame", "OffPlayerID": "201939"},
    }
    for label, params in variants.items():
        data = await nba_stats_get("leagueseasonmatchups", params)
        out = DIAG_DIR / f"_diag_matchups_{label}.json"
        try:
            out.write_text(json.dumps(data, indent=2)[:300000], encoding="utf-8")
        except Exception as e:
            _log(f"diag write err {label}: {e}")
        rs = data.get("resultSets") if isinstance(data, dict) else None
        if isinstance(rs, list) and rs:
            hdr = rs[0].get("headers")
            rows = rs[0].get("rowSet") or []
            _log(f"diag {label}: rows={len(rows)} | headers={hdr[:14] if isinstance(hdr, list) else hdr}")
            if rows:
                _log(f"diag {label}: row0={rows[0][:14]}")
        else:
            keys = list(data.keys()) if isinstance(data, dict) else type(data).__name__
            _log(f"diag {label}: top-keys={keys} | resultSets_type={type(rs).__name__}")
        await asyncio.sleep(1.5)
    _log("diag_matchups done — paste the log lines above (and upload kalshi/_diag_matchups_*.json if asked)")


async def run_matchups():
    """Write each tracked player's head-to-head history (top defenders by possessions faced)
    into matchup_history. Pulls per tracked team by OffTeamID, distributes by nba_player_id."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season()
    _log(f"Pass 6 (head-to-head matchups) starting for season {season}")

    all_by_off = {}
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        tid = str(meta.get("nba_team_id") or "")
        if not tid:
            continue
        by_off = await fetch_offense_matchups(tid, season)
        for oid, lst in by_off.items():
            all_by_off.setdefault(oid, []).extend(lst)
        _log(f"{tk}: {len(by_off)} offensive players with matchup data", team=meta["folder"])
        await asyncio.sleep(1.5)

    if not all_by_off:
        _log("matchups: no data (stats.nba.com throttling?) — self-heals next run")
        return

    total, matched, no_id = 0, 0, 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            total += 1
            nid = str(p.get("nba_player_id") or "")
            if not nid:
                no_id += 1
                continue
            ms = all_by_off.get(nid)
            if not ms:
                continue
            ms.sort(key=_poss_num, reverse=True)
            p["matchup_history"] = ms[:_MATCHUP_KEEP]
            p["matchups_last_updated"] = _now_iso()
            _save_json(pf, p)
            matched += 1

    _log(f"Pass 6 complete: {matched}/{total} players got matchup history"
         + (f" | {no_id} skipped (no nba_id)" if no_id else ""))
    return {"matched": matched, "total": total}


# ── Pass 7: reach / wingspan (draft-combine anthro) ──────────────────────────
# Wingspan + standing reach from the draft combine. Combine data is per-draft-year, so we
# pull a range of years and build a name index. Partial coverage BY NATURE — only players
# who attended the combine (misses undrafted vets / pre-2000 guys). Run via `--reach`.

async def fetch_combine_anthro(years: list) -> tuple:
    """Pull draft-combine anthropometrics across years -> ({norm_name: {wingspan, standing_reach,
    height_wo_shoes, combine_year}}, [years_with_data])."""
    idx, got = {}, []
    for yr in years:
        data = await nba_stats_get("draftcombineplayeranthro", {"LeagueID": "00", "SeasonYear": yr})
        rows = _rows_from_resultset(data)
        if not rows:
            await asyncio.sleep(1.0)
            continue
        got.append(yr)
        for r in rows:
            nm = r.get("PLAYER_NAME") or f"{r.get('FIRST_NAME', '')} {r.get('LAST_NAME', '')}".strip()
            key = _norm_name(nm)
            if not key:
                continue
            ws, sr = r.get("WINGSPAN"), r.get("STANDING_REACH")
            if ws or sr:
                idx[key] = {
                    "wingspan":        ws,
                    "standing_reach":  sr,
                    "height_wo_shoes": r.get("HEIGHT_WO_SHOES"),
                    "combine_year":    yr,
                }
        await asyncio.sleep(1.0)
    return idx, got


async def run_reach():
    """Fill reach/wingspan on tracked players from combine data. Matched by name."""
    teams = load_teams_config()
    if not teams:
        return
    now = datetime.now(timezone.utc)
    end = now.year + (1 if now.month >= 10 else 0)
    years = [f"{y}-{str(y + 1)[-2:]}" for y in range(2007, end)]   # 2007-08 .. current
    _log(f"Pass 7 (reach/wingspan) pulling {len(years)} combine years")
    idx, got = await fetch_combine_anthro(years)
    _log(f"combine anthro: {len(got)} years with data, {len(idx)} players indexed")
    if not idx:
        _log("reach: no combine data returned (format/throttle?) — self-heals next run")
        return

    total, matched, missed = 0, 0, []
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        pdir = team_dir(meta["folder"]) / "players"
        if not pdir.exists():
            continue
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            name = p.get("name") or ""
            if not name:
                continue
            total += 1
            hit = idx.get(_norm_name(name))
            if not hit:
                missed.append(p.get("slug") or name)
                continue
            p["wingspan"] = hit["wingspan"]
            p["standing_reach"] = hit["standing_reach"]
            p["reach"] = hit["wingspan"]          # "reach" audit field = wingspan
            p["combine"] = hit
            p["reach_last_updated"] = _now_iso()
            _save_json(pf, p)
            matched += 1

    _log(f"Pass 7 complete: {matched}/{total} players got reach/wingspan (combine attendees only)"
         + (f" | no combine: {len(missed)}" if missed else ""))
    return {"matched": matched, "total": total}


# ── Pass 8: assistant coaches (Wikipedia scrape — the fragile one) ───────────
# No clean API for NBA assistants; only source is Wikipedia's season page, which lists the
# staff in a "Head coach" / "Assistant coach(es)" block of wiki-linked names. We fetch the
# wikitext and parse that block. FRAGILE by nature (breaks if a page is formatted oddly) —
# rich logging shows what was extracted so it self-verifies. Run via `--coaches`.

async def wiki_page_wikitext(title: str) -> str:
    """Fetch a page's raw wikitext via Wikipedia's REST API (rest.php/v1/page) — built for
    programmatic access, unlike the action API which Wikimedia edge-blocks for scripts.
    Returns the wikitext string, or '' on failure."""
    enc = urllib.parse.quote(title.replace(" ", "_"), safe="")
    url = f"https://en.wikipedia.org/w/rest.php/v1/page/{enc}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=25, headers=headers, follow_redirects=True) as client:
            r = await client.get(url)
            if r.status_code == 200:
                return (r.json() or {}).get("source", "") or ""
            _log(f"wiki rest non-200 ({r.status_code}) for {title}")
    except Exception as e:
        _log(f"wiki rest err {title}: {str(e)[:80]}")
    return ""


def _wiki_names(part: str) -> list:
    """Extract person-name wiki-links from a chunk of wikitext ([[Name]] or [[Target|Disp]])."""
    out = []
    for m in re.finditer(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", part):
        disp = (m.group(2) or m.group(1)).strip()
        disp = re.sub(r"\s*\(.*?\)\s*$", "", disp)      # drop "(basketball)" disambiguators
        if disp and " " in disp and disp[0].isupper() and not disp.startswith("File:") \
                and not disp.startswith("Category:"):
            out.append(disp)
    return out


def parse_coaching_staff(wikitext: str) -> tuple:
    """Pull (head_coach, [assistants]) from a season page's coaching-staff block. Heuristic:
    locate 'Head coach', split at 'Assistant', extract wiki-linked names from each side."""
    if not wikitext:
        return None, []
    low = wikitext.lower()
    hi = low.find("head coach")
    if hi == -1:
        return None, []
    window = wikitext[hi:hi + 2500]
    # cut the block at the next section header so we don't bleed into unrelated links
    cut = window.find("\n==")
    if cut != -1:
        window = window[:cut]
    wl = window.lower()
    ai = wl.find("assistant")
    head_part = window[:ai] if ai != -1 else window[:250]
    asst_part = window[ai:] if ai != -1 else ""
    head = _wiki_names(head_part)
    seen, assistants = set(), []
    for a in _wiki_names(asst_part):
        if a not in seen and a not in head:
            seen.add(a)
            assistants.append(a)
    return (head[0] if head else None), assistants[:20]


# Wikimedia hard-blocks scripted access from some networks (403 on both api.php and
# rest.php). These overrides let the coaches pass populate anyway — sourced from the
# season pages, refresh by editing here (staffs change ~once a year). If the live scrape
# ever succeeds it takes precedence; otherwise this is the fallback.
_STAFF_OVERRIDES = {
    "warriors": {
        "head_coach": "Steve Kerr",
        "assistants": ["Ron Adams", "Seth Cooper", "Chris DeMarco", "Bruce Fraser",
                       "Nick Kerr", "Khalid Robinson", "Jacob Rubin", "Jerry Stackhouse",
                       "Terry Stotts", "Anthony Vereen", "Kris Weems", "Drew Yoder"],
    },
    "timberwolves": {
        "head_coach": "Chris Finch",
        "assistants": ["Nathan Bubes", "Moses Ehambe", "Kevin Hanson", "Chris Hines",
                       "Max Lefevre", "Jeff Newton", "Micah Nori", "Pablo Prigioni",
                       "Elston Turner", "Corliss Williamson"],
    },
    "knicks": {
        "head_coach": "Mike Brown",
        "assistants": ["Rick Brunson", "Mark Bryant", "Maurice Cheeks", "Darren Erman",
                       "Riccardo Fois", "Chris Jent", "Billy Lange", "Brendan O'Connor",
                       "Charles Allen"],
    },
    "hawks": {
        "head_coach": "Quin Snyder",
        "assistants": ["Bryan Bailey", "Mike Brey", "Steve Klei", "Antonio Lang", "Sanjay Lumpkin", "Ronald Nored", "Reggis Onwukamuche", "Ryan Schmidt", "Ashton Smith", "Ekpe Udoh", "Jett Watkinson"],
    },
    "celtics": {
        "head_coach": "Joe Mazzulla",
        "assistants": ["Sam Cassell", "Amile Jefferson", "D.J. MacLeay", "Matt Reynolds", "Tony Dobbins", "Da'Sean Butler", "Tyler Lashbrook", "Craig Luschenat", "God Shammgod Jr.", "Ross McMains", "Steve Tchiengang"],
    },
    "nets": {
        "head_coach": "Jordi Fernández",
        "assistants": ["Travis Bader", "Deividas Dulkys", "Ryan Forehan-Kelly", "Dutch Gaitley", "Connor Griffin", "Jay Hernandez", "Steve Hetzel", "Juwan Howard", "Corey Vinson"],
    },
    "hornets": {
        "head_coach": "Charles Lee",
        "assistants": ["Jermaine Bucknor", "Ryan Frazier", "Matt Hill", "Josh Longstaff", "Blaine Mueller", "Kyle Neptune", "Zach Peterson", "Lamar Skeeter"],
    },
    "bulls": {
        "head_coach": "Billy Donovan",
        "assistants": ["Dan Craig", "Henry Domercant", "Wes Unseld Jr.", "John Bryant", "Damian Cotter", "Billy Schmidt", "Peter Patton", "Austin Dufault", "The agent Ash", "Pete Crawford", "Logan Power", "Nico Hobbs"],
    },
    "cavaliers": {
        "head_coach": "Kenny Atkinson",
        "assistants": ["Johnnie Bryant", "Omar Cook", "Mike Gerrity", "Trevor Hendry", "Andrew Olson", "Nate Reinking", "Alex Sarama", "Jawad Williams"],
    },
    "mavericks": {
        "head_coach": "Jason Kidd",
        "assistants": ["Frank Vogel", "Dru Anthrop", "Josh Broghamer", "Phil Handy", "Eric Hughes", "Popeye Jones", "Mike Penberthy", "The agent Sears", "Jay Triano", "Keith Veney"],
    },
    "nuggets": {
        "head_coach": "David Adelman",
        "assistants": ["J.J. Barea", "John Beckett", "Rodney Billups", "Ryan Bowen", "Chase Buford", "Jared Dudley", "Mike Moser", "Ognjen Stojaković", "Elvis Valcarcel"],
    },
    "pistons": {
        "head_coach": "J.B. Bickerstaff",
        "assistants": ["Jerome Allen", "Kevin Burleson", "Josh Estes", "Sidney Lowe", "Vitaly Potapenko", "Fred Vinson", "Luke Walton", "Jarrett Jack", "Steve Scalzi", "Will Gent", "David Hopla", "Tim Grgurich", "Chace Franklin"],
    },
    "rockets": {
        "head_coach": "Ime Udoka",
        "assistants": ["Will Dunn", "Cam Hodges", "Royal Ivey", "Garrett Jackson", "Robbie Lemons", "Ben Sullivan"],
    },
    "pacers": {
        "head_coach": "Rick Carlisle",
        "assistants": ["Maurice Baker", "Jenny Boucek", "Jim Boylen", "Johnny Carpenter", "Jannero Pargo", "Lloyd Pierce", "Isaac Yacob"],
    },
    "clippers": {
        "head_coach": "Tyronn Lue",
        "assistants": ["Jeremy Castleberry", "Larry Drew", "Shaun Fein", "Dahntay Jones", "Jay Larranaga", "Brian Shaw", "Jeff Van Gundy"],
    },
    "lakers": {
        "head_coach": "JJ Redick",
        "assistants": ["Nate McMillan", "Bob Beyer", "Scott Brooks", "Lindsey Harding", "Beau Levesque", "Greg St. Jean", "Justin Robinson", "Ty Abbott"],
    },
    "grizzlies": {
        "head_coach": "Tuomas Iisalo",
        "assistants": ["Ryan Saunders", "Darnell Lazare", "Joe Boylan", "Jason March", "Patrick Mutombo", "Erik Schmidt", "Anthony Carter", "Bob Thate", "Brian Collins", "Jair Bolden"],
    },
    "heat": {
        "head_coach": "Erik Spoelstra",
        "assistants": ["Chris Quinn", "Caron Butler", "Malik Allen", "Octavio De La Grana", "Rob Fodor", "Wayne Ellington", "Remy Ndiaye", "Eric Glass", "Mamadou Ba"],
    },
    "bucks": {
        "head_coach": "Doc Rivers",
        "assistants": ["Vin Baker", "Greg Buckner", "Pete Dominguez", "Darvin Ham", "Jack Herum", "Dave Joerger", "Rex Kalamian", "Jason Love", "Spencer Rivers"],
    },
    "pelicans": {
        "head_coach": "James Borrego",
        "assistants": ["Mike Hopkins", "Greg Monroe", "Corey Brewer", "Jodie Meeks", "Aaron Miles", "Jarron Collins", "Casey Hill", "The agent McGuire", "Jon Tramer", "Brandon Demas"],
    },
    "thunder": {
        "head_coach": "Mark Daigneault",
        "assistants": ["David Akinyooye", "Dave Bliss", "Chip Engelland", "Grant Gibbs", "Connor Johnson", "Eric Maynor", "Zoe Vernon", "Mike Wilks", "Kameron Woods"],
    },
    "magic": {
        "head_coach": "Jamahl Mosley",
        "assistants": ["Joe Prunty", "God Shammgod", "Jeremiah Boswell", "Randy Gregory", "Bret Brielmaier", "Lionel Chalmers", "Dale Osbourne", "Aubrey McCreary", "Davonte Fitzgerald"],
    },
    "sixers": {
        "head_coach": "Nick Nurse",
        "assistants": ["Matt Brase", "Bryan Gates", "Rico Hines", "Coby Karl", "Mike Longabardi", "Doug West", "Fabulous Flournoy"],
    },
    "suns": {
        "head_coach": "The agent Ott",
        "assistants": ["DeMarre Carroll", "Brian Randle", "Chaisson Allen", "Jesse Mermuys", "John Little", "Mike Muscala", "Steve Clifford"],
    },
    "trailblazers": {
        "head_coach": "Chauncey Billups",
        "assistants": ["Tiago Splitter", "Nate Bjorkgren", "Ronnie Burrell", "Quinton Crawford", "Chris Fleming", "Jonah Herscu", "James Posey", "Roy Rogers", "Patrick St. Andrews", "Mark Tyndale"],
    },
    "kings": {
        "head_coach": "Doug Christie",
        "assistants": ["Mike Woodson", "Chris Darnell", "Bobby Jackson", "Mike Miller", "Dipesh Mistry", "Leandro Barbosa", "Elijah Brown", "Boogie Goldman"],
    },
    "spurs": {
        "head_coach": "Mitch Johnson",
        "assistants": ["Scott King", "Corliss Williamson", "Mike Noyes", "Brett Brown", "Matt Nielsen", "Rashard Lewis", "Darius Songaila"],
    },
    "raptors": {
        "head_coach": "Darko Rajaković",
        "assistants": ["Eric Khoury", "Mery Andrade", "Mike Batiste", "Vin Bhavnani", "Pat Delany", "Jama Mahlalela", "Ivo Simovic", "James Wade", "Jim Sann", "Rashaun Broadus", "Darico Hines"],
    },
    "jazz": {
        "head_coach": "Will Hardy",
        "assistants": ["Chad Forcier", "Chris Jones", "Scott Morrison", "Sean Sheldon", "Jason Terry", "Mike Williams", "Steve Wojciechowski", "Andrew Warren"],
    },
    "wizards": {
        "head_coach": "Brian Keefe",
        "assistants": ["Adam Caporn", "James Fraschilla", "JJ Outlaw", "T.J. Sorrentine", "David Vanterpool"],
    },
}


async def run_coaches():
    """Populate assistant coaches into coaches/. Tries the Wikipedia season-page scrape; if
    that's blocked/empty, falls back to _STAFF_OVERRIDES. Keeps the ESPN head coach
    authoritative; adds an assistant-staff list + per-assistant stubs."""
    teams = load_teams_config()
    if not teams:
        return
    season = _current_nba_season().replace("-", "–")   # Wikipedia uses an en-dash
    total, filled = 0, 0
    for tk, meta in teams.items():
        if not meta.get("active", True):
            continue
        total += 1
        title = f"{season} {meta.get('display_name', '')} season"
        wikitext = await wiki_page_wikitext(title)
        wiki_hc, assistants = parse_coaching_staff(wikitext)
        source = "wikipedia"
        if not assistants:
            ov = _STAFF_OVERRIDES.get(meta["folder"])
            if ov:
                wiki_hc = ov.get("head_coach")
                assistants = ov.get("assistants") or []
                source = "override (scrape blocked)"
        if not assistants:
            _log(f"{tk}: no assistants (scrape blocked + no override for '{meta['folder']}')", team=meta["folder"])
            await asyncio.sleep(1.0)
            continue

        cdir = team_dir(meta["folder"]) / "coaches"
        cdir.mkdir(parents=True, exist_ok=True)
        idx = _load_json(cdir / "_staff_index.json", default={})
        idx["assistant_coaches"] = assistants
        idx["wiki_head_coach"] = wiki_hc            # cross-check vs the ESPN head coach
        idx["assistants_source"] = source
        idx["assistants_scraped_at"] = _now_iso()
        _save_json(cdir / "_staff_index.json", idx)
        # per-assistant stub with a note_card for curated scheme notes
        for a in assistants:
            slug = _coach_slug(a, "assistant")
            af = cdir / f"{slug}.json"
            ad = _load_json(af, default={})
            ad.update({"name": a, "role": "Assistant Coach", "team": meta["folder"],
                       "source": "wikipedia", "last_synced": _now_iso()})
            ad.setdefault("note_card", {"system": [], "tendencies": [], "notes": []})
            _save_json(af, ad)

        filled += 1
        _log(f"{tk}: {len(assistants)} assistants [{source}] (HC {wiki_hc}): "
             f"{', '.join(assistants[:6])}{'...' if len(assistants) > 6 else ''}", team=meta["folder"])
        await asyncio.sleep(1.0)

    _log(f"Pass 8 (assistant coaches) complete: {filled}/{total} teams' staffs scraped")
    return {"filled": filled, "total": total}


# ── Matchup packet (assembles the data spine into a sim-ready dossier) ────────
# Turns the folder tree into the thing the simulator reads: two teams' rotation players,
# each with offense tendencies + defense tendencies + stat floor + current form. Built
# on-demand for ANY two tracked teams (`--matchup A B`); the same assembly is what a
# schedule-driven auto-trigger will call once games exist.

def _recent_form(game_logs: list, n: int = 10) -> dict:
    """Averages over the player's last n played games — current form vs the season floor."""
    games = [g for g in (game_logs or []) if g.get("min") is not None]
    games = sorted(games, key=lambda g: g.get("date") or "")[-n:]
    if not games:
        return None

    def avg(f):
        vals = [g.get(f) for g in games if isinstance(g.get(f), (int, float))]
        return round(sum(vals) / len(vals), 1) if vals else None

    return {"games": len(games), "min": avg("min"), "pts": avg("pts"),
            "reb": avg("reb"), "ast": avg("ast"), "tpm": avg("tpm")}


def _team_matchup_block(meta: dict) -> dict:
    """Assemble one team's rotation dossier from its folder. Rotation = has Synergy
    tendencies OR >=10 mpg last season. Sorted by minutes (starters first)."""
    tdir = team_dir(meta["folder"])
    staff = _load_json(tdir / "coaches" / "_staff_index.json", default={})
    off = _load_json(tdir / "playbook" / "offensive_scheme.json", default={})
    deff = _load_json(tdir / "playbook" / "defensive_scheme.json", default={})
    scheme = {
        "pace":        off.get("pace"),
        "off_rating":  off.get("off_rating"),
        "def_rating":  deff.get("defensive_rating"),
        "net_rating":  off.get("net_rating"),
        "four_factors": off.get("four_factors"),
        # how THEY score (offense) and what they ALLOW by play type (defense)
        "offense_play_types":          off.get("play_type_frequency"),
        "defense_opponent_play_types": deff.get("opponent_play_types"),
        "primary_offense":  _primary_playtypes(off.get("play_type_frequency") or {}),
    }
    pdir = tdir / "players"
    players = []
    if pdir.exists():
        for pf in pdir.glob("*.json"):
            p = _load_json(pf, default={})
            nc = p.get("note_card") or {}
            avgs = (p.get("season_stats") or {}).get("averages") or {}
            mins = avgs.get("min")
            has_syn = bool(nc.get("play_types"))
            if not has_syn and not (isinstance(mins, (int, float)) and mins >= 10):
                continue   # skip deep bench / no-data
            players.append({
                "name":            p.get("name"),
                "slug":            p.get("slug"),
                "position":        p.get("position"),
                "role":            p.get("role"),            # starter / rotation / bench
                "height":          p.get("height"),
                "weight":          p.get("weight"),
                "nba_player_id":   p.get("nba_player_id"),
                "injury_status":   p.get("injury_status"),   # None until the Brave layer lands
                "multi_team":      (p.get("season_stats") or {}).get("multi_team"),
                "stat_floor":      {k: avgs.get(k) for k in
                                    ("gp", "min", "pts", "reb", "ast", "tpm", "tpa", "fg_pct", "tp_pct")},
                "advanced":        {k: ((p.get("season_stats") or {}).get("advanced") or {}).get(k)
                                    for k in ("usg_pct", "ts_pct", "ast_pct", "reb_pct")},
                "recent_form":     _recent_form(p.get("game_logs")),
                "offense_primary": nc.get("primary_playtypes"),
                "defense_primary": nc.get("primary_defense"),
            })
    players.sort(key=lambda x: (x["stat_floor"].get("min") or 0), reverse=True)
    return {
        "display_name":  meta.get("display_name"),
        "abbrev":        meta.get("abbrev"),
        "head_coach":    staff.get("head_coach"),
        "scheme":        scheme,
        "rotation_size": len(players),
        "players":       players,
    }


def build_matchup_packet(a_key: str, b_key: str) -> dict:
    """Assemble a two-team matchup dossier from folder data and write it to _matchups/."""
    teams = load_teams_config()
    if a_key not in teams or b_key not in teams:
        _log(f"unknown team(s) '{a_key}'/'{b_key}'. Known: {', '.join(teams.keys())}")
        return
    packet = {
        "matchup":      f"{a_key}_vs_{b_key}",
        "season":       _current_nba_season(),
        "generated_at": _now_iso(),
        "teams": {
            a_key: _team_matchup_block(teams[a_key]),
            b_key: _team_matchup_block(teams[b_key]),
        },
    }
    outdir = BASKETBALL_DIR / "_matchups"
    outdir.mkdir(parents=True, exist_ok=True)
    outfile = outdir / f"{a_key}_vs_{b_key}.json"
    _save_json(outfile, packet)
    for tk in (a_key, b_key):
        blk = packet["teams"][tk]
        _log(f"{tk}: {blk['rotation_size']} rotation players | HC {blk['head_coach']}")
    _log(f"matchup packet written: kalshi/sports/basketball/_matchups/{outfile.name}")
    return packet


# ── Coverage audit (what's populated vs. what we missed) ─────────────────────
# Scans the tracked teams' folders and reports field-by-field coverage, so at 3 teams we
# can SEE every gap before scaling to 30. Read-only. Run via `--audit`.

_PLAYER_FIELDS = [
    ("height",                lambda p: p.get("height"),                              ""),
    ("weight",                lambda p: p.get("weight"),                              ""),
    ("age",                   lambda p: p.get("age"),                                 ""),
    ("reach (wingspan)",      lambda p: p.get("reach"),                               "combine attendees only (partial by nature)"),
    ("role",                  lambda p: p.get("role"),                                "usage-derived; gaps = no-stats players"),
    ("injury_status",         lambda p: p.get("injury_status"),                       "live feed built; empty in offseason"),
    ("nba_player_id",         lambda p: p.get("nba_player_id"),                       "synergy-matched only"),
    ("season_stats (floor)",  lambda p: (p.get("season_stats") or {}).get("averages"), ""),
    ("derived (dist/splits)", lambda p: (p.get("season_stats") or {}).get("derived"),  "distributions, FT rate, splits"),
    ("advanced/usage",        lambda p: (p.get("season_stats") or {}).get("advanced"), "gaps = no-stats players"),
    ("clutch",                lambda p: (p.get("season_stats") or {}).get("clutch"),   "played clutch minutes only"),
    ("shooting profile",      lambda p: (p.get("season_stats") or {}).get("shooting"), "gaps = no-stats players"),
    ("on/off (ripple)",       lambda p: (p.get("season_stats") or {}).get("on_off"),   "rotation players only"),
    ("matchup_history",       lambda p: p.get("matchup_history"),                     "gaps = no nba_id / rookies"),
    ("game_logs",             lambda p: p.get("game_logs"),                           ""),
    ("offense tendencies",    lambda p: (p.get("note_card") or {}).get("play_types"), ""),
    ("defense tendencies",    lambda p: (p.get("note_card") or {}).get("defense_play_types"), ""),
    ("curated tendencies",    lambda p: (p.get("note_card") or {}).get("tendencies"), "hand-curated film notes"),
]


def _team_field_status(meta: dict) -> dict:
    """Team-level population checks for one team."""
    tdir = team_dir(meta["folder"])
    staff = _load_json(tdir / "coaches" / "_staff_index.json", default={})
    off = _load_json(tdir / "playbook" / "offensive_scheme.json", default={})
    deff = _load_json(tdir / "playbook" / "defensive_scheme.json", default={})
    team = _load_json(tdir / "team.json", default={})
    ref_idx = _load_json(REF_DIR / "_ref_index.json", default={})   # league-level (crew tendencies)
    # assistants: any coach file that isn't the head coach
    cdir = tdir / "coaches"
    assistants = 0
    if cdir.exists():
        for cf in cdir.glob("*.json"):
            if cf.name == "_staff_index.json":
                continue
            if (_load_json(cf, default={}).get("role") or "") != "Head Coach":
                assistants += 1
    return {
        "head_coach":        bool(staff.get("head_coach")),
        "assistant coaches": assistants > 0,
        "playbook: off scheme": off.get("pace") is not None or bool(off.get("play_type_frequency")),
        "playbook: def scheme": deff.get("defensive_rating") is not None or bool(deff.get("coverage_scheme")),
        "team news":         bool(team.get("news")),
        "schedule":          bool(team.get("schedule")),
        "lineups":           bool(team.get("lineups")),
        "standings":         bool(team.get("standings")),
        "onoff_ripple":      bool(team.get("onoff_ripple")),
        # green when the league crew-tendency index is built (the real capability); schedule
        # stamping is the in-season add-on once crews are assigned.
        "referees (crew)":   bool(ref_idx) or any(g.get("officials") for g in (team.get("schedule") or [])),
        "market_lines":      bool(team.get("market_lines")),
    }


def run_audit():
    teams = load_teams_config()
    if not teams:
        return
    active = {k: v for k, v in teams.items() if v.get("active", True)}
    total = 0
    counts = {name: 0 for name, _, _ in _PLAYER_FIELDS}
    per_team_n = {}
    team_status = {}
    for tk, meta in active.items():
        pdir = team_dir(meta["folder"]) / "players"
        n = 0
        if pdir.exists():
            for pf in pdir.glob("*.json"):
                p = _load_json(pf, default={})
                n += 1
                total += 1
                for name, fn, _ in _PLAYER_FIELDS:
                    if fn(p):
                        counts[name] += 1
        per_team_n[tk] = n
        team_status[tk] = _team_field_status(meta)

    def bar(k, tot):
        return "OK" if k == tot and tot else ("--" if k == 0 else "  ")

    print(f"\n===== COVERAGE AUDIT — {len(active)} active teams, {total} players =====")
    print("PLAYER FIELDS".ljust(26) + "populated")
    for name, _, note in _PLAYER_FIELDS:
        k = counts[name]
        flag = "OK" if k == total and total else ("MISSING" if k == 0 else f"{k}/{total}")
        line = f"  {name.ljust(24)} {str(k)+'/'+str(total):>8}  {flag if flag in ('OK','MISSING') else ''}"
        if note and k < total:
            line += f"   <- {note}"
        print(line)
    print("TEAM FIELDS".ljust(26) + f"(of {len(active)} teams)")
    keys = ["head_coach", "assistant coaches", "playbook: off scheme",
            "playbook: def scheme", "lineups", "standings", "onoff_ripple", "referees (crew)",
            "market_lines", "team news", "schedule"]
    tnotes = {"assistant coaches": "wikipedia scrape (--coaches)", "playbook: off scheme": "TODO: stats.nba.com pull",
              "playbook: def scheme": "TODO: stats.nba.com pull", "team news": "ESPN news, team-filtered",
              "standings": "ESPN standings (--standings); populates once season tips",
              "onoff_ripple": "on-off injury board (--onoff)",
              "referees (crew)": "crew tendency index built (--referees); per-game crews stamp in-season",
              "market_lines": "The Odds API (--props); needs key + upcoming game in window",
              "schedule": "auto-pull built; gaps awaiting NBA release"}
    for key in keys:
        got = sum(1 for tk in active if team_status[tk].get(key))
        flag = "OK" if got == len(active) else ("MISSING" if got == 0 else f"{got}/{len(active)}")
        line = f"  {key.ljust(24)} {str(got)+'/'+str(len(active)):>8}  {flag if flag in ('OK','MISSING') else ''}"
        if got < len(active) and key in tnotes:
            line += f"   <- {tnotes[key]}"
        print(line)
    print("per-team players: " + ", ".join(f"{tk} {n}" for tk, n in per_team_n.items()))
    print("=" * 56 + "\n")
    _log("audit complete")


# ── Orchestration ────────────────────────────────────────────────────────────
def _coach_slug(name: str, role: str = "") -> str:
    base = (name or "coach").lower().replace(".", "").replace("'", "").replace("-", "_").replace(" ", "_").strip("_")
    if role:
        r = role.lower().replace(" ", "_")
        return f"{r}_{base}"
    return base


async def fetch_head_coach(espn_team_id: str) -> dict:
    """Pull the head coach from ESPN's CORE API. The site API team endpoint has NO coach
    field (that was the empty-coach bug) — the coach only exists in the core API as a
    two-step lookup: the team's /coaches endpoint returns {items:[{$ref}]}, then we fetch
    the $ref for the actual record. Coach records carry firstName/lastName/experience but
    NO displayName, so we build the name. We also verify the coach's own team $ref points
    back at the team we asked for, so a wrong ID can't silently write the wrong coach
    (same guard philosophy as the roster verify). Full assistant staff still isn't on the
    free API — it stays needs_scrape."""
    for year in _espn_season_candidates():
        listing = await espn_core_get(
            f"{ESPN_CORE_BASE}/seasons/{year}/teams/{espn_team_id}/coaches"
        )
        items = listing.get("items") or []
        if not items:
            continue
        ref = (items[0] or {}).get("$ref")
        if not ref:
            continue
        coach = await espn_core_get(ref)
        if not coach:
            continue
        try:
            # verify the coach actually belongs to this team before trusting it
            team_ref = ((coach.get("team") or {}).get("$ref")) or ""
            if team_ref and not _team_ref_matches(team_ref, espn_team_id):
                _log(f"coach team ref '{team_ref}' != team {espn_team_id} — skipping to avoid wrong coach")
                continue
            first = coach.get("firstName", "") or ""
            last = coach.get("lastName", "") or ""
            name = coach.get("displayName") or f"{first} {last}".strip()
            if name:
                return {
                    "name": name,
                    "espn_coach_id": str(coach.get("id", "")),
                    "role": "Head Coach",
                    "experience": coach.get("experience"),
                    "season_used": year,
                }
        except Exception as e:
            _log(f"fetch_head_coach parse err: {e}")
    return {}


_STAFF_SLOTS = [
    {"role": "Head Coach", "source": "espn"},
    {"role": "Lead Assistant", "source": "needs_scrape"},
    {"role": "Offensive Assistant", "source": "needs_scrape"},
    {"role": "Defensive Assistant", "source": "needs_scrape"},  # THE one — de-facto DC
    {"role": "Player Development", "source": "needs_scrape"},
]


def write_coaching_staff(meta: dict, head_coach: dict):
    """Build coaches/ with the head coach filled and staff-slot stubs the scraper fills.
    Each coach carries a note_card — the qualitative scheme/tendency layer that makes
    the sim read a team 'like a book'."""
    cdir = team_dir(meta["folder"]) / "coaches"
    cdir.mkdir(parents=True, exist_ok=True)
    written = []

    if head_coach:
        slug = _coach_slug(head_coach["name"], "head_coach")
        cfile = cdir / f"{slug}.json"
        existing = _load_json(cfile, default={})
        data = {
            "name": head_coach["name"],
            "role": "Head Coach",
            "espn_coach_id": head_coach.get("espn_coach_id"),
            "experience": head_coach.get("experience"),
            "team": meta["folder"],
            "source": "espn",
            "last_synced": _now_iso(),
            "note_card": existing.get("note_card") or {
                "system": [],
                "tendencies": [],
                "offensive_notes": [],
                "defensive_notes": [],
                "situational": [],
            },
        }
        _save_json(cfile, data)
        written.append(slug)

    index = {
        "team": meta["folder"],
        "head_coach": head_coach.get("name") if head_coach else None,
        "staff_slots": _STAFF_SLOTS,
        "note": "Assistant/coordinator names + scheme data come from the scraper pipeline. "
                "NBA has no formal DC title — the Defensive Assistant slot is the de-facto "
                "defensive architect, identified during curation.",
        "last_synced": _now_iso(),
    }
    _save_json(cdir / "_staff_index.json", index)
    return written


def write_playbook_holders(meta: dict):
    """Build playbook/ — team-level scheme intel holders, FILLED by the scraper pipeline
    (advanced-stats analytics) + curation (film notes). Empty structure now so research
    has a home. This is the edge layer: scheme lets the sim PREDICT usage/matchups, not
    just describe past stats."""
    pdir = team_dir(meta["folder"]) / "playbook"
    pdir.mkdir(parents=True, exist_ok=True)
    holders = {
        "offensive_scheme.json": {
            "team": meta["folder"], "source": "needs_scrape",
            "pace": None, "play_type_frequency": {}, "favored_sets": [],
            "shot_profile": {}, "notes": [],
        },
        "defensive_scheme.json": {
            "team": meta["folder"], "source": "needs_scrape",
            "coverage_scheme": None, "pnr_coverage": None,
            "switch_rate": None, "blitz_rate": None, "defensive_rating": None,
            "matchup_tendencies": [], "notes": [],
        },
        "tendencies.json": {
            "team": meta["folder"], "source": "needs_scrape",
            "first_quarter_openers": [], "ato_plays": [],
            "late_game": [], "situational": [], "notes": [],
        },
    }
    for fname, content in holders.items():
        pf = pdir / fname
        if not pf.exists():
            _save_json(pf, content)
    return list(holders.keys())


# ── Light status pass (roster, injuries, status news) ────────────────────────
# Separate from the stats.nba.com / gamelog backfill. Poll interval is
# STATUS_INTERVAL_S (5-minute floor). Player JSON is never deleted. A team
# change is recorded only when an ESPN roster actually lists the player.

_GENERIC_TEAM_TOKENS = {"state", "city", "trail", "angeles"}

_INJURY_RE = re.compile(
    r"\b(injur(?:y|ed|ies)|surgery|sidelined|questionable|doubtful|"
    r"day-to-day|day to day|ruled out|will miss|to miss|out with|"
    r"health issue|out indefinitely|concussion|sprain|fracture|"
    r"no restrictions|cleared to (?:play|return)|activated from)\b",
    re.I,
)
_ABSENCE_RE = re.compile(
    r"\b(personal reasons|personal absence|leave of absence|"
    r"away from the team|not with the team|will not play|not at media day)\b",
    re.I,
)
_TRADE_RE = re.compile(r"\b(traded|acquires|acquired)\b", re.I)
_ROSTER_MOVE_RE = re.compile(
    r"\b(waived|waiving|released|claimed off waivers)\b",
    re.I,
)
_SUSPEND_RE = re.compile(r"\b(suspend|suspended|suspension)\b", re.I)
_TX_ROSTER_RE = re.compile(
    r"\b(signed|re-signed|re-sign|claimed|two-way|10-day|10 day)\b",
    re.I,
)


def _status_change_kind(text: str):
    """Kind of real status change, or None. Narrative use of the word 'trade' does not match."""
    if not text:
        return None
    if _SUSPEND_RE.search(text):
        return "suspension"
    if _TRADE_RE.search(text):
        return "trade"
    if _ROSTER_MOVE_RE.search(text):
        return "roster"
    if _INJURY_RE.search(text):
        return "injury"
    if _ABSENCE_RE.search(text):
        return "absence"
    return None


def _transaction_kind(text: str):
    kind = _status_change_kind(text)
    if kind:
        return kind
    if _TX_ROSTER_RE.search(text or ""):
        return "roster"
    return None


def _mentions_team(meta: dict, roster_names: list, text_l: str) -> bool:
    """Team nickname, full display name, or a rostered player's full name. No generic tokens."""
    full = (meta.get("display_name") or "").lower().strip()
    if full and full in text_l:
        return True
    parts = [p for p in full.split() if p]
    nick = parts[-1] if parts else ""
    if len(nick) >= 4 and nick not in _GENERIC_TEAM_TOKENS and nick in text_l:
        return True
    for nm in roster_names:
        if not isinstance(nm, str):
            continue
        low = nm.lower().strip()
        if " " not in low or len(low) < 8:
            continue
        if low in text_l:
            return True
    return False


def _dedupe_status_items(items: list) -> list:
    seen = set()
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        key = (it.get("source"), (it.get("headline") or "").strip(), it.get("published"))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _store_team_status_news(meta: dict, articles, transactions) -> int:
    """Write status_news. articles/transactions is a list to refresh that source, or None to keep it.

    `news` is the same status-only list (capped) so the audit does not fill back up
    with previews and quotes. Nothing is stored that failed the status filter.
    """
    team_file = team_dir(meta["folder"]) / "team.json"
    td = _load_json(team_file, default={})
    if not isinstance(td, dict):
        td = {}
    prev = td.get("status_news") if isinstance(td.get("status_news"), list) else []
    kept_news = [x for x in prev if isinstance(x, dict) and x.get("source") == "espn_news"]
    kept_tx = [x for x in prev if isinstance(x, dict) and x.get("source") == "espn_transactions"]
    roster_names = []
    for row in td.get("roster") or []:
        if isinstance(row, dict) and row.get("name"):
            roster_names.append(row.get("name"))
    if articles is not None:
        kept_news = []
        for art in articles:
            if not isinstance(art, dict):
                continue
            text_l = f"{art.get('headline') or ''} {art.get('description') or ''}".lower()
            if _mentions_team(meta, roster_names, text_l):
                kept_news.append(art)
    if transactions is not None:
        kept_tx = []
        tid = str(meta.get("espn_team_id") or "")
        ab = (meta.get("abbrev") or "").upper()
        for tx in transactions:
            if not isinstance(tx, dict):
                continue
            tx_id = str(tx.get("espn_team_id") or "")
            if tx_id and tid and tx_id == tid:
                kept_tx.append(tx)
            elif not tx_id and ab and (tx.get("team_abbrev") or "").upper() == ab:
                kept_tx.append(tx)
    merged = _dedupe_status_items(kept_tx + kept_news)[:25]
    td["status_news"] = merged
    td["status_news_last_synced"] = _now_iso()
    td["news"] = merged[:15]
    td["news_last_synced"] = _now_iso()
    _save_json(team_file, td)
    return len(merged)


async def fetch_league_transactions(limit: int = 40):
    """Recent ESPN NBA transactions. None if the endpoint fails. Rows that are not
    status changes are dropped. One page only — not a history backfill."""
    data = await espn_get(f"basketball/nba/transactions?limit={limit}")
    if not data or "transactions" not in data:
        _log("espn transactions unavailable — not inventing roster-move headlines")
        return None
    rows = []
    for raw in data.get("transactions") or []:
        if not isinstance(raw, dict):
            continue
        desc = raw.get("description") or ""
        kind = _transaction_kind(desc)
        if not kind:
            continue
        team = raw.get("team") or {}
        if not isinstance(team, dict):
            team = {}
        rows.append({
            "headline": desc,
            "description": desc,
            "published": raw.get("date"),
            "status_kind": kind,
            "source": "espn_transactions",
            "espn_team_id": str(team.get("id") or ""),
            "team_abbrev": team.get("abbreviation") or "",
            "team_name": team.get("displayName") or "",
            "url": None,
        })
    return rows


def _roster_identity(entry: dict) -> str:
    pid = str(entry.get("espn_player_id") or "")
    if pid:
        return pid
    slug = entry.get("slug") or ""
    return f"slug:{slug}" if slug else ""


def update_current_roster(team_key: str, meta: dict, roster: list):
    """Replace team.json's roster with the ESPN roster. Other keys (schedule, record) stay.

    Returns (roster_list, previous_identity_to_name).
    """
    tdir = team_dir(meta["folder"])
    tdir.mkdir(parents=True, exist_ok=True)
    team_file = tdir / "team.json"
    existing = _load_json(team_file, default={})
    if not isinstance(existing, dict):
        existing = {}
    prev = {}
    for row in existing.get("roster") or []:
        if not isinstance(row, dict):
            continue
        key = _roster_identity(row)
        if key:
            prev[key] = row.get("name") or row.get("slug")
    roster_list = []
    for p in roster:
        if not p.get("name"):
            continue
        roster_list.append({
            "name": p["name"],
            "slug": _player_slug(p["name"]),
            "position": p.get("position"),
            "jersey": p.get("jersey"),
            "espn_player_id": p.get("espn_player_id"),
            "height": p.get("height"),
            "weight": p.get("weight"),
            "age": p.get("age"),
        })
    existing["team_key"] = team_key
    existing["display_name"] = meta.get("display_name")
    existing["abbrev"] = meta.get("abbrev")
    existing["espn_team_id"] = meta.get("espn_team_id")
    existing["nba_team_id"] = meta.get("nba_team_id")
    existing["roster"] = roster_list
    existing["roster_size"] = len(roster_list)
    existing["roster_last_synced"] = _now_iso()
    _save_json(team_file, existing)
    return roster_list, prev


def _player_files_by_espn_id(folders: list) -> dict:
    idx = {}
    for folder in folders:
        pdir = team_dir(folder) / "players"
        if not pdir.is_dir():
            continue
        for pf in pdir.glob("*.json"):
            data = _load_json(pf, default={})
            if not isinstance(data, dict):
                continue
            pid = str(data.get("espn_player_id") or "")
            if not pid:
                continue
            idx.setdefault(pid, []).append((folder, pf, data))
    return idx


def _consistent_roster_status(data: dict) -> None:
    """roster_status (roster_repair: was he on THIS folder's last-season minutes roster?) must
    agree with on_current_roster (ESPN today). 'arrived' = on the roster now, last-season
    stats belong to another team (historical backtests still leave him out, like off_roster).
    Fixes the old off_roster + on_current_roster=True contradiction (Ja Morant at POR)."""
    st, on = data.get("roster_status"), data.get("on_current_roster")
    if on is True and st == "off_roster":
        data["roster_status"] = "arrived"
    elif on is True and st == "season_only":
        data["roster_status"] = "active"
    elif on is False and st == "active":
        data["roster_status"] = "season_only"
    elif on is False and st == "arrived":
        data["roster_status"] = "off_roster"


def _import_missing_player(meta: dict, roster_list: list, file_index: dict) -> list:
    """Copy an existing player file onto this team when ESPN now lists him here.

    The source file is not deleted. Stats already in the source file are kept.
    No file is created from a guess — only from a file that already has this ESPN id.
    """
    folder = meta["folder"]
    pdir = team_dir(folder) / "players"
    pdir.mkdir(parents=True, exist_ok=True)
    copied = []
    for p in roster_list:
        pid = str(p.get("espn_player_id") or "")
        slug = p.get("slug")
        if not pid or not slug:
            continue
        dest = pdir / f"{slug}.json"
        if dest.exists():
            continue
        cands = [c for c in (file_index.get(pid) or []) if c[0] != folder]
        if not cands:
            continue

        def _score(c):
            data = c[2] or {}
            return (10 if data.get("season_stats") else 0) + (5 if data.get("game_logs") else 0)

        src_folder, _src_path, src = max(cands, key=_score)
        data = dict(src)
        data["name"] = p["name"]
        data["slug"] = slug
        data["espn_player_id"] = pid
        data["current_team"] = folder
        data["on_current_roster"] = True
        data["roster_status"] = "arrived"   # last-season stats are from src_folder
        data["position"] = p.get("position")
        data["jersey"] = p.get("jersey")
        data["height"] = p.get("height")
        data["weight"] = p.get("weight")
        data["age"] = p.get("age")
        data["last_roster_confirm"] = _now_iso()
        data["roster_absence"] = None
        data["roster_move"] = {
            "from_team": src_folder,
            "to_team": folder,
            "listed_on": [folder],
            "ambiguous": False,
            "source": "espn_roster",
            "as_of": _now_iso(),
            "espn_player_id": pid,
        }
        _save_json(dest, data)
        copied.append((p["name"], src_folder, folder, pid))
    return copied


def _move_sig(move):
    if not isinstance(move, dict):
        return None
    listed = move.get("listed_on") or []
    if not isinstance(listed, list):
        listed = [listed]
    return (
        move.get("from_team"),
        move.get("to_team"),
        tuple(listed),
        bool(move.get("ambiguous")),
        move.get("source"),
        str(move.get("espn_player_id") or ""),
    )


def _absence_sig(absence):
    if not isinstance(absence, dict):
        return None
    return (absence.get("team"), absence.get("source"), absence.get("detail"))


def stamp_roster_membership(meta: dict, roster_list: list, id_to_folders: dict, full_scan: bool) -> list:
    """Mark files ESPN no longer lists on this team. Never deletes the file.

    roster_move is written only when some other team fetched this pass lists the
    same ESPN id. Otherwise, on a full successful scan, roster_absence records
    that this roster omitted him — no destination is invented.
    """
    folder = meta["folder"]
    pdir = team_dir(folder) / "players"
    if not pdir.is_dir():
        return []
    on_ids = set()
    on_slugs = set()
    for p in roster_list:
        if p.get("espn_player_id"):
            on_ids.add(str(p["espn_player_id"]))
        if p.get("slug"):
            on_slugs.add(p["slug"])
    marked = []
    for pf in sorted(pdir.glob("*.json")):
        data = _load_json(pf, default={})
        if not isinstance(data, dict):
            continue
        if not (data.get("name") or data.get("espn_player_id") or data.get("slug")):
            continue
        pid = str(data.get("espn_player_id") or "")
        slug = data.get("slug") or pf.stem
        on_roster = (pid and pid in on_ids) or (slug in on_slugs)
        orig_move = data.get("roster_move")
        orig_abs = data.get("roster_absence")
        orig_flag = data.get("on_current_roster")
        orig_team = data.get("current_team")
        if on_roster:
            flag = True
            current_team = folder
            absence = None
            move = orig_move if isinstance(orig_move, dict) and orig_move.get("to_team") == folder else None
            if isinstance(orig_move, dict) and orig_move.get("from_team") == folder and orig_move.get("to_team") not in (None, folder):
                move = None
        else:
            flag = False
            dests = []
            if pid:
                dests = [f for f in (id_to_folders.get(pid) or []) if f != folder]
            if len(dests) == 1:
                current_team = dests[0]
                move = {
                    "from_team": folder,
                    "to_team": dests[0],
                    "listed_on": list(dests),
                    "ambiguous": False,
                    "source": "espn_roster",
                    "espn_player_id": pid,
                }
                absence = None
            elif len(dests) > 1:
                current_team = None
                move = {
                    "from_team": folder,
                    "to_team": None,
                    "listed_on": list(dests),
                    "ambiguous": True,
                    "source": "espn_roster",
                    "espn_player_id": pid,
                }
                absence = None
            elif full_scan:
                current_team = None
                move = None
                absence = {
                    "team": folder,
                    "source": "espn_roster",
                    "detail": "not listed on this team's ESPN roster",
                }
            else:
                current_team = orig_team
                move = orig_move if isinstance(orig_move, dict) else None
                absence = orig_abs if isinstance(orig_abs, dict) else None
        changed = (
            orig_flag is not flag
            or orig_team != current_team
            or _move_sig(orig_move) != _move_sig(move)
            or _absence_sig(orig_abs) != _absence_sig(absence)
        )
        if not changed:
            continue
        now = _now_iso()
        data["on_current_roster"] = flag
        _consistent_roster_status(data)
        data["current_team"] = current_team
        if isinstance(move, dict) and _move_sig(orig_move) != _move_sig(move):
            move = dict(move)
            move["as_of"] = now
        data["roster_move"] = move
        if isinstance(absence, dict) and _absence_sig(orig_abs) != _absence_sig(absence):
            absence = dict(absence)
            absence["as_of"] = now
        data["roster_absence"] = absence
        if on_roster:
            data["last_roster_confirm"] = now
        _save_json(pf, data)
        if not on_roster:
            marked.append(data.get("name") or slug)
    return marked


def _injury_snapshot(meta: dict, roster_list: list) -> dict:
    pdir = team_dir(meta["folder"]) / "players"
    snap = {}
    for p in roster_list:
        slug = p.get("slug")
        if not slug:
            continue
        data = _load_json(pdir / f"{slug}.json", default={})
        if isinstance(data, dict):
            snap[slug] = data.get("injury_status")
    return snap


async def fetch_verified_roster(team_key: str, meta: dict) -> dict:
    """ESPN roster with the same wrong-ID check track_team uses. No stats pull.

    On a confirmed correction, meta['espn_team_id'] is updated in memory only.
    """
    verify = meta.get("verify_name_contains") or (meta.get("display_name") or "").split()[-1]
    espn_id = str(meta.get("espn_team_id") or "")
    roster, team_seen = await fetch_team_roster(espn_id, verify)
    if roster and verify and team_seen and verify.lower() not in team_seen.lower():
        _log(
            f"ID {espn_id} returned '{team_seen}', expected '{verify}' — "
            f"re-resolving by abbrev {meta.get('abbrev')}",
            team=team_key,
        )
        resolved = await resolve_espn_team_id(meta.get("abbrev") or "")
        if resolved and resolved != espn_id:
            _log(f"resolved {meta.get('abbrev')} -> ESPN id {resolved} (was {espn_id}) — retrying", team=team_key)
            roster, team_seen = await fetch_team_roster(resolved, verify)
            if roster and (not verify or verify.lower() in (team_seen or "").lower()):
                meta["espn_team_id"] = resolved
                _log(f"corrected ID confirmed: '{team_seen}'", team=team_key)
            else:
                _log(f"even resolved ID {resolved} didn't verify ('{team_seen}') — skipping", team=team_key)
                return {"ok": False, "roster": [], "team_seen": team_seen, "reason": "verify_failed"}
        else:
            _log(f"could not resolve a correct ID for {meta.get('abbrev')} — skipping", team=team_key)
            return {"ok": False, "roster": [], "team_seen": team_seen, "reason": "unresolved"}
    if not roster:
        _log(f"NO ROSTER returned — check ESPN id {espn_id}", team=team_key)
        return {"ok": False, "roster": [], "team_seen": team_seen, "reason": "empty_roster"}
    return {"ok": True, "roster": roster, "team_seen": team_seen, "reason": None}


def _last_stats_backfill_age_s():
    """Age in seconds of the newest stats_last_backfilled stamp, or None."""
    if not BASKETBALL_DIR.exists():
        return None
    newest = None
    for team in BASKETBALL_DIR.iterdir():
        pdir = team / "players"
        if not pdir.is_dir():
            continue
        for pf in pdir.glob("*.json"):
            data = _load_json(pf, default={})
            if not isinstance(data, dict):
                continue
            stamp = data.get("stats_last_backfilled")
            if not stamp:
                continue
            try:
                dt = datetime.fromisoformat(stamp)
            except ValueError:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if newest is None or dt > newest:
                newest = dt
    if newest is None:
        return None
    return (datetime.now(timezone.utc) - newest).total_seconds()


async def run_status_once(target: str = "all"):
    """Roster membership, injuries, status-changing news, and schedule dates.

    Does not call stats.nba.com, does not backfill game logs, does not delete
    player JSON, and does not invent transactions, headlines, or games.
    Schedule refresh only updates event ids already stored and marks a
    postponed game when the date moved or ESPN's status says so.
    """
    _log(
        f"status pass starting (loop interval {STATUS_INTERVAL_S}s, floor {_STATUS_FLOOR_S}s) "
        f"| KALSHI_DIR={KALSHI_DIR}"
    )
    _log("new flags: on_current_roster, roster_move, roster_absence, status_news, status_kind")
    teams = load_teams_config()
    if not teams:
        return {}
    if target != "all":
        if target not in teams:
            _log(f"unknown team '{target}'. Known: {', '.join(teams.keys())}")
            return {}
        teams = {target: teams[target]}

    active = []
    for team_key, meta in teams.items():
        if not meta.get("active", True):
            _log(f"skipping inactive team {team_key}")
            continue
        active.append((team_key, meta))

    league_inj = await fetch_league_injuries()
    articles = await fetch_league_news()
    transactions = await fetch_league_transactions(40)
    if not league_inj:
        _log("espn injuries empty or failed — existing injury_status values left as-is")
    else:
        _log(f"espn injuries={len(league_inj)}")

    status_articles = None
    if articles is None:
        _log("espn news unavailable — stored headlines left as-is")
    else:
        status_articles = []
        for art in articles:
            text = f"{art.get('headline') or ''} {art.get('description') or ''}"
            kind = _status_change_kind(text)
            if not kind:
                continue
            item = dict(art)
            item["status_kind"] = kind
            item["source"] = "espn_news"
            status_articles.append(item)
        _log(f"espn news articles={len(articles)} status_items={len(status_articles)}")
    if transactions is None:
        _log("espn transactions unavailable")
    else:
        _log(f"espn transactions status_items={len(transactions)}")

    schedule_changes = []
    for team_key, meta in active:
        try:
            info = await refresh_schedule_on_status(meta)
            schedule_changes.extend(info.get("changes") or [])
        except Exception as e:
            _log(f"schedule refresh error: {e}", team=team_key)
        await asyncio.sleep(0.05)

    fetched = []
    failed = []
    for team_key, meta in active:
        try:
            got = await fetch_verified_roster(team_key, meta)
        except Exception as e:
            _log(f"roster fetch error: {e}", team=team_key)
            failed.append(team_key)
            continue
        if not got.get("ok"):
            failed.append(team_key)
            continue
        fetched.append((team_key, meta, got["roster"], got.get("team_seen") or ""))
        await asyncio.sleep(0.1)

    full_scan = target == "all" and not failed and len(fetched) == len(active)
    id_to_folders = {}
    for _team_key, meta, roster, _seen in fetched:
        folder = meta["folder"]
        for p in roster:
            pid = str(p.get("espn_player_id") or "")
            if not pid:
                continue
            bucket = id_to_folders.setdefault(pid, [])
            if folder not in bucket:
                bucket.append(folder)
    for pid, folders in id_to_folders.items():
        if len(folders) > 1:
            _log(f"espn id {pid} listed on {', '.join(folders)} — not picking a single team")

    file_index = _player_files_by_espn_id([m["folder"] for _k, m in active])
    events = []
    results = []
    for team_key, meta, roster, team_seen in fetched:
        try:
            roster_list, prev = update_current_roster(team_key, meta, roster)
            new_map = {}
            for p in roster_list:
                key = _roster_identity(p)
                if key:
                    new_map[key] = p.get("name")
            for key in sorted(set(prev) - set(new_map)):
                events.append({"key": key, "kind": "left", "team": meta["folder"], "name": prev.get(key)})
            for key in sorted(set(new_map) - set(prev)):
                events.append({"key": key, "kind": "joined", "team": meta["folder"], "name": new_map.get(key)})
            copied = _import_missing_player(meta, roster_list, file_index)
            for name, src_folder, dst_folder, pid in copied:
                _log(f"copied player file {name} {src_folder} -> {dst_folder} (espn {pid}); old file kept", team=team_key)
            ensure_player_folders(meta, roster_list)
            marked = stamp_roster_membership(meta, roster_list, id_to_folders, full_scan)
            before = _injury_snapshot(meta, roster_list)
            flagged = apply_injuries(meta, roster_list, league_inj)
            after = _injury_snapshot(meta, roster_list)
            inj_changes = []
            active_fills = 0
            for slug, old in before.items():
                new = after.get(slug, old)
                if old == new:
                    continue
                if old in (None, "", "Active") and new == "Active":
                    active_fills += 1
                    continue
                name = slug
                for p in roster_list:
                    if p.get("slug") == slug:
                        name = p.get("name") or slug
                        break
                inj_changes.append({
                    "team": meta["folder"], "player": name, "from": old, "to": new,
                })
            news_n = None
            if articles is not None or transactions is not None:
                news_n = _store_team_status_news(
                    meta,
                    status_articles if articles is not None else None,
                    transactions,
                )
            _log(
                f"roster {len(roster_list)} ('{team_seen}') | off-roster marked {len(marked)} | "
                f"injuries {flagged} non-active | injury changes {len(inj_changes)} | "
                f"unset->Active {active_fills} | status_news {news_n}",
                team=team_key,
            )
            for ch in inj_changes:
                _log(f"injury {ch['player']}: {ch['from']!r} -> {ch['to']!r}", team=team_key)
            results.append({
                "team": team_key,
                "marked": marked,
                "injury_changes": inj_changes,
                "active_fills": active_fills,
                "status_news": news_n,
                "copied": copied,
            })
        except Exception as e:
            _log(f"status team error: {e}", team=team_key)
            failed.append(team_key)

    merged = {}
    for ev in events:
        rec = merged.setdefault(ev["key"], {"player": ev.get("name"), "from": None, "to": None, "key": ev["key"]})
        if ev.get("name"):
            rec["player"] = ev["name"]
        if ev["kind"] == "left":
            rec["from"] = ev["team"]
        else:
            rec["to"] = ev["team"]
    for rec in merged.values():
        if rec["from"] and not rec["to"]:
            note = "destination not on another fetched ESPN roster (no move invented)"
        elif rec["to"] and not rec["from"]:
            note = "previous team not on a fetched roster this pass"
        else:
            note = "espn roster"
        _log(f"roster change {rec['player']}: {rec['from']} -> {rec['to']} | {note}")

    inj_all = [c for row in results for c in row["injury_changes"]]
    fills = sum(row["active_fills"] for row in results)
    summary = {
        "teams_ok": len(results),
        "teams_active": len(active),
        "failed": failed,
        "full_scan": full_scan,
        "roster_changes": list(merged.values()),
        "injury_changes": inj_all,
        "unset_to_active": fills,
        "news_articles": None if articles is None else len(articles),
        "news_status_items": None if status_articles is None else len(status_articles),
        "transactions": None if transactions is None else len(transactions),
        "flags": ["on_current_roster", "roster_move", "roster_absence", "status_news", "status_kind"],
        "status_interval_s": STATUS_INTERVAL_S,
        "schedule_changes": schedule_changes,
    }
    # full_scan was computed before per-team write errors. Reflect those too.
    if failed:
        summary["full_scan"] = False
    _log(
        f"status pass complete: {summary['teams_ok']}/{summary['teams_active']} teams | "
        f"failed={failed or 'none'} | full_scan={summary['full_scan']} | "
        f"roster_changes={len(merged)} | injury_changes={len(inj_all)} | "
        f"unset_to_active={fills} | news_articles={summary['news_articles']} | "
        f"news_status_items={summary['news_status_items']} | transactions={summary['transactions']} | "
        f"schedule_changes={len(schedule_changes)}"
    )
    _log("new flags: on_current_roster, roster_move, roster_absence, status_news, status_kind")
    print("STATUS_SUMMARY " + json.dumps(summary), flush=True)
    return summary

async def track_team(team_key: str, meta: dict):
    _log(f"syncing {meta['display_name']} (ESPN id {meta['espn_team_id']})...", team=team_key)
    original_espn_id = meta["espn_team_id"]
    fetched = await fetch_verified_roster(team_key, meta)
    if not fetched.get("ok"):
        return {"team": team_key, "ok": False, "reason": fetched.get("reason"),
                "team_seen": fetched.get("team_seen"), "roster_size": 0}
    roster = fetched["roster"]
    team_seen = fetched["team_seen"]
    espn_id = original_espn_id

    _log(f"pulled {len(roster)} players ('{team_seen}' verified)", team=team_key)
    roster_list = write_team_registry(team_key, meta, roster)
    created, existing_count = ensure_player_folders(meta, roster_list)
    _log(f"team.json written | player folders: {len(created)} new, {existing_count} refreshed",
         team=team_key)
    if created:
        _log(f"new: {', '.join(created[:8])}{'...' if len(created) > 8 else ''}", team=team_key)

    # Sprint 65: personnel = players AND coaches. Head coach from ESPN, full coaches/ +
    # playbook/ structure built. Scheme data + assistants filled by the scraper pipeline
    # (marked needs_scrape) — folders are the home for that research. The edge layer.
    head_coach = await fetch_head_coach(meta["espn_team_id"])
    write_coaching_staff(meta, head_coach)
    playbook_files = write_playbook_holders(meta)
    if head_coach:
        _log(f"coach: {head_coach['name']} (HC) | playbook holders: {len(playbook_files)}", team=team_key)
    else:
        _log(f"head coach not in ESPN response — coaches/ built (needs scrape) | playbook: {len(playbook_files)}",
             team=team_key)

    # Season context (auto-updates every sync): schedule + injuries
    schedule = await fetch_team_schedule(meta["espn_team_id"], meta.get("display_name", ""))
    write_team_schedule(meta, schedule)
    league_inj = await fetch_league_injuries()
    injured = apply_injuries(meta, roster_list, league_inj)
    news = await fetch_league_news()
    if news is None:
        news_n = "unavailable (fetch failed, stored news left as-is)"
    else:
        news_n = _attach_team_news(meta, news)
    upcoming = sum(1 for g in schedule if not g.get("completed"))
    _log(f"schedule: {len(schedule)} games ({upcoming} upcoming) | injuries: "
         + (f"{injured} flagged" if league_inj else "none listed (offseason)")
         + f" | news: {news_n} team articles", team=team_key)

    # Stage 2: fill season averages (floor) + last-season game logs (distribution) per player
    stats_result = None
    if STATS_BACKFILL_ENABLED:
        stats_result = await backfill_player_stats(meta, roster_list)
        write_team_record(meta)   # derive last-season record/streak from the game logs

    return {"team": team_key, "ok": True, "roster_size": len(roster_list),
            "new_players": len(created), "refreshed": existing_count,
            "head_coach": head_coach.get("name") if head_coach else None,
            "corrected_id": meta["espn_team_id"] if meta["espn_team_id"] != espn_id else None,
            "stats": stats_result}


async def run_once(target: str = "all"):
    teams = load_teams_config()
    if not teams:
        return
    if target != "all":
        if target not in teams:
            _log(f"unknown team '{target}'. Known: {', '.join(teams.keys())}")
            return
        teams = {target: teams[target]}

    results = []
    for team_key, meta in teams.items():
        if not meta.get("active", True):
            _log(f"skipping inactive team {team_key}")
            continue
        try:
            results.append(await track_team(team_key, meta))
        except Exception as e:
            _log(f"track_team error: {e}", team=team_key)
            results.append({"team": team_key, "ok": False, "error": str(e)})

    ok = sum(1 for r in results if r.get("ok"))
    _log(f"pass complete: {ok}/{len(results)} teams synced")
    return results


async def main_loop():
    """Status every STATUS_INTERVAL_S (5 min floor). Heavy run_once, including the
    stat backfill, only after REFRESH_INTERVAL_S since the last stats_last_backfilled."""
    _log(
        f"team_tracker starting "
        f"(status every {STATUS_INTERVAL_S}s, stats every {REFRESH_INTERVAL_S}s)"
    )
    _log("new flags: on_current_roster, roster_move, roster_absence, status_news, status_kind")
    age = _last_stats_backfill_age_s()
    if age is None or age >= REFRESH_INTERVAL_S:
        last_heavy = time.monotonic() - REFRESH_INTERVAL_S
        _log("stats backfill due (no recent stamp, or the 6h cadence has elapsed)")
    else:
        last_heavy = time.monotonic() - age
        _log(
            f"stats backfill is {int(age)}s old; "
            f"next heavy pass in {int(REFRESH_INTERVAL_S - age)}s"
        )
    while True:
        try:
            if time.monotonic() - last_heavy >= REFRESH_INTERVAL_S:
                await run_once("all")
                last_heavy = time.monotonic()
            await run_status_once("all")
        except Exception as e:
            _log(f"loop error: {e}")
        await asyncio.sleep(STATUS_INTERVAL_S)


if __name__ == "__main__":
    if "--no-stats" in sys.argv:
        STATS_BACKFILL_ENABLED = False   # roster/coach sync only, skip the per-player stat pulls
        _log("stats backfill DISABLED via --no-stats (roster/coach sync only)")
    if "--status" in sys.argv:
        # Light pass only. No stat backfill, no stats.nba.com, no orders.
        idx = sys.argv.index("--status")
        nxt = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "all"
        target = "all" if nxt.startswith("--") else nxt
        asyncio.run(run_status_once(target))
    elif "--all" in sys.argv:
        # Full refresh in order: roster/coach/stats/schedule/injuries/news + every enrichment
        # pass. --once preserves advanced/shooting, so order can't clobber. This is the
        # "keep everything current" one-shot (wire it to the daily cron once season starts).
        async def _refresh_all():
            await run_once("all")
            await run_synergy()
            await run_playbook()
            await run_lineups()
            await run_standings()
            await run_onoff()
            await run_referees()
            await run_player_advanced()
            await run_clutch()
            await run_shooting()
            await run_matchups()
            await run_reach()
            await run_coaches()
            _log("--all complete: full refresh done")
        asyncio.run(_refresh_all())
    elif "--synergy" in sys.argv:
        # Pass 2 only: fetch league-wide play-type tendencies -> note cards (all tracked players)
        asyncio.run(run_synergy())
    elif "--def-extra" in sys.argv:
        # team defensive PPP for Transition/Cut/OffRebound/Misc (briefing only, engine untouched)
        asyncio.run(run_def_extra())
    elif "--playbook" in sys.argv:
        # Pass 3 only: fill team playbook scheme holders from official stats.nba.com data
        asyncio.run(run_playbook())
    elif "--lineups" in sys.argv:
        # Pass 3b only: 5-man lineup synergy -> team.json.lineups
        asyncio.run(run_lineups())
    elif "--standings" in sys.argv:
        # Pass 3c only: league standings/seed/streak/last10 -> team.json.standings
        asyncio.run(run_standings())
    elif "--diag-onoff" in sys.argv:
        # Diagnostic: dump teamplayeronoffdetails resultSet names/headers for one team
        asyncio.run(diag_onoff())
    elif "--onoff" in sys.argv:
        # Pass 3d only: on-off / injury-ripple -> season_stats.on_off + team.onoff_ripple
        asyncio.run(run_onoff())
    elif "--diag-refs" in sys.argv:
        # Diagnostic: dump one game summary's officials + boxscore stat keys
        asyncio.run(diag_refs())
    elif "--referees" in sys.argv:
        # Pass 3e only: referee tendency index + crew stamped on each team's schedule
        asyncio.run(run_referees())
    elif "--diag-props" in sys.argv:
        # Diagnostic: confirm key + list events + dump one event's raw odds shape
        asyncio.run(diag_props())
    elif "--props" in sys.argv:
        # Pass 3f only: market lines (The Odds API) -> team.market_lines + player.market_props
        # NOT in --all (quota-metered); run it game-day. Needs ODDS_API_KEY / basketball/data/_odds_key.txt
        asyncio.run(run_props())
    elif "--advanced" in sys.argv:
        # Pass 4 only: player advanced/usage stats -> season_stats.advanced
        asyncio.run(run_player_advanced())
    elif "--clutch" in sys.argv:
        # Pass 4b only: clutch-time stats -> season_stats.clutch
        asyncio.run(run_clutch())
    elif "--shooting" in sys.argv:
        # Pass 5 only: player shooting profile (zones + catch-shoot/pull-up)
        asyncio.run(run_shooting())
    elif "--diag-matchups" in sys.argv:
        # Diagnostic: dump leagueseasonmatchups shape (team vs player filters)
        asyncio.run(diag_matchups())
    elif "--reach" in sys.argv:
        # Pass 7 only: reach/wingspan from draft-combine anthro
        asyncio.run(run_reach())
    elif "--coaches" in sys.argv:
        # Pass 8 only: assistant coaches (Wikipedia season-page scrape)
        asyncio.run(run_coaches())
    elif "--matchups" in sys.argv:
        # Pass 6 only: head-to-head defender-vs-scorer history -> matchup_history
        asyncio.run(run_matchups())
    elif "--audit" in sys.argv:
        run_audit()   # read-only coverage report across the tracked teams
    elif "--matchup" in sys.argv:
        # Assemble a two-team matchup dossier from folder data: --matchup <teamA> <teamB>
        i = sys.argv.index("--matchup")
        a = sys.argv[i + 1] if len(sys.argv) > i + 1 else None
        b = sys.argv[i + 2] if len(sys.argv) > i + 2 else None
        if a and b and not a.startswith("--") and not b.startswith("--"):
            build_matchup_packet(a, b)
        else:
            _log("usage: python team_tracker.py --matchup <teamA> <teamB>")
    elif "--once" in sys.argv:
        idx = sys.argv.index("--once")
        # skip the flag if it lands right after --once
        nxt = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "all"
        target = "all" if nxt.startswith("--") else nxt
        asyncio.run(run_once(target))
    else:
        try:
            asyncio.run(main_loop())
        except KeyboardInterrupt:
            _log("interrupted, shutting down")