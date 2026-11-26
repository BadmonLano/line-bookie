# -*- coding: utf-8 -*-
"""Soccer chance sim for five league seasons. Not the order bot.

Does not read odds, does not place orders, and does not start a loop.
Home advantage is the explicit shot multiplier pair HOME_SHOT_MULT / AWAY_SHOT_MULT.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HOME_SHOT_MULT = 1.06
AWAY_SHOT_MULT = 0.97
# Applied once, in side_lambda. Shot assignment does not multiply them again.
DEFENSE_CLAMP = (0.75, 1.35)
MATCH_MINUTES = 11 * 90  # structural: eleven players on the pitch
ET = ZoneInfo("America/New_York")
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.espn.com/soccer/",
    "Origin": "https://www.espn.com",
}
LEAGUES = (
    ("epl", "eng.1", "EPL"),
    ("la_liga", "esp.1", "La Liga"),
    ("bundesliga", "ger.1", "Bundesliga"),
    ("ligue_1", "fra.1", "Ligue 1"),
    ("serie_a", "ita.1", "Serie A"),
    ("mls", "usa.1", "MLS"),
)
SITE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
CORE = "https://sports.core.api.espn.com/v2/sports/soccer/leagues"
FINAL_STATUS = {"STATUS_FINAL", "STATUS_FULL_TIME", "STATUS_FINAL_PEN", "STATUS_ABANDONED"}
WANTED = {
    "appearances": ("general", "appearances"),
    "starts": ("general", "starts"),
    "minutes": ("general", "minutes"),
    "yellow_cards": ("general", "yellowCards"),
    "red_cards": ("general", "redCards"),
    "own_goals": ("general", "ownGoals"),
    "goals": ("offensive", "totalGoals"),
    "assists": ("offensive", "goalAssists"),
    "shots": ("offensive", "totalShots"),
    "shots_on_target": ("offensive", "shotsOnTarget"),
    "goals_conceded": ("goalKeeping", "goalsConceded"),
    "saves": ("goalKeeping", "saves"),
    "shots_faced": ("goalKeeping", "shotsFaced"),
}
try:
    from line_bookie import P as _P
    ROOT = _P.soccer
except ImportError:
    ROOT = Path(__file__).resolve().parents[1] / "data"  # soccer\data
_throttle_lock = threading.Lock()
_last_request = [0.0]


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text or "unknown"


def now_et() -> datetime:
    return datetime.now(ET)


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso_et(value: str) -> str:
    return parse_utc(value).astimezone(ET).strftime("%Y-%m-%d %H:%M ET")


def _throttle() -> None:
    with _throttle_lock:
        wait = 0.07 - (time.time() - _last_request[0])
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.time()


def get_json(url: str, tries: int = 5):
    last = None
    for i in range(tries):
        _throttle()
        req = urllib.request.Request(url, headers=UA)
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (400, 404):
                raise
            time.sleep(1.2 * (i + 1))
        except Exception as exc:  # noqa: BLE001 - network retry
            last = exc
            time.sleep(1.2 * (i + 1))
    raise last


def poisson(lam: float, rng: random.Random) -> int:
    if lam <= 0:
        return 0
    if lam > 40:
        return max(0, int(rng.normalvariate(lam, math.sqrt(lam)) + 0.5))
    limit = math.exp(-lam)
    count = 0
    product = 1.0
    while product > limit:
        count += 1
        product *= rng.random()
    return count - 1


def pick_weighted(rng: random.Random, weights: list[float]) -> int:
    total = sum(weights)
    if total <= 0:
        raise ValueError("no weight")
    mark = rng.random() * total
    running = 0.0
    for i, weight in enumerate(weights):
        running += weight
        if running >= mark:
            return i
    return len(weights) - 1


def flatten_stats(categories) -> dict:
    found = {}
    for cat in categories or []:
        cname = cat.get("name")
        for stat in cat.get("stats") or []:
            if "value" in stat:
                found[(cname, stat.get("name"))] = stat.get("value")
    out = {}
    for key, pair in WANTED.items():
        if pair in found and isinstance(found[pair], (int, float)):
            out[key] = found[pair]
    return out


def roster_stats(athlete: dict) -> dict:
    splits = (athlete.get("statistics") or {}).get("splits") or {}
    return flatten_stats(splits.get("categories"))


def core_stats(slug: str, year: int, season_type: str, athlete_id: str) -> dict | None:
    url = (
        f"{CORE}/{slug}/seasons/{year}/types/{season_type}"
        f"/athletes/{athlete_id}/statistics"
    )
    try:
        payload = get_json(url)
    except urllib.error.HTTPError:
        return None
    splits = payload.get("splits") or {}
    return flatten_stats(splits.get("categories"))


def choose_season_type(slug: str, year: int, athlete_id: str, roster_apps) -> str | None:
    if not roster_apps:
        return "1"
    best = None
    for season_type in ("1", "2", "3"):
        stats = core_stats(slug, year, season_type, athlete_id)
        if not stats:
            continue
        apps = stats.get("appearances")
        if apps is None:
            continue
        gap = abs(float(apps) - float(roster_apps))
        if best is None or gap < best[0]:
            best = (gap, season_type)
        if gap <= 1:
            return season_type
    if best and best[0] <= 2:
        return best[1]
    return None


def is_goalkeeper(position: dict) -> bool:
    abbr = (position or {}).get("abbreviation") or ""
    name = (position or {}).get("displayName") or (position or {}).get("name") or ""
    return abbr.upper() in {"G", "GK"} or name.lower() == "goalkeeper"


def public_injury(injury: dict) -> dict:
    if not isinstance(injury, dict):
        return {"raw": str(injury)}
    drop = {"$ref", "links", "logos", "uid"}
    cleaned = {}
    for key, value in injury.items():
        if key in drop or key.startswith("$"):
            continue
        if isinstance(value, dict):
            cleaned[key] = public_injury(value)
        elif isinstance(value, list):
            cleaned[key] = [public_injury(item) if isinstance(item, dict) else item for item in value]
        else:
            cleaned[key] = value
    return cleaned


def absence_reason(player: dict) -> str | None:
    status = player.get("status") or {}
    kind = str(status.get("type") or "").lower()
    name = str(status.get("name") or "").lower()
    if kind and kind not in {"active"}:
        return f"status:{status.get('name') or kind}"
    if name and name not in {"active"}:
        return f"status:{status.get('name')}"
    for injury in player.get("injuries") or []:
        if not isinstance(injury, dict):
            continue
        texts = []
        for key in ("status", "abbreviation"):
            if isinstance(injury.get(key), str):
                texts.append(injury[key])
        details = injury.get("details") if isinstance(injury.get("details"), dict) else {}
        fantasy = details.get("fantasyStatus") if isinstance(details.get("fantasyStatus"), dict) else {}
        if isinstance(fantasy.get("description"), str):
            texts.append(fantasy["description"])
        blob = " ".join(texts).lower()
        if re.search(r"\bout\b|\bsuspended\b", blob):
            return "injury:" + " ".join(texts)
    return None


def all_calendar_dates(stamps: list) -> list:
    """Every date on the ESPN league calendar. Not a generated season."""
    dates = []
    pending = list(stamps or [])
    while pending:
        stamp = pending.pop(0)
        if isinstance(stamp, dict):
            nested = stamp.get("entries") or stamp.get("dates")
            if isinstance(nested, list):
                pending = list(nested) + pending
                continue
            stamp = stamp.get("startDate") or stamp.get("date")
        if not isinstance(stamp, str):
            continue
        day = parse_utc(stamp).date()
        if day not in dates:
            dates.append(day)
    dates.sort()
    return dates


def calendar_dates(stamps: list[str], today) -> list:
    dates = []
    for stamp in stamps or []:
        day = parse_utc(stamp).date()
        if day >= today and day not in dates:
            dates.append(day)
    dates.sort()
    if not dates:
        return []
    cluster = [dates[0]]
    for day in dates[1:]:
        if (day - cluster[-1]).days <= 2:
            cluster.append(day)
        else:
            break
    return cluster


def event_view(event: dict) -> dict | None:
    comps = event.get("competitions") or []
    comp = comps[0] if comps else {}
    status = (event.get("status") or comp.get("status") or {}).get("type") or {}
    sides = {}
    for row in comp.get("competitors") or []:
        team = row.get("team") or {}
        side = row.get("homeAway")
        if side not in {"home", "away"}:
            continue
        sides[side] = {
            "espn_team_id": str(team.get("id") or ""),
            "display_name": team.get("displayName") or team.get("name"),
            "abbrev": team.get("abbreviation") or team.get("shortDisplayName"),
        }
    if "home" not in sides or "away" not in sides:
        return None
    venue = event.get("venue") or comp.get("venue") or {}
    when = event.get("date") or comp.get("date")
    return {
        "event_id": str(event.get("id") or comp.get("id") or ""),
        "date": when,
        "date_et": iso_et(when) if when else None,
        "name": event.get("name"),
        "short_name": event.get("shortName"),
        "status": status.get("name"),
        "status_detail": status.get("description") or status.get("detail"),
        "completed": bool(status.get("completed")) or status.get("name") in FINAL_STATUS,
        "venue": venue.get("fullName") or venue.get("displayName"),
        "home": sides["home"],
        "away": sides["away"],
    }


def team_schedule_rows(payload: dict) -> list[dict]:
    rows = []
    for event in payload.get("events") or []:
        view = event_view(event)
        if view:
            rows.append(view)
    return rows


def scoreboard_fixtures(slug: str, dates: list) -> tuple[dict, list]:
    fixtures = {}
    failed = []
    for day in dates:
        stamp = day.strftime("%Y%m%d")
        try:
            day_board = get_json(f"{SITE}/{slug}/scoreboard?dates={stamp}")
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{stamp}: {exc}")
            continue
        for event in day_board.get("events") or []:
            view = event_view(event)
            if view and view["event_id"]:
                fixtures[view["event_id"]] = view
    return fixtures, failed


def club_fixture_rows(espn_id: str, fixtures: dict, source: str) -> list[dict]:
    rows = []
    for view in fixtures.values():
        ids = {view["home"]["espn_team_id"], view["away"]["espn_team_id"]}
        if espn_id not in ids:
            continue
        opponent = view["away"] if view["home"]["espn_team_id"] == espn_id else view["home"]
        rows.append({
            "event_id": view["event_id"],
            "date": view["date"],
            "date_et": view["date_et"],
            "name": view["name"],
            "short_name": view["short_name"],
            "home_away": "home" if view["home"]["espn_team_id"] == espn_id else "away",
            "opponent": opponent["display_name"],
            "opponent_abbrev": opponent["abbrev"],
            "opponent_espn_id": opponent["espn_team_id"],
            "status": view["status"],
            "status_detail": view["status_detail"],
            "completed": view["completed"],
            "venue": view["venue"],
            "home_name": view["home"]["display_name"],
            "away_name": view["away"]["display_name"],
            "source": source,
        })
    rows.sort(key=lambda row: row.get("date") or "")
    return rows


def current_season_coach(slug: str, year: int, espn_id: str) -> tuple[list | None, str]:
    """Current-season coaches only. Historical roster names are never stored."""
    url = f"{CORE}/{slug}/seasons/{year}/teams/{espn_id}/coaches?lang=en&region=us"
    blank = (
        "Left blank. The roster coach array is historical, not the current coach, "
        "so those names were not stored. "
        f"seasons/{year}/teams/{espn_id}/coaches returned no current-season coach."
    )
    try:
        payload = get_json(url)
    except Exception as exc:  # noqa: BLE001
        return None, f"current-season coaches request failed ({exc}); coach left blank"
    kept = []
    for item in payload.get("items") or []:
        ref = (item or {}).get("$ref")
        if not ref:
            continue
        try:
            coach = get_json(ref)
        except Exception:  # noqa: BLE001
            continue
        team_ref = ((coach.get("team") or {}).get("$ref") or "")
        if f"/seasons/{year}/" not in team_ref:
            continue
        name = " ".join(part for part in (coach.get("firstName"), coach.get("lastName")) if part).strip()
        if not name:
            continue
        kept.append({
            "espn_coach_id": str(coach.get("id") or ""),
            "name": name,
            "source": "espn_core_season_coaches",
        })
    if not kept:
        return None, blank
    return kept, "Stored from the current-season coaches list. Historical roster names were not used."


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fetch_league(league_key: str, slug: str, label: str, today) -> dict:
    summary = {"league": league_key, "label": label, "teams": 0, "players": 0, "errors": []}
    try:
        board = get_json(f"{SITE}/{slug}/scoreboard")
    except Exception as exc:  # noqa: BLE001
        summary["errors"].append(f"scoreboard failed: {exc}")
        return summary
    league_meta = (board.get("leagues") or [{}])[0]
    season = league_meta.get("season") or board.get("season") or {}
    year = (season.get("year") if isinstance(season, dict) else None) or board.get("season", {}).get("year")
    if not year:
        summary["errors"].append("no season year on scoreboard")
        return summary
    season_dates = all_calendar_dates(league_meta.get("calendar") or [])
    fixtures, fixture_failures = scoreboard_fixtures(slug, season_dates)
    for failure in fixture_failures:
        summary["errors"].append(f"scoreboard {failure}")
    try:
        teams_payload = get_json(f"{SITE}/{slug}/teams")
        raw_teams = teams_payload["sports"][0]["leagues"][0]["teams"]
    except Exception as exc:  # noqa: BLE001
        summary["errors"].append(f"teams failed: {exc}")
        return summary
    used_keys = set()
    season_type_cache = {"value": None, "picked": False}
    for wrap in raw_teams:
        team = wrap.get("team") or wrap
        espn_id = str(team.get("id") or "")
        display = team.get("displayName") or team.get("name") or espn_id
        base_key = slugify((team.get("slug") or display).split(".")[-1].replace("-", " "))
        team_key = base_key
        if team_key in used_keys:
            team_key = f"{base_key}_{espn_id}"
        used_keys.add(team_key)
        try:
            roster = get_json(f"{SITE}/{slug}/teams/{espn_id}/roster")
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"{display} roster failed: {exc}")
            continue
        try:
            recent_payload = get_json(f"{SITE}/{slug}/teams/{espn_id}/schedule")
            recent = team_schedule_rows(recent_payload)
        except Exception as exc:  # noqa: BLE001
            recent = []
            summary["errors"].append(f"{display} schedule failed: {exc}")
        athletes = roster.get("athletes") or []
        if season_type_cache["picked"] is False:
            probe = next((a for a in athletes if (roster_stats(a).get("appearances") or 0) >= 3), None)
            if probe:
                season_type_cache["value"] = choose_season_type(
                    slug, int(year), str(probe.get("id")), roster_stats(probe).get("appearances")
                )
                season_type_cache["picked"] = True
            elif athletes:
                season_type_cache["value"] = "1"
                season_type_cache["picked"] = True
        squad = []
        player_slugs = set()
        core_jobs = []
        for athlete in athletes:
            stats = roster_stats(athlete)
            core_jobs.append((athlete, stats))
        core_results = {}
        season_type = season_type_cache["value"]
        if season_type:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = {
                    pool.submit(core_stats, slug, int(year), season_type, str(athlete.get("id"))): str(athlete.get("id"))
                    for athlete, _stats in core_jobs
                }
                for future in as_completed(futures):
                    athlete_id = futures[future]
                    try:
                        core_results[athlete_id] = future.result()
                    except Exception:  # noqa: BLE001
                        core_results[athlete_id] = None
        injuries = []
        for athlete, base in core_jobs:
            athlete_id = str(athlete.get("id") or "")
            position = athlete.get("position") or {}
            name = athlete.get("displayName") or athlete.get("fullName") or athlete_id
            player_slug = slugify(name)
            if player_slug in player_slugs:
                player_slug = f"{player_slug}_{athlete_id}"
            player_slugs.add(player_slug)
            merged = dict(base)
            source = "espn_roster_splits"
            minutes_note = None
            core = core_results.get(athlete_id)
            if core:
                core_apps = core.get("appearances")
                base_apps = base.get("appearances")
                close = (
                    core_apps is not None
                    and base_apps is not None
                    and abs(float(core_apps) - float(base_apps)) <= 1
                )
                if close or (base_apps in (None, 0) and core_apps not in (None, 0)):
                    merged = dict(core)
                    source = f"espn_core_statistics_type_{season_type}"
                elif core.get("minutes") is not None and close:
                    merged["minutes"] = core["minutes"]
                    source = "espn_roster_splits+core_minutes"
                else:
                    minutes_note = "core season split did not match roster appearances; minutes left unset"
            elif season_type:
                minutes_note = "core statistics request failed; minutes left unset"
            else:
                minutes_note = "no core season type matched roster appearances; minutes left unset"
            if "minutes" not in merged:
                minutes_note = minutes_note or "minutes not in the roster split"
            status = athlete.get("status") or {}
            raw_injuries = [public_injury(item) for item in (athlete.get("injuries") or [])]
            if raw_injuries:
                injuries.append({"espn_player_id": athlete_id, "name": name, "injuries": raw_injuries})
            season_stats = {
                "source": source,
                "season_year": int(year),
                "season_display": roster.get("season", {}).get("displayName") if isinstance(roster.get("season"), dict) else season.get("displayName"),
            }
            for key in WANTED:
                if key in merged:
                    season_stats[key] = merged[key]
            if minutes_note and "minutes" not in season_stats:
                season_stats["minutes_note"] = minutes_note
            player = {
                "name": name,
                "slug": player_slug,
                "espn_player_id": athlete_id,
                "current_team": team_key,
                "league": league_key,
                "position": position.get("abbreviation") or position.get("displayName"),
                "position_name": position.get("displayName") or position.get("name"),
                "goalkeeper": is_goalkeeper(position),
                "jersey": athlete.get("jersey"),
                "age": athlete.get("age"),
                "height": athlete.get("displayHeight"),
                "weight": athlete.get("displayWeight"),
                "status": {
                    "id": status.get("id"),
                    "name": status.get("name"),
                    "type": status.get("type"),
                    "abbreviation": status.get("abbreviation"),
                },
                "injuries": raw_injuries,
                "on_current_roster": True,
                "season_stats": season_stats,
            }
            squad.append(player)
        club_fixtures = club_fixture_rows(espn_id, fixtures, "espn_scoreboard_calendar")
        coach, coach_note = (None, "no season year; coach left blank")
        if year:
            coach, coach_note = current_season_coach(slug, int(year), espn_id)
        recent_rows = []
        for view in recent:
            ids = {view["home"]["espn_team_id"], view["away"]["espn_team_id"]}
            if espn_id not in ids:
                continue
            opponent = view["away"] if view["home"]["espn_team_id"] == espn_id else view["home"]
            recent_rows.append({
                "event_id": view["event_id"],
                "date": view["date"],
                "date_et": view["date_et"],
                "name": view["name"],
                "short_name": view["short_name"],
                "home_away": "home" if view["home"]["espn_team_id"] == espn_id else "away",
                "opponent": opponent["display_name"],
                "opponent_abbrev": opponent["abbrev"],
                "opponent_espn_id": opponent["espn_team_id"],
                "status": view["status"],
                "completed": view["completed"],
                "venue": view["venue"],
                "source": "espn_team_schedule",
            })
        synced = datetime.now(timezone.utc).isoformat()
        team_doc = {
            "team_key": team_key,
            "league": league_key,
            "display_name": display,
            "abbrev": team.get("abbreviation"),
            "espn_team_id": espn_id,
            "espn_slug": team.get("slug"),
            "roster": [
                {
                    "name": p["name"],
                    "slug": p["slug"],
                    "position": p["position"],
                    "jersey": p["jersey"],
                    "espn_player_id": p["espn_player_id"],
                    "age": p["age"],
                    "goalkeeper": p["goalkeeper"],
                    "status_name": (p.get("status") or {}).get("name"),
                }
                for p in squad
            ],
            "squad": squad,
            "roster_size": len(squad),
            "roster_last_synced": synced,
            "injuries": injuries,
            "injuries_last_synced": synced,
            "injuries_note": (
                "Injury rows are the ESPN roster injuries arrays. "
                "Empty means the feed had none, not that a report was invented."
            ),
            "coach": coach,
            "coach_note": coach_note,
            "schedule": club_fixtures,
            "schedule_last_synced": synced,
            "schedule_window": {
                "kind": "league_scoreboard_calendar",
                "dates": [day.isoformat() for day in season_dates],
                "source": "espn scoreboard calendar for this league season; one scoreboard?dates= request per listed date",
                "as_of": today.isoformat(),
                "failed_dates": fixture_failures,
            },
            "recent_results": recent_rows,
            "schedule_note": (
                "schedule is this club's games on the ESPN league scoreboard calendar "
                "(dates the feed listed, not a generated calendar). "
                "recent_results is only the short team schedule endpoint payload. "
                "Dates the scoreboard did not return were not invented."
            ),
        }
        club_dir = ROOT / league_key / team_key
        write_json(club_dir / "team.json", team_doc)
        for player in squad:
            write_json(club_dir / "players" / f"{player['slug']}.json", player)
        summary["teams"] += 1
        summary["players"] += len(squad)
        print(f"  {league_key}: {display} squad {len(squad)} fixtures {len(club_fixtures)} injuries {len(injuries)}", flush=True)
    summary["matchweek_dates"] = [day.isoformat() for day in season_dates]
    summary["fixtures"] = len(fixtures)
    summary["season_year"] = int(year)
    summary["minutes_season_type"] = season_type_cache["value"]
    return summary


def load_league(league_key: str) -> list[dict]:
    league_dir = ROOT / league_key
    teams = []
    if not league_dir.is_dir():
        return teams
    for team_json in sorted(league_dir.glob("*/team.json")):
        teams.append(json.loads(team_json.read_text(encoding="utf-8")))
    return teams


def team_rates(team: dict) -> dict:
    players = []
    appearances = []
    gk_conceded = 0.0
    gk_seen = False
    for player in team.get("squad") or []:
        stats = player.get("season_stats") or {}
        reason = absence_reason(player)
        apps = stats.get("appearances")
        if isinstance(apps, (int, float)):
            appearances.append(float(apps))
        if player.get("goalkeeper") and isinstance(stats.get("goals_conceded"), (int, float)):
            gk_conceded += float(stats["goals_conceded"])
            gk_seen = True
        players.append({
            "name": player.get("name"),
            "slug": player.get("slug"),
            "position": player.get("position"),
            "goalkeeper": bool(player.get("goalkeeper")),
            "absent": reason,
            "stats": stats,
        })
    team_games = max(appearances) if appearances else 0.0
    return {
        "team_key": team.get("team_key"),
        "display_name": team.get("display_name"),
        "abbrev": team.get("abbrev") or team.get("team_key"),
        "espn_team_id": str(team.get("espn_team_id") or ""),
        "players": players,
        "team_games": team_games,
        "ga_per_game": (gk_conceded / team_games) if gk_seen and team_games else None,
    }


def available_totals(side: dict) -> dict:
    totals = {key: 0.0 for key in ("shots", "shots_on_target", "goals", "assists", "own_goals", "yellow_cards", "red_cards", "minutes")}
    have_minutes = False
    shooters = []
    for player in side["players"]:
        if player["absent"]:
            continue
        stats = player["stats"]
        row = {"player": player, "w_shots": float(stats.get("shots") or 0), "w_assists": float(stats.get("assists") or 0), "w_og": float(stats.get("own_goals") or 0)}
        shooters.append(row)
        for key in totals:
            if key == "minutes":
                if isinstance(stats.get("minutes"), (int, float)):
                    totals["minutes"] += float(stats["minutes"])
                    have_minutes = True
            elif isinstance(stats.get(key), (int, float)):
                totals[key] += float(stats[key])
    return {"totals": totals, "shooters": shooters, "have_minutes": have_minutes and totals["minutes"] > 0}


def expected_minutes(pack: dict, extra_time: bool = False) -> dict[str, float] | None:
    if not pack["have_minutes"]:
        return None
    total = pack["totals"]["minutes"]
    out = {}
    for row in pack["shooters"]:
        minutes = row["player"]["stats"].get("minutes")
        if isinstance(minutes, (int, float)) and minutes > 0:
            scaled = float(minutes) / total * MATCH_MINUTES
            # Scaling the available squad to 11x90 can print a player slightly
            # over 90, or well over it for someone who played every match.
            # Cap at 90 unless extra time was passed in explicitly.
            # The excess is not given to another player.
            if not extra_time:
                scaled = min(90.0, scaled)
            out[row["player"]["slug"]] = scaled
        else:
            out[row["player"]["slug"]] = 0.0
    return out


def side_lambda(side_pack: dict, games: float, opp_ga: float | None, league_ga: float | None, venue_mult: float):
    shots = side_pack["totals"]["shots"]
    if games <= 0 or shots <= 0:
        return 0.0, "NO_SHOT_VOLUME"
    base = shots / games
    if opp_ga is None or not league_ga:
        factor = 1.0
        note = "DEFENSE_NEUTRAL"
    else:
        factor = min(DEFENSE_CLAMP[1], max(DEFENSE_CLAMP[0], opp_ga / league_ga))
        note = "gk_goals_conceded"
    return base * factor * venue_mult, note


def blank_line():
    return {"goals": 0, "assists": 0, "shots": 0, "shots_on_target": 0, "yellow_cards": 0, "red_cards": 0, "own_goals": 0}


def simulate_once(home: dict, away: dict, league_ga: float | None, rng: random.Random, extra_time: bool = False) -> dict:
    packs = {id(home): available_totals(home), id(away): available_totals(away)}
    minutes = {
        id(home): expected_minutes(packs[id(home)], extra_time),
        id(away): expected_minutes(packs[id(away)], extra_time),
    }
    lam = {}
    notes = {}
    for side, opp, mult in ((home, away, HOME_SHOT_MULT), (away, home, AWAY_SHOT_MULT)):
        lam[id(side)], notes[id(side)] = side_lambda(
            packs[id(side)], side["team_games"], opp["ga_per_game"], league_ga, mult
        )
    lines = {}
    for side in (home, away):
        for player in side["players"]:
            lines[player["slug"]] = blank_line()
            if minutes[id(side)] is not None:
                lines[player["slug"]]["minutes"] = minutes[id(side)].get(player["slug"], 0.0)
    score = {id(home): 0, id(away): 0}
    for side, opp in ((home, away), (away, home)):
        pack = packs[id(side)]
        n_shots = poisson(lam[id(side)], rng)
        weights = [row["w_shots"] for row in pack["shooters"]]
        assist_weights = [row["w_assists"] for row in pack["shooters"]]
        goals_total = pack["totals"]["goals"]
        assists_total = pack["totals"]["assists"]
        assist_rate = min(1.0, assists_total / goals_total) if goals_total > 0 else 0.0
        for _ in range(n_shots):
            if sum(weights) <= 0:
                break
            idx = pick_weighted(rng, weights)
            row = pack["shooters"][idx]
            stats = row["player"]["stats"]
            line = lines[row["player"]["slug"]]
            line["shots"] += 1
            player_shots = float(stats.get("shots") or 0)
            player_sot = float(stats.get("shots_on_target") or 0)
            player_goals = float(stats.get("goals") or 0)
            p_sot = (player_sot / player_shots) if player_shots > 0 else 0.0
            on_target = rng.random() < p_sot
            if on_target:
                line["shots_on_target"] += 1
                p_goal = (player_goals / player_sot) if player_sot > 0 else 0.0
                if rng.random() < p_goal:
                    line["goals"] += 1
                    score[id(side)] += 1
                    if assist_rate > 0 and sum(assist_weights) > 0 and rng.random() < assist_rate:
                        choices = [i for i, weight in enumerate(assist_weights) if weight > 0 and i != idx]
                        chosen_weights = [assist_weights[i] for i in choices]
                        if chosen_weights and sum(chosen_weights) > 0:
                            assist_idx = choices[pick_weighted(rng, chosen_weights)]
                            lines[pack["shooters"][assist_idx]["player"]["slug"]]["assists"] += 1
        og_weights = [row["w_og"] for row in pack["shooters"]]
        og_lambda = (pack["totals"]["own_goals"] / side["team_games"]) if side["team_games"] else 0.0
        for _ in range(poisson(og_lambda, rng)):
            score[id(opp)] += 1
            if sum(og_weights) > 0:
                og_idx = pick_weighted(rng, og_weights)
                lines[pack["shooters"][og_idx]["player"]["slug"]]["own_goals"] += 1
        minute_map = minutes[id(side)] or {}
        for row in pack["shooters"]:
            stats = row["player"]["stats"]
            slug = row["player"]["slug"]
            season_minutes = stats.get("minutes")
            if isinstance(season_minutes, (int, float)) and season_minutes > 0 and minute_map:
                scale = minute_map.get(slug, 0.0) / float(season_minutes)
            elif side["team_games"] and isinstance(stats.get("appearances"), (int, float)):
                scale = float(stats["appearances"]) / side["team_games"]
            else:
                scale = 0.0
            for card_key in ("yellow_cards", "red_cards"):
                season_cards = stats.get(card_key)
                if not isinstance(season_cards, (int, float)) or scale <= 0:
                    continue
                lines[slug][card_key] += poisson(float(season_cards) * scale, rng)
    return {
        "home_goals": score[id(home)],
        "away_goals": score[id(away)],
        "lines": lines,
        "notes": {home["abbrev"]: notes[id(home)], away["abbrev"]: notes[id(away)]},
        "minutes_known": {home["abbrev"]: minutes[id(home)] is not None, away["abbrev"]: minutes[id(away)] is not None},
        "lambdas": {home["abbrev"]: lam[id(home)], away["abbrev"]: lam[id(away)]},
    }


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def proof_match(league_key: str, n: int, seed: int) -> dict:
    teams = load_league(league_key)
    rates = [team_rates(team) for team in teams]
    by_event = {}
    for team in teams:
        for row in team.get("schedule") or []:
            if row.get("completed") or row.get("status") in FINAL_STATUS:
                continue
            event_id = row.get("event_id")
            current = by_event.get(event_id)
            if current is None or (row.get("home_away") == "home" and current.get("home_away") != "home"):
                by_event[event_id] = row
    chosen = None
    for row in sorted(by_event.values(), key=lambda item: item.get("date") or ""):
        home = next((side for side in rates if side["display_name"] == row.get("home_name")), None)
        away = next((side for side in rates if side["display_name"] == row.get("away_name")), None)
        if home and away:
            chosen = row
            break
    if not chosen:
        return {"league": league_key, "error": "no upcoming fixture with both squads loaded", "teams": len(teams)}
    home = next(side for side in rates if side["display_name"] == chosen["home_name"])
    away = next(side for side in rates if side["display_name"] == chosen["away_name"])
    ga_values = [side["ga_per_game"] for side in rates if side["ga_per_game"] is not None]
    league_ga = mean(ga_values) if ga_values else None
    rng = random.Random(seed)
    home_goals = []
    away_goals = []
    acc = {}
    notes = None
    minutes_known = None
    lambdas = None
    max_player_minutes = None
    for _ in range(n):
        sim = simulate_once(home, away, league_ga, rng)
        home_goals.append(sim["home_goals"])
        away_goals.append(sim["away_goals"])
        notes = sim["notes"]
        minutes_known = sim["minutes_known"]
        lambdas = sim["lambdas"]
        seen = [line["minutes"] for line in sim["lines"].values() if "minutes" in line]
        if seen:
            max_player_minutes = max(seen)
        for slug, line in sim["lines"].items():
            bucket = acc.setdefault(slug, blank_line())
            for key in bucket:
                bucket[key] += line[key]
            if "minutes" in line:
                bucket["minutes"] = line["minutes"]
    names = {}
    absent = []
    for side in (home, away):
        for player in side["players"]:
            names[player["slug"]] = (side["abbrev"], player["name"], player["position"])
            if player["absent"]:
                absent.append(f"{player['name']} ({player['absent']})")
    def player_rows(abbrev: str):
        rows = []
        for slug, (side_abbrev, name, position) in names.items():
            if side_abbrev != abbrev or slug not in acc:
                continue
            line = acc[slug]
            row = {key: line[key] / n for key in ("goals", "assists", "shots", "shots_on_target", "yellow_cards", "red_cards", "own_goals")}
            row["name"] = name
            row["position"] = position
            if "minutes" in line:
                row["minutes"] = line["minutes"]
            if row["shots"] > 0 or row["goals"] > 0 or row["assists"] > 0 or row.get("minutes", 0) >= 20:
                rows.append(row)
        rows.sort(key=lambda item: (item["shots"], item["goals"]), reverse=True)
        return rows[:6]

    return {
        "league": league_key,
        "teams": len(teams),
        "event": chosen.get("name"),
        "short_name": chosen.get("short_name"),
        "date": chosen.get("date"),
        "date_et": chosen.get("date_et"),
        "status": chosen.get("status"),
        "venue": chosen.get("venue"),
        "n": n,
        "seed": seed,
        "home": home["display_name"],
        "away": away["display_name"],
        "home_abbrev": home["abbrev"],
        "away_abbrev": away["abbrev"],
        "home_mean": mean(home_goals),
        "away_mean": mean(away_goals),
        "home_players": player_rows(home["abbrev"]),
        "away_players": player_rows(away["abbrev"]),
        "notes": notes,
        "lambdas": lambdas,
        "minutes_known": minutes_known,
        "max_player_minutes": max_player_minutes,
        "league_ga": league_ga,
        "absent": absent,
        "home_shot_mult": HOME_SHOT_MULT,
        "away_shot_mult": AWAY_SHOT_MULT,
    }


def format_player(row: dict, minutes_known: bool) -> str:
    minutes = f"{row['minutes']:.0f}min" if minutes_known and "minutes" in row else "min=n/a"
    extra = ""
    if row["yellow_cards"] >= 0.03 or row["red_cards"] >= 0.01:
        extra += f" {row['yellow_cards']:.2f}yc {row['red_cards']:.2f}rc"
    if row["own_goals"] >= 0.02:
        extra += f" {row['own_goals']:.2f}og"
    return (
        f"    {row['name']} ({row['position']}) "
        f"{row['goals']:.2f}g {row['assists']:.2f}a {row['shots']:.2f}sh {row['shots_on_target']:.2f}sot {minutes}{extra}"
    )


def print_proof(result: dict) -> None:
    if result.get("error"):
        print(f"{result['league']}: {result['error']} (teams loaded {result.get('teams')})")
        return
    print(
        f"{result['league']}  {result['event']}  {result['date_et']}  status {result['status']}"
    )
    print(
        f"  N={result['n']} seed={result['seed']}  "
        f"home shot x{result['home_shot_mult']} away shot x{result['away_shot_mult']}  "
        f"league GK GA/game {None if result['league_ga'] is None else round(result['league_ga'], 2)}"
    )
    print(
        f"  mean score {result['home_abbrev']} {result['home_mean']:.2f} - "
        f"{result['away_mean']:.2f} {result['away_abbrev']}  "
        f"exp shots {result['lambdas'][result['home_abbrev']]:.2f}/{result['lambdas'][result['away_abbrev']]:.2f} "
        f"({result['notes'][result['home_abbrev']]}/{result['notes'][result['away_abbrev']]})"
    )
    cap = result.get("max_player_minutes")
    print("  max player minutes " + ("unset" if cap is None else f"{cap:.2f}"))
    if result["absent"]:
        print("  absences: " + "; ".join(result["absent"]))
    else:
        print("  absences: none on the feed")
    for label, key in ((result["home_abbrev"], "home_players"), (result["away_abbrev"], "away_players")):
        known = result["minutes_known"][label]
        print(f"  {label}")
        rows = result[key]
        if not rows:
            print("    no player shot share")
        for row in rows:
            print(format_player(row, known))


def selftest() -> None:
    def player(name, shots, sot, goals, assists, minutes, apps=10, og=0, yc=1, gk=False, ga=0):
        return {
            "name": name,
            "slug": slugify(name),
            "position": "GK" if gk else "F",
            "goalkeeper": gk,
            "absent": None,
            "stats": {
                "shots": shots,
                "shots_on_target": sot,
                "goals": goals,
                "assists": assists,
                "minutes": minutes,
                "appearances": apps,
                "own_goals": og,
                "yellow_cards": yc,
                "red_cards": 0,
                "goals_conceded": ga,
            },
        }
    home = {
        "team_key": "home",
        "display_name": "Home",
        "abbrev": "HOM",
        "espn_team_id": "1",
        "team_games": 10,
        "ga_per_game": 1.0,
        "players": [
            player("Keeper Home", 0, 0, 0, 0, 900, gk=True, ga=10, yc=0),
            player("Star Home", 40, 16, 8, 2, 800),
            player("Mate Home", 20, 8, 3, 5, 700),
        ],
    }
    away = {
        "team_key": "away",
        "display_name": "Away",
        "abbrev": "AWY",
        "espn_team_id": "2",
        "team_games": 10,
        "ga_per_game": 1.5,
        "players": [
            player("Keeper Away", 0, 0, 0, 0, 900, gk=True, ga=15, yc=0),
            player("Star Away", 30, 12, 6, 1, 780),
            player("Mate Away", 15, 5, 2, 4, 650),
        ],
    }
    rng = random.Random(1)
    home_goals = []
    away_goals = []
    shots = []
    for _ in range(300):
        sim = simulate_once(home, away, 1.25, rng)
        home_goals.append(sim["home_goals"])
        away_goals.append(sim["away_goals"])
        shots.append(sim["lines"][slugify("Star Home")]["shots"])
        assert sim["lines"][slugify("Keeper Home")]["shots"] == 0
    assert 0.4 < mean(home_goals) < 4.5, mean(home_goals)
    assert mean(home_goals) > mean(away_goals)
    assert mean(shots) > 1
    capped = simulate_once(home, away, 1.25, random.Random(1))
    for line in capped["lines"].values():
        if "minutes" in line:
            assert line["minutes"] <= 90.0, line["minutes"]
    extra = simulate_once(home, away, 1.25, random.Random(1), extra_time=True)
    assert extra["lines"][slugify("Keeper Home")]["minutes"] > 90
    print(f"selftest ok home {mean(home_goals):.2f} away {mean(away_goals):.2f}")


def refresh_fixtures(selected, today) -> None:
    """Pull the league scoreboard calendar into existing team.json files.

    Does not rewrite squads or player files.
    """
    for key, slug, label in selected:
        print(f"{label}", flush=True)
        try:
            board = get_json(f"{SITE}/{slug}/scoreboard")
        except Exception as exc:  # noqa: BLE001
            print(f"  ERROR scoreboard failed: {exc}", flush=True)
            continue
        league_meta = (board.get("leagues") or [{}])[0]
        season = league_meta.get("season") or {}
        year = season.get("year") if isinstance(season, dict) else None
        season_dates = all_calendar_dates(league_meta.get("calendar") or [])
        print(f"  calendar dates {len(season_dates)} season {year}", flush=True)
        if not season_dates:
            print("  ERROR calendar empty; schedules left as they were", flush=True)
            continue
        fixtures, failed = scoreboard_fixtures(slug, season_dates)
        print(f"  events {len(fixtures)} failed dates {len(failed)}", flush=True)
        synced = datetime.now(timezone.utc).isoformat()
        league_dir = ROOT / key
        for team_json in sorted(league_dir.glob("*/team.json")):
            doc = json.loads(team_json.read_text(encoding="utf-8"))
            espn_id = str(doc.get("espn_team_id") or "")
            rows = club_fixture_rows(espn_id, fixtures, "espn_scoreboard_calendar")
            if rows:
                if failed:
                    kept = {row.get("event_id"): row for row in (doc.get("schedule") or [])}
                    for row in rows:
                        kept[row["event_id"]] = row
                    rows = sorted(kept.values(), key=lambda row: row.get("date") or "")
                doc["schedule"] = rows
            elif not failed:
                doc["schedule_gap"] = (
                    "ESPN calendar scoreboards had no events for this club. "
                    "Previous schedule left in place. Nothing was invented."
                )
            coach, coach_note = (None, "no season year on the scoreboard; coach left blank")
            if year and espn_id:
                coach, coach_note = current_season_coach(slug, int(year), espn_id)
            doc["coach"] = coach
            doc["coach_note"] = coach_note
            doc["schedule_last_synced"] = synced
            doc["schedule_window"] = {
                "kind": "league_scoreboard_calendar",
                "dates": [day.isoformat() for day in season_dates],
                "source": "espn scoreboard calendar for this league season; one scoreboard?dates= request per listed date",
                "as_of": today.isoformat(),
                "failed_dates": failed,
                "events": len(rows) if rows else len(doc.get("schedule") or []),
            }
            doc["schedule_note"] = (
                "schedule is this club's games on the ESPN league scoreboard calendar "
                "(dates the feed listed, not a generated calendar). "
                "recent_results is still only the short team schedule endpoint payload. "
                "Dates the scoreboard did not return were not invented."
            )
            write_json(team_json, doc)
            print(f"  {key}: {doc.get('display_name')} fixtures {len(doc.get('schedule') or [])} coach {'yes' if coach else 'blank'}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="soccer chance sim")
    parser.add_argument("command", choices=("fetch", "proof", "selftest", "refresh"))
    parser.add_argument("--n", type=int, default=200)
    parser.add_argument("--seed", type=int, default=20260930)
    parser.add_argument("--league", action="append", choices=[row[0] for row in LEAGUES])
    args = parser.parse_args()
    selected = [row for row in LEAGUES if not args.league or row[0] in args.league]
    if args.command == "selftest":
        selftest()
        return
    if args.command == "refresh":
        refresh_fixtures(selected, now_et().date())
        return
    if args.command == "fetch":
        today = now_et().date()
        print(f"fetch as of {today.isoformat()} ET", flush=True)
        for key, slug, label in selected:
            print(f"{label}", flush=True)
            summary = fetch_league(key, slug, label, today)
            print(
                f"  done {key}: teams {summary['teams']} players {summary.get('players')} "
                f"fixtures {summary.get('fixtures')} dates {summary.get('matchweek_dates')} "
                f"core type {summary.get('minutes_season_type')}",
                flush=True,
            )
            for err in summary["errors"]:
                print(f"  ERROR {err}", flush=True)
        return
    for key, _slug, _label in selected:
        print_proof(proof_match(key, args.n, args.seed))


if __name__ == "__main__":
    main()
