r"""injury_sync.py - live NBA injury report (ESPN public feed, no key) reconciled with the sim (2026-10-26).

fetch()            -> {"fetched_at", "teams": {folder: {player: {"status", "date", "short"}}}}; cached
                      in data\injury_live.json for LIVE_TTL_MIN minutes.
team_live(folder)  -> {player: {...}} for one team (cached feed).
roster_adjust.team_overrides() folds it in UNDER the manual block and pre-tip lineups:
  live 'Out'                          -> out
  player file Out, live Day-To-Day / Questionable / Probable / not listed at all -> available
Env: LB_LIVE_INJURIES=0 turns it off. Never raises (feed down -> {})."""
import json
import os
import unicodedata
import re
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "data" / "injury_live.json"
URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
LIVE_TTL_MIN = 20


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]", "", s).strip()


def on():
    return os.environ.get("LB_LIVE_INJURIES", "1") not in ("0", "", "off")


def _folders():
    import jengine as sim
    cfg = sim.load_teams_config()
    return {norm(v.get("display_name")): k for k, v in cfg.items()}


OVERLAY = HERE.parent / "data" / "news" / "injury_overlay.json"


def _overlay(c):
    """2026-10-30 news_intake: verified status changes (2+ sources / trusted tier, live roster checked) that are
    NEWER than the ESPN injury row are layered on top. Add-only in memory; the ESPN cache file is never rewritten."""
    try:
        if not c or os.environ.get("LB_NEWS_OVERLAY", "1") in ("0", "off"):
            return c
        ov = json.loads(OVERLAY.read_text(encoding="utf-8"))
        c = json.loads(json.dumps(c))
        n = 0
        for folder, pl in (ov.get("teams") or {}).items():
            tm = c.setdefault("teams", {}).setdefault(folder, {})
            have = {norm(k): k for k in tm}
            for name, v in pl.items():
                k = have.get(norm(name))
                cur = tm.get(k) if k else None
                if cur and str(cur.get("date") or "") >= str(v.get("date") or ""):
                    continue
                if not cur and str(v.get("status") or "").lower() in ("available", "probable"):
                    continue
                tm[k or name] = dict(v, overlay="news_intake"); n += 1
        if n:
            c["news_overlay"] = {"applied": n, "updated": ov.get("updated")}
        return c
    except (OSError, ValueError):
        return c


def fetch(force=False, ttl=None):
    return _overlay(_fetch(force=force, ttl=ttl))


def _fetch(force=False, ttl=None):
    if not on():
        return {}
    try:
        c = json.loads(CACHE.read_text(encoding="utf-8"))
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(c["fetched_at"])).total_seconds() / 60
        if age < (LIVE_TTL_MIN if ttl is None else ttl) and not force:
            return c
    except (OSError, ValueError, KeyError):
        pass
    try:
        import httpx
        d = httpx.get(URL, timeout=20).json()
        fmap = _folders()
        teams = {}
        for g in d.get("injuries") or []:
            folder = fmap.get(norm(g.get("displayName")))
            if not folder:
                continue
            teams[folder] = {i["athlete"]["displayName"]: {"status": i.get("status"), "date": i.get("date"),
                                                          "short": (i.get("shortComment") or "")[:200]}
                             for i in g.get("injuries") or [] if i.get("athlete")}
        c = {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": URL, "teams": teams}
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE.with_suffix(".tmp"); tmp.write_text(json.dumps(c, indent=1), encoding="utf-8"); tmp.replace(CACHE)
        return c
    except Exception:                                # noqa: BLE001
        try:
            return json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}


def team_live(folder):
    return (fetch().get("teams") or {}).get(folder) or {}


def merge_live(folder, o, roster_status):
    """roster_status: {player name: player-file injury_status}. Adds to o['out'] / o['available'];
    manual entries and pre-tip inactives win. Records what it did in o['live_injuries']."""
    if not on():
        return o
    live = team_live(folder)
    if not live and not (fetch().get("teams")):
        return o                                     # feed down: change nothing
    lv = {norm(k): v for k, v in live.items()}
    manual_out = {norm(n) for n in o.get("out") or []}
    manual_av = {norm(n) for n in o.get("available") or []}
    add_out, add_av = [], []
    for name, fst in roster_status.items():
        k = norm(name); s = str((lv.get(k) or {}).get("status") or "").lower()
        file_out = str(fst or "").lower() == "out"
        if s == "out" and k not in manual_av and k not in manual_out:
            add_out.append(name)
        elif file_out and s != "out" and k not in manual_out:
            add_av.append(name)                       # file says Out, live says DTD / questionable / not listed
    if add_out:
        o["out"] = sorted(set(o.get("out") or []) | set(add_out))
    if add_av:
        o["available"] = sorted(set(o.get("available") or []) | set(add_av))
    if add_out or add_av:
        o["live_injuries"] = {"out": add_out, "available": add_av, "fetched_at": fetch().get("fetched_at")}
        o.setdefault("note", "live injury report")
    return o
