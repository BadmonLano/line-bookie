#!/usr/bin/env python3
"""roster_adjust.py - two hands-off adjustments the CURRENT-roster loader applies (2026-10-17).

1. MANUAL OVERRIDES  basketball/data/overrides.json  (env KALSHI_OVERRIDES = other path,
   KALSHI_NO_OVERRIDES=1 = ignore). Nothing in the updater writes this file, so it survives
   every refresh. Per team folder:
     {"teams": {"lakers": {
         "out":         ["Player Name"],            # off the floor tonight, whatever the feed says
         "available":   ["Player Name"],            # ignore an Out tag the feed got wrong
         "starter":     {"Player Name": "SG"},      # starts at that slot (or "auto")
         "minutes_cap": {"Player Name": 24},        # this game's minutes never above this
         "until":       "2026-11-01",               # optional: whole team block expires after
         "note":        "why"}}}
   Historical mode (backtests) never reads it.

2. RECENT ROLE  from this season's game logs on the player file. Once a player has
   ROLE_MIN_GAMES regular-season games this season, his last ROLE_WINDOW games' MPG is
   blended into his minutes target with weight ROLE_W_MAX x min(1, n / ROLE_WINDOW), but only
   when it differs by ROLE_MIN_DELTA+ minutes. The season blend stays underneath. A starter
   the depth chart has demoted also loses the starter-minutes floor (depth.json is refreshed
   daily), so a benched starter's minutes drop without manual edits. No current-season games
   -> no change (preseason today: zero effect on calibration).
"""
import json
import os
import re
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
OVR_FILE = Path(os.environ.get("KALSHI_OVERRIDES") or (HERE.parent / "data" / "overrides.json"))
ROLE_ON = os.environ.get("KALSHI_ROLE", "1") != "0"
# 2026-10-17: last-5 window (was 8), so recent minutes move the rotation target faster
ROLE_MIN_GAMES, ROLE_WINDOW, ROLE_W_MAX, ROLE_MIN_DELTA = 3, int(os.environ.get("KALSHI_ROLE_WINDOW", "5")), 0.5, 3.0
PRETIP_ON = os.environ.get("KALSHI_PRETIP", "1") != "0"
GAME_DATE = None        # gameflow sets the sim's ET game date so pretip.json is used for that game only


def _nkey(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower().replace(" jr", "").replace(" sr", ""))


def season_start(today=None):
    d = today or date.today()
    if not isinstance(d, date):
        d = date.fromisoformat(str(d)[:10])
    y = d.year if d.month >= 10 else d.year - 1
    return f"{y}-10-01"


def load_overrides():
    if os.environ.get("KALSHI_NO_OVERRIDES", "") not in ("", "0"):
        return {}
    try:
        data = json.loads(OVR_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    teams = data.get("teams") if isinstance(data, dict) else None
    return teams if isinstance(teams, dict) else {}


def team_overrides(folder, today=None):
    o = load_overrides().get(folder) or {}
    until = o.get("until")
    if until:
        try:
            if (today or date.today()) > date.fromisoformat(str(until)[:10]):
                o = {}
        except ValueError:
            pass
    return merge_pretip(folder, dict(o))


def merge_pretip(folder, o):
    """Fold data/teams/<folder>/pretip.json (lineups.py, 35..0 min before tip) under the manual
    block: confirmed starters -> starter, confirmed inactives -> out, minutes limits ->
    minutes_cap. Manual entries always win. Only for the game date it was pulled for."""
    if not PRETIP_ON:
        return o
    try:
        import lineups as LU
        day = GAME_DATE or LU.et_today()
        p = LU.load(folder, day)
    except Exception:                                # noqa: BLE001
        return o
    if not p:
        return o
    used = False
    st = dict(p.get("starters") or {})
    projected = False
    # Expected lineups are still the league feed. A listed starter (Matkovic, 10/31)
    # was dropped whenever the pull had not flipped to Confirmed yet.
    if not st:
        st = dict(p.get("expected_starters") or {})
        projected = bool(st)
    if st and not o.get("starter"):
        o["starter"] = st
        used = True
        if projected:
            o["projected_starters"] = True
    manual = {_nkey(n) for n in (o.get("available") or [])}
    ina = [n for n in p.get("inactive") or [] if _nkey(n) not in manual]
    if ina:
        o["out"] = sorted(set(o.get("out") or []) | set(ina)); used = True
        o["pretip_out"] = [n for n in ina if _nkey(n) not in {_nkey(x) for x in (load_overrides().get(folder) or {}).get("out") or []}]
    caps = dict(p.get("minutes_cap") or {})
    if caps:
        cur = dict(o.get("minutes_cap") or {})
        have = {_nkey(k) for k in cur}
        for k, v in caps.items():
            if _nkey(k) not in have:
                cur[k] = v
        o["minutes_cap"] = cur; used = True
    if used:
        o["pretip"] = {"source": p.get("source"), "status": p.get("lineup_status"), "fetched_at": p.get("fetched_at")}
        o.setdefault("note", "pre-tip lineups (" + str(p.get("lineup_status")) + ")")
    return o


def save_overrides(teams):
    OVR_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OVR_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"teams": teams, "updated_at": datetime.now().isoformat(timespec="seconds")},
                              indent=1), encoding="utf-8")
    os.replace(tmp, OVR_FILE)


def recent_role(pfile, today=None):
    """{'n', 'recent_mpg', 'season_mpg'} from this season's regular-season logs, or None."""
    start = season_start(today)
    logs = [g for g in (pfile.get("game_logs") or [])
            if str(g.get("date") or "") >= start and g.get("min") is not None]
    if len(logs) < ROLE_MIN_GAMES:
        return None
    logs.sort(key=lambda g: g.get("date"))
    last = logs[-ROLE_WINDOW:]
    f = lambda gs: sum(float(g.get("min") or 0) for g in gs) / len(gs)
    return {"n": len(logs), "window": len(last), "recent_mpg": round(f(last), 1),
            "season_mpg": round(f(logs), 1)}


# Early-season signal (2026-10-17, roster gap fix). Until ROLE_MIN_GAMES regular-season games
# are logged, real minutes from this season's preseason (recent_minutes.py, ESPN boxes) or the
# player's last games for this same team lift an under-rated player's prior MPG. Upward only:
# stars rest in preseason, so a low preseason number never cuts anyone.
EARLY_ON = os.environ.get("KALSHI_EARLY_ROLE", "1") != "0"
PRE_MIN_GAMES = 2
PRE_W = 0.45            # weight on preseason MPG at 4+ preseason games
PRE_CAP = 28.0          # preseason minutes above this are not trusted as a regular-season role
TAIL_W = 0.25           # weight on the last 5 logged games for this same team (end of last season)
TAIL_CAP = 26.0
# Preseason GAME (gameflow sets PRESEASON_GAME for a Preseason event, like GAME_DATE): the
# preseason minutes ARE the role, both ways (stars rest), weight PRE_GAME_W at 3+ games.
PRESEASON_GAME = False
PRE_GAME_W = 0.7
PRE_GAME_CAP = 30.0


def _team_abbr(folder):
    try:
        import jengine as sim
        import teamabbr as TA
        ab = (sim.load_teams_config().get(folder) or {}).get("abbrev") or ""
        return TA.canon(ab) if hasattr(TA, "canon") else ab.upper()
    except Exception:                                # noqa: BLE001
        return ""


def early_role(row, pfile, folder=None, today=None):
    """{'recent_mpg', 'window', 'source', 'w'} or None. Only when the regular-season window is empty."""
    base = float(row.get("min") or 0)
    if folder:
        try:
            import recent_minutes as RM
            pre = [float(m) for _, t, m in RM.player_minutes(folder, pfile.get("name") or row.get("name"),
                                                               ("Preseason",)) if m]
        except Exception:                            # noqa: BLE001
            pre = []
        if PRESEASON_GAME and pre:
            mpg = min(PRE_GAME_CAP, sum(pre) / len(pre))
            if abs(mpg - base) >= 0.5:
                return {"n": len(pre), "window": len(pre), "recent_mpg": round(mpg, 1),
                        "source": "preseason_game", "w": PRE_GAME_W * min(1.0, len(pre) / 3.0)}
            return None
        if len(pre) >= PRE_MIN_GAMES:
            mpg = min(PRE_CAP, sum(pre) / len(pre))
            if mpg - base >= ROLE_MIN_DELTA:
                return {"n": len(pre), "window": len(pre), "recent_mpg": round(mpg, 1),
                        "source": "preseason", "w": PRE_W * min(1.0, len(pre) / 4.0)}
    ab = _team_abbr(folder) if folder else ""
    logs = [g for g in (pfile.get("game_logs") or []) if g.get("min") is not None]
    logs.sort(key=lambda g: str(g.get("date") or ""))
    tail = logs[-ROLE_WINDOW:]
    try:
        import teamabbr as TA
        cn = TA.canon if hasattr(TA, "canon") else (lambda x: str(x or "").upper())
    except Exception:                                # noqa: BLE001
        cn = lambda x: str(x or "").upper()         # noqa: E731
    if ab and len(tail) >= 3 and all(cn(g.get("team")) == ab for g in tail):
        mpg = min(TAIL_CAP, sum(float(g["min"]) for g in tail) / len(tail))
        if mpg - base >= ROLE_MIN_DELTA:
            return {"n": len(tail), "window": len(tail), "recent_mpg": round(mpg, 1),
                    "source": "last_games_same_team", "w": TAIL_W}
    return None


def current_season_logs(pfile, today=None):
    """This season's logged games only. Last-season l5 is not a role."""
    start = season_start(today)
    cutoff = str(today or date.today())[:10]
    logs = [g for g in (pfile.get("game_logs") or [])
            if start <= str(g.get("date") or "")[:10] < cutoff and g.get("min") is not None]
    logs.sort(key=lambda g: str(g.get("date") or ""))
    return logs


def seed_listed_starter(row, pfile, today=None):
    """A feed-listed starter with no minutes target still has to be in the box.
    Seed from this season's games only. No current-season games -> leave him at 0
    rather than invent a role from last April."""
    if row.get("min"):
        return None
    logs = current_season_logs(pfile, today)
    if not logs:
        return None
    mpg = sum(float(g.get("min") or 0) for g in logs) / len(logs)
    row["min"] = round(mpg, 2)
    return {"n": len(logs), "mpg": round(mpg, 1), "source": "current_season",
            "kind": "starter_seed"}


def rotation_cap(row, pfile, today=None):
    """max(current-season l5 + 6, season minutes). None when this season has no games,
    so a stale April l5 cannot cap or inflate anyone. Caller skips this for a verified
    role change with dated, sourced verification; never merely a starter label."""
    logs = current_season_logs(pfile, today)
    if not logs:
        return None
    last = logs[-5:]
    l5 = sum(float(g.get("min") or 0) for g in last) / len(last)
    season = sum(float(g.get("min") or 0) for g in logs) / len(logs)
    return round(max(l5 + 6.0, season), 2)


def apply_rotation_cap(row, pfile, overrides=None, today=None):
    """All current players, including listed starters, keep the L5/season cap.
    A higher explicit minutes_cap requires rotation_cap_lift[name] evidence:
    same game_date, kind role/news, status verified, id, claim, actual source URL,
    verify {roster_ok, age_h, window_h, sources>=2 or trusted}, and minutes ceiling.
    No string matching a headline or starter boolean can silently lift the cap.
    """
    import math
    o = overrides or {}
    norm = lambda mapping: next((v for k, v in (mapping or {}).items() if _nkey(k) == _nkey(row.get('name'))), None)
    tight = rotation_cap(row, pfile, today=today)
    raw = norm(o.get('minutes_cap'))
    try:
        explicit = float(raw) if raw is not None and not isinstance(raw, bool) else None
        if explicit is not None and (not math.isfinite(explicit) or not 0 <= explicit <= 48):
            explicit = None
    except (ValueError, TypeError):
        explicit = None
    evidence = norm(o.get('rotation_cap_lift'))
    lift = None
    if isinstance(evidence, dict):
        v = evidence.get('verify') or {}
        day = (today or date.today()).isoformat() if isinstance(today or date.today(), date) else str(today)[:10]
        try:
            valid = (evidence.get('status') == 'verified' and evidence.get('kind') in ('role', 'news')
                     and evidence.get('game_date') == day and evidence.get('id') and evidence.get('claim')
                     and v.get('roster_ok') is True and 0 <= float(v['age_h']) <= float(v['window_h'])
                     and (int(v.get('sources') or 0) >= 2 or v.get('trusted') is True)
                     and any(str(src.get('url') if isinstance(src, dict) else src).startswith(('https://', 'http://')) for src in evidence.get('sources') or []))
            ceiling = float(evidence.get('minutes'))
            if valid and math.isfinite(ceiling) and 0 < ceiling <= 48:
                lift = ceiling
        except (ValueError, TypeError, KeyError):
            pass
    cap = tight
    if lift is not None:
        cap = max(tight or 0, lift)
        row['rotation_cap_lift_evidence'] = {'id': evidence['id'], 'game_date': evidence['game_date'], 'minutes': lift}
    if explicit is not None:
        cap = explicit if cap is None else min(cap, explicit)
    if cap is not None:
        row['min_cap'] = float(cap)
        row['rotation_cap_reason'] = 'verified_role_lift' if lift is not None else 'l5_plus_6_or_tighter_explicit'
    return cap


def apply_role(row, pfile, today=None, folder=None):
    """Blend recent MPG into row['min'] in place. Returns the note or None."""
    if not ROLE_ON or not row.get("min"):
        return None
    r = recent_role(pfile, today)
    if not r:
        e = early_role(row, pfile, folder, today) if EARLY_ON else None
        if not e:
            return None
        base = float(row["min"])
        w = e.pop("w")
        new = base * (1 - w) + e["recent_mpg"] * w
        note = dict(e, base_min=round(base, 1), new_min=round(new, 1), weight=round(w, 2),
                    kind="minutes_up" if new > base else "minutes_cut")
        row["min"] = new
        row["role_change"] = note
        return note
    base = float(row["min"])
    if abs(r["recent_mpg"] - base) < ROLE_MIN_DELTA:
        return None
    w = ROLE_W_MAX * min(1.0, r["window"] / ROLE_WINDOW)
    new = base * (1 - w) + r["recent_mpg"] * w
    note = dict(r, base_min=round(base, 1), new_min=round(new, 1), weight=round(w, 2),
                kind="minutes_up" if new > base else "minutes_cut")
    row["min"] = new
    row["role_change"] = note
    return note


def apply_depth_overrides(depth, ovr, names):
    """Force starters into depth['starters'] (slot -> name). names = available player names."""
    st = (ovr or {}).get("starter") or {}
    if not st or not depth:
        return []
    depth.setdefault("starters", {})
    byk = {_nkey(n): n for n in names}
    done = []
    for nm, slot in st.items():
        real = byk.get(_nkey(nm))
        if not real:
            continue
        cur = {_nkey(v): s for s, v in depth["starters"].items() if v}
        if _nkey(real) in cur:
            done.append(real); continue
        if slot not in ("PG", "SG", "SF", "PF", "C"):
            slot = None
            for s in ("PG", "SG", "SF", "PF", "C"):
                if any(_nkey(e.get("name")) == _nkey(real) for e in (depth.get("slots") or {}).get(s) or []):
                    slot = s; break
            slot = slot or "SF"
        depth["starters"][slot] = real
        done.append(real)
    return done


def cap_minutes(rows, team_minutes=240.0, hard_max=38.0):
    """Clamp gmin to each row's min_cap, give the excess to uncapped rows by gmin share.
    hard_max is the mode ceiling (regular 38, playoff 42). Never 48. A short-handed
    night does not turn the next big into a 40-minute artifact."""
    capped = [r for r in rows if r.get("min_cap") is not None and r["gmin"] > r["min_cap"]]
    if not capped:
        for r in rows:
            if r.get("gmin") is not None and r["gmin"] > hard_max:
                r["gmin"] = float(hard_max)
                r["min_capped"] = True
        return rows
    excess = sum(r["gmin"] - r["min_cap"] for r in capped)
    for r in capped:
        r["gmin"] = float(r["min_cap"])
        r["min_capped"] = True
    free = [r for r in rows if r.get("min_cap") is None and (r.get("gmin") or 0) < hard_max]
    room = sum(hard_max - r["gmin"] for r in free)
    if excess > 0 and room > 0:
        give = min(excess, room)
        tot = sum(r["gmin"] for r in free) or 1.0
        for r in free:
            r["gmin"] = min(hard_max, r["gmin"] + give * r["gmin"] / tot)
    for r in rows:
        if r.get("gmin") is not None and r["gmin"] > hard_max and r.get("min_cap") is None:
            r["gmin"] = float(hard_max)
            r["min_capped"] = True
    return rows
