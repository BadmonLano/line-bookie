# -*- coding: utf-8 -*-
r"""
lineups.py - pre-tip confirmed starters, inactives and minutes limits (2026-10-17).

Run by the updater's 'lineups' job inside 35..0 minutes of tip (once confirmed, it stops).
  starters / inactives   NBA's public daily lineups feed (the data behind nba.com's
                         "Today's Starting Lineups"): lineupStatus Confirmed/Expected,
                         position for the five starters, rosterStatus Active/Inactive.
                         Fallback: ESPN game summary starters once the box score lists them.
  minutes limits         ESPN league injuries feed: comments that mention a minutes
                         restriction/limit -> a cap (the number if given, else DEFAULT_CAP).
Writes data\teams\<folder>\pretip.json. roster_adjust.team_overrides() merges it for that
game date only (manual overrides.json always wins). Starters/inactives are used only when the
feed says Confirmed; minutes caps whenever found. No keys, no tokens.
"""
import json
import re
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.nba.com/", "Accept": "application/json"}
NBA_DAILY = "https://stats.nba.com/js/data/leaders/00_daily_lineups_{ymd}.json"
ESPN_INJ = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
ESPN_SUM = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={eid}"
DEFAULT_CAP = 24
SLOTS = ("PG", "SG", "SF", "PF", "C")
RX_LIMIT = re.compile(r"minutes? (restriction|limit)|limited minutes|on a minutes", re.I)
RX_NOLIMIT = re.compile(r"no (?:minutes )?(?:restriction|limit)s?|without (?:a |any )?(?:minutes )?(?:restriction|limit)s?|restrictions? (?:lifted|removed)", re.I)   # 2026-10-20
RX_NUM = re.compile(r"(\d{1,2})\s*(?:-|to)?\s*(?:\d{1,2}\s*)?minutes?", re.I)


def plain(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).strip()


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def et_today():
    now = datetime.now(timezone.utc)
    try:
        import lineup_rest as LR
        return LR.et_day(now.strftime("%Y-%m-%dT%H:%MZ"))
    except Exception:                                # noqa: BLE001
        return (now - timedelta(hours=4)).date().isoformat()


def nba_daily(day):
    """{canon abbr: {'status', 'starters': {name: slot}, 'inactive': [names], 'ts'}}"""
    import teamabbr as TA
    d = _get(NBA_DAILY.format(ymd=day.replace("-", "")))
    out = {}
    for g in d.get("games") or []:
        for side in ("homeTeam", "awayTeam"):
            t = g.get(side) or {}
            ab = TA.canon(t.get("teamAbbreviation"))
            pl = t.get("players") or []
            st = {plain(p.get("playerName")): p.get("position") for p in pl if p.get("position") in SLOTS}
            stat = {p.get("lineupStatus") for p in pl if p.get("position") in SLOTS}
            out[ab] = {"status": "Confirmed" if stat == {"Confirmed"} else ("Expected" if st else "none"),
                       "starters": st,
                       "inactive": [plain(p.get("playerName")) for p in pl
                                    if str(p.get("rosterStatus") or "").lower() == "inactive"],
                       "ts": max((p.get("timestamp") or "" for p in pl), default="")}
    return out


def espn_starters(event_id):
    """{espn abbr: [names]} from the ESPN summary box score once it lists starters."""
    d = _get(ESPN_SUM.format(eid=event_id))
    out = {}
    for p in (d.get("boxscore") or {}).get("players") or []:
        ab = (p.get("team") or {}).get("abbreviation")
        st = (p.get("statistics") or [{}])[0].get("athletes") or []
        names = [plain(a["athlete"]["displayName"]) for a in st if a.get("starter")]
        if ab and len(names) == 5:
            out[ab] = names
    return out


def minutes_limits():
    """{team display name: {name: cap}} from ESPN injury comments that mention a limit."""
    d = _get(ESPN_INJ)
    out = {}
    for t in d.get("injuries") or []:
        for i in t.get("injuries") or []:
            txt = f"{i.get('shortComment') or ''} {i.get('longComment') or ''}"
            if not RX_LIMIT.search(txt) or str(i.get("status") or "").lower() == "out" or RX_NOLIMIT.search(txt):
                continue
            m = RX_NUM.search(txt)
            cap = int(m.group(1)) if m and 8 <= int(m.group(1)) <= 40 else DEFAULT_CAP
            out.setdefault(t.get("displayName"), {})[plain((i.get("athlete") or {}).get("displayName"))] = cap
    return out


def pretip_path(folder):
    import jengine as sim
    return sim.team_dir(folder) / "pretip.json"


def refresh(folders, day=None, event_id=None, dry=False):
    """Pull and write pretip.json for these team folders. Returns a short message whose first
    word is 'confirmed' when every team's five are confirmed."""
    import jengine as sim
    import teamabbr as TA
    day = day or et_today()
    cfg = sim.load_teams_config()
    notes, errs = [], []
    try:
        daily = nba_daily(day)
    except Exception as e:                           # noqa: BLE001
        daily, _ = {}, errs.append(f"nba lineups: {type(e).__name__}")
    try:
        caps = minutes_limits()
    except Exception as e:                           # noqa: BLE001
        caps, _ = {}, errs.append(f"espn injuries: {type(e).__name__}")
    esp = {}
    if event_id and not all((daily.get(TA.canon(cfg[f].get("abbrev"))) or {}).get("status") == "Confirmed"
                            for f in folders if f in cfg):
        try:
            esp = espn_starters(event_id)
        except Exception as e:                       # noqa: BLE001
            errs.append(f"espn summary: {type(e).__name__}")
    all_conf = True
    for f in folders:
        if f not in cfg:
            continue
        ab = TA.canon(cfg[f].get("abbrev"))
        row = daily.get(ab) or {}
        starters, status, src = dict(row.get("starters") or {}), row.get("status") or "none", "nba daily lineups"
        if status != "Confirmed":
            e5 = esp.get(TA.espn(ab)) or esp.get(ab)
            if e5:
                starters, status, src = {n: "auto" for n in e5}, "Confirmed", "espn box score"
        tcaps = caps.get(cfg[f].get("display_name")) or {}
        blob = {"game_date": day, "event_id": event_id, "team": f,
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "lineup_status": status, "source": src,
                "starters": starters if status == "Confirmed" else {},
                "expected_starters": starters if status == "Expected" else {},
                "inactive": row.get("inactive") or [] if status == "Confirmed" else [],
                "minutes_cap": tcaps}
        all_conf &= status == "Confirmed"
        notes.append(f"{ab} {status.lower()}{' caps ' + str(len(tcaps)) if tcaps else ''}")
        if not dry:
            p = pretip_path(f)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(blob, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
    return ("confirmed: " if all_conf else "pending: ") + ", ".join(notes) + (f" | {'; '.join(errs)}" if errs else "")


def load(folder, day=None):
    """pretip.json for this folder if it is for `day` (ET); else {}."""
    try:
        blob = json.loads(pretip_path(folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if day and str(blob.get("game_date")) != str(day)[:10]:
        return {}
    return blob
