"""bb_load.py - per-player distance / workload fatigue meter (2026-10-19).

Data: stats.nba.com leaguedashptstats SpeedDistance per date (free, public; the owner's PC only)
-> data/_roles/nba_running_<season>.json {days:{date:{key:[min,miles,spd_off,spd_def,team]}}}.
Fallback when running data is off/missing: minutes (gamelogs_<season>, recent_minutes_<season>)
x the player's miles-per-minute role rate (last season's tracking, else league 0.072).

Meter 0-100 (pre-game) = recent load vs his own norm + b2b - rest; stamina sets in-game fill.
Flags (config.json): data_sources.running, fatigue.load (eff), fatigue.q4, fatigue.meter (display).
Env overrides for backtests: BB_RUNNING=0/1, BB_LOAD=0/1, BB_LOADQ4=0/1.
"""
from __future__ import annotations

import json
import os
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LG_MPM = 0.072          # league miles per minute (~2.6 mi / 36)
PRIOR_W = 10.0          # prior-season baseline weight, in games
EFF_K = 0.02            # full meter -> -2% shooting efficiency
Q4_K = 0.03             # full live meter -> -3% in Q4 (on top of fade_z)
_C = {}


def key(s):
    t = unicodedata.normalize("NFKD", str(s or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    for x in (" jr", " sr", " iii", " ii", " iv"):
        t = t.replace(x, "")
    return "".join(c for c in t if c.isalnum())


def _data_dir():
    try:
        import jengine as sim
        return Path(sim.KALSHI_DIR)
    except Exception:                                   # noqa: BLE001
        return ROOT / "data"


def _cfg():
    import time as _t
    now = _t.monotonic()
    if _C.get("cfg_t") and now - _C["cfg_t"] < 5.0:
        return _C.get("cfg") or {}
    _C["cfg_t"] = now
    p = ROOT / "config.json"
    try:
        mt = p.stat().st_mtime
        if _C.get("cfg_mt") != mt:
            _C["cfg"] = json.loads(p.read_text(encoding="utf-8"))
            _C["cfg_mt"] = mt
    except (OSError, ValueError):
        _C.setdefault("cfg", {})
    return _C.get("cfg") or {}


def _flag(env, section, name, default):
    v = os.environ.get(env)
    if v is not None:
        return v.strip() not in ("0", "false", "off", "")
    return bool(((_cfg().get(section) or {}).get(name, default)))


def running_on():
    return _flag("BB_RUNNING", "data_sources", "running", False)


def load_on():
    return _flag("BB_LOAD", "fatigue", "load", False)


def q4_on():
    return _flag("BB_LOADQ4", "fatigue", "q4", False)


def meter_on():
    return _flag("BB_METER", "fatigue", "meter", True)


def season_of(d):
    d = _day(d)
    y = d.year if d.month >= 8 else d.year - 1
    return f"{y}-{str(y + 1)[2:]}"


def prev_season(s):
    y = int(s[:4]) - 1
    return f"{y}-{str(y + 1)[2:]}"


def _day(v):
    if isinstance(v, date):
        return v if not isinstance(v, datetime) else v.date()
    return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()


def _json(p):
    try:
        mt = p.stat().st_mtime
    except OSError:
        return None
    c = _C.get(str(p))
    if c and c[0] == mt:
        return c[1]
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = None
    _C[str(p)] = (mt, d)
    return d


def running_path(season):
    return _data_dir() / "_roles" / f"nba_running_{season}.json"


def _prior_rates(season):
    """last season's tracking: {key: (min/g, miles/g)}"""
    ck = ("prior", season)
    d = _json(_data_dir() / "_roles" / f"nba_tracking_{prev_season(season)}.json")
    if ck in _C and _C[ck][0] is d:
        return _C[ck][1]
    out = {}
    for r in ((d or {}).get("data") or {}).get("speed_distance") or []:
        try:
            mn = float(r.get("MIN") or 0)
            mi = float(r.get("DIST_FEET") or 0) / 5280.0 or float(r.get("DIST_MILES") or 0)
            if mn > 0 and int(r.get("GP") or 0) >= 5:
                out[key(r.get("PLAYER_NAME"))] = (mn, mi)
        except (TypeError, ValueError):
            pass
    _C[ck] = (d, out)
    return out


def _history(season):
    """{key: {date_iso: [min, miles_or_None]}} for this season, all sources merged."""
    dd = _data_dir()
    srcs = [dd / "priors" / f"gamelogs_{season}.json", dd / "priors" / f"recent_minutes_{season}.json"]
    run = running_path(season) if running_on() else None
    parts = [_json(p) for p in srcs] + [_json(run) if run else None]
    ck = ("hist", season, run is not None)
    sig = tuple(id(x) for x in parts)
    if ck in _C and _C[ck][0] == sig:
        return _C[ck][1]
    H = {}
    gl, rm, rn = parts
    if gl and gl.get("headers"):
        h = gl["headers"]
        iN, iD, iM = h.index("PLAYER_NAME"), h.index("GAME_DATE"), h.index("MIN")
        for r in gl.get("rows") or []:
            try:
                m = float(r[iM] or 0)
            except (TypeError, ValueError):
                continue
            if m > 0:
                H.setdefault(key(r[iN]), {})[str(r[iD])[:10]] = [m, None]
    for team, pl in ((rm or {}).get("players") or {}).items():
        for k, rows in (pl or {}).items():
            for r in rows or []:
                try:
                    if float(r[2] or 0) > 0:
                        H.setdefault(k, {}).setdefault(str(r[0])[:10], [float(r[2]), None])
                except (TypeError, ValueError, IndexError):
                    pass
    for ds, rows in ((rn or {}).get("days") or {}).items():
        for k, v in (rows or {}).items():
            try:
                if float(v[0] or 0) > 0:
                    H.setdefault(k, {})[ds] = [float(v[0]), float(v[1] or 0) or None]
            except (TypeError, ValueError, IndexError):
                pass
    _C[ck] = (sig, H)
    return H


def player_load(name, game_date, rest_days=None, b2b=False):
    """Pre-game meter + parts for one player. None when there is nothing to go on."""
    gd = _day(game_date)
    season = season_of(gd)
    k = key(name)
    hist = _history(season).get(k) or {}
    prior = _prior_rates(season).get(k)
    mpm = (prior[1] / prior[0]) if prior and prior[0] else LG_MPM
    games = sorted((_day(ds), v) for ds, v in hist.items() if _day(ds) < gd)
    if not games and not prior:
        return None
    w = [(d, (v[1] if v[1] else v[0] * mpm), v[0], v[1] is not None) for d, v in games]
    n = len(w)
    s_load = sum(x[1] for x in w)
    s_min = sum(x[2] for x in w)
    pw = PRIOR_W if prior else 0.0
    base = (s_load + pw * (prior[1] if prior else 0)) / max(1e-9, n + pw)
    base_min = (s_min + pw * (prior[0] if prior else 0)) / max(1e-9, n + pw)
    if base <= 0.05 or n == 0:
        return {"meter": 0.0, "base_mi": round(base, 2), "base_min": round(base_min, 1), "n": n,
                "src": "prior", "r3": 1.0, "r7": 1.0, "rate": _rate(base_min)}
    last3 = w[-3:]
    r3 = (sum(x[1] for x in last3) / len(last3)) / base
    wk = [x for x in w if (gd - x[0]).days <= 7]
    r7 = sum(x[1] for x in wk) / (base * 3.3)
    if rest_days is None:
        rest_days = (gd - w[-1][0]).days - 1
    meter = 35 * (r3 - 1) + 25 * (r7 - 1) + (15 if b2b or rest_days <= 0 else 0) \
        - 10 * max(0, min(3, rest_days - 1)) + 20
    meter = max(0.0, min(100.0, meter))
    src = "running" if any(x[3] for x in last3) else "minutes"
    return {"meter": round(meter, 1), "base_mi": round(base, 2), "base_min": round(base_min, 1),
            "n": n, "src": src, "r3": round(r3, 2), "r7": round(r7, 2), "rest": rest_days,
            "rate": _rate(base_min)}


def _rate(base_min):
    """In-game fill per minute. Stamina: guys used to heavy minutes fill slower."""
    bm = max(12.0, min(38.0, base_min or 24.0))
    return round(1.6 * (30.0 / bm) ** 0.5, 3)


def live(pre, rate, gmin, pace=100.0, fade_z=0.0):
    return max(0.0, min(100.0, pre + rate * gmin * (1 + 0.15 * (fade_z or 0)) * (pace or 100) / 100.0))


def annotate(players, game_date, rest=None):
    """Set p['fat_pre'], p['fat_rate'], p['load_eff'] on each player dict; return report."""
    rep = {"on": load_on(), "q4": q4_on(), "running": running_on(), "players": []}
    if not game_date:
        return rep
    b2b = bool((rest or {}).get("back_to_back"))
    for p in players or []:
        try:
            L = player_load(p.get("name"), game_date, b2b=b2b)
        except Exception:                               # noqa: BLE001
            L = None
        if not L:
            continue
        p["fat_pre"] = L["meter"]
        p["fat_rate"] = L["rate"]
        p["load_eff"] = (1.0 - EFF_K * L["meter"] / 100.0) if rep["on"] else 1.0
        rep["players"].append({"name": p.get("name"), **L})
    return rep


# ---------------- fetch (runs on the owner's PC; stats.nba.com blocks datacenters) ----------
async def fetch_day(day, season, stype="Regular Season"):
    import team_tracker as TT
    ds = _day(day).strftime("%m/%d/%Y")
    params = {"College": "", "Conference": "", "Country": "", "DateFrom": ds, "DateTo": ds,
              "Division": "", "DraftPick": "", "DraftYear": "", "GameScope": "", "Height": "",
              "LastNGames": "0", "LeagueID": "00", "Location": "", "Month": "0", "OpponentTeamID": "0",
              "Outcome": "", "PORound": "0", "PerMode": "Totals", "PlayerExperience": "",
              "PlayerOrTeam": "Player", "PlayerPosition": "", "PtMeasureType": "SpeedDistance",
              "Season": season, "SeasonSegment": "", "SeasonType": stype, "StarterBench": "",
              "TeamID": "0", "VsConference": "", "VsDivision": "", "Weight": ""}
    data = await TT.nba_stats_get("leaguedashptstats", params)
    out = {}
    for r in TT._rows_from_resultset(data):
        try:
            mn = float(r.get("MIN") or 0)
            if mn <= 0:
                continue
            mi = float(r.get("DIST_FEET") or 0) / 5280.0 or float(r.get("DIST_MILES") or 0)
            out[key(r.get("PLAYER_NAME"))] = [round(mn, 1), round(mi, 3), r.get("AVG_SPEED_OFF"),
                                              r.get("AVG_SPEED_DEF"), r.get("TEAM_ABBREVIATION")]
        except (TypeError, ValueError):
            pass
    return out if data else None


async def refresh(season=None, dates=None, max_days=40, sleep=3.0):
    """Fill missing dates (game dates from gamelogs/recent_minutes) up to yesterday."""
    import asyncio
    season = season or season_of(date.today())
    p = running_path(season)
    d = _json(p) or {"season": season, "days": {}}
    d = json.loads(json.dumps(d))
    if dates is None:
        H = _history_minutes_dates(season)
        dates = sorted(x for x in H if x < date.today().isoformat())
    todo = [x for x in dates if x not in d["days"]][:max_days]
    got = 0
    for ds in todo:
        stype = "Pre Season" if ds[5:7] == "10" and ds < f"{ds[:4]}-10-20" else "Regular Season"
        rows = await fetch_day(ds, season, stype)
        if rows is None and stype == "Regular Season":
            rows = await fetch_day(ds, season, "Pre Season")
        if rows:
            d["days"][ds] = rows
            got += 1
        elif rows is not None:
            d["days"][ds] = {}
        await asyncio.sleep(sleep)
    d["fetched"] = datetime.now().isoformat(timespec="seconds")
    if todo:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, p)
    return {"season": season, "todo": len(todo), "got": got, "days": len(d["days"])}


def _history_minutes_dates(season):
    dd = _data_dir()
    out = set()
    gl = _json(dd / "priors" / f"gamelogs_{season}.json")
    if gl and gl.get("headers"):
        i = gl["headers"].index("GAME_DATE")
        out |= {str(r[i])[:10] for r in gl.get("rows") or []}
    rm = _json(dd / "priors" / f"recent_minutes_{season}.json")
    for pl in ((rm or {}).get("players") or {}).values():
        for rows in (pl or {}).values():
            out |= {str(r[0])[:10] for r in rows or []}
    return out


if __name__ == "__main__":
    import asyncio, sys
    a = sys.argv[1:]
    if a and a[0] == "refresh":
        print(asyncio.run(refresh(a[1] if len(a) > 1 else None,
                                  max_days=int(a[2]) if len(a) > 2 else 40)))
    elif a and a[0] == "show":
        print(json.dumps(player_load(a[1], a[2]), indent=1))
