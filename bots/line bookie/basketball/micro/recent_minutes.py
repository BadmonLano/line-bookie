# -*- coding: utf-8 -*-
r"""
recent_minutes.py - this season's REAL minutes per player from ESPN box scores (2026-10-17).

Why: the rotation was built from last season's MPG plus the depth chart only. Rookies, new
signings and players whose role changed had no current-season signal until 3 regular-season
games were in the game logs, so the 11th-13th man on the season prior often got 0 sim minutes
while really playing 20-27 (Luka Garza / Devin Carter, BOS, preseason). This file stores every
completed game's minutes this season (preseason included); roster_adjust.apply_role uses it.

Updater job 'recent_minutes' (12h, isolated child): fetches only games not cached yet.
File: data\priors\recent_minutes_<season>.json  (BB_RECENT_MIN_FILE = other path, tests)
  {"season", "updated_at", "games": {event_id: {"date", "type", "home", "away"}},
   "players": {team_folder: {name_key: [[date, type, min], ...]}}}
"""
import json
import os
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
_CACHE = {}


def key(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for x in (" jr", " sr", " iii", " ii", " iv"):
        t = t.replace(x, "")
    return "".join(c for c in t if c.isalnum())


def path(season=None):
    if os.environ.get("BB_RECENT_MIN_FILE"):
        return Path(os.environ["BB_RECENT_MIN_FILE"])
    import jengine as sim
    if season is None:
        import updater as UP
        season = UP.current_season()
    return Path(sim.KALSHI_DIR) / "priors" / f"recent_minutes_{season}.json"


def load():
    p = path()
    try:
        mt = p.stat().st_mtime
    except OSError:
        return {}
    if _CACHE.get("p") == str(p) and _CACHE.get("mt") == mt:
        return _CACHE["d"]
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    _CACHE.update(p=str(p), mt=mt, d=d)
    return d


def player_minutes(team, name, kinds=("Preseason", "Regular Season")):
    """[(date, type, min)] this season for this player on this team."""
    rows = ((load().get("players") or {}).get(team) or {}).get(key(name)) or []
    return [r for r in rows if r[1] in kinds]


def refresh(dry=False, limit=200):
    import updater as UP
    import autopsy as AU
    import lineup_rest as LR
    p = path()
    try:
        blob = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        blob = {}
    blob.setdefault("season", UP.current_season())
    games, players = blob.setdefault("games", {}), blob.setdefault("players", {})
    now = datetime.now(timezone.utc)
    new, errs = 0, 0
    for g in UP.all_games():
        if new >= limit:
            break
        if not g["tip"] or g["tip"] > now or g["event_id"] in games:
            continue
        if g.get("season_type") not in ("Preseason", "Regular Season", "Play-In", "Postseason"):
            continue
        try:
            a = AU.parse_final(AU.fetch_summary(g["event_id"]))
        except Exception:                            # noqa: BLE001
            errs += 1; continue
        if not a or not a.get("final"):
            continue
        d = LR.et_day(g["tip"].strftime("%Y-%m-%dT%H:%MZ"))
        games[g["event_id"]] = {"date": d, "type": g.get("season_type"), "home": g["home"], "away": g["away"]}
        for side in ("home", "away"):
            t = players.setdefault(g[side], {})
            for r in a[side]["players"]:
                t.setdefault(key(r["name"]), []).append([d, g.get("season_type"), r.get("min") or 0])
        new += 1
    blob["updated_at"] = now.isoformat(timespec="seconds")
    if not dry and new:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(blob), encoding="utf-8")
        os.replace(tmp, p)
    return f"{new} new games boxed ({len(games)} total){f', {errs} fetch errors' if errs else ''}"
