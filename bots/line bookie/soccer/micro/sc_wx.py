# -*- coding: utf-8 -*-
r"""
sc_wx.py - soccer wrapper around lb_weather (2026-10-17, Phase 4b).
  kickoff(club, when_et)    forecast at the home ground (cached data\_shared\weather\<event|club_date>.json)
  job(hours=(24, 2))        pre-kickoff pulls for fixtures in the next 26h (updater 'weather')
  calibrate                 Open-Meteo archive at every ground for last season's matches vs goals
                            -> config\weather_cal.json (bucket goal ratios, shrunk, capped +-5%)
"""
import sys
from datetime import timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
_SHARED = HERE.parents[1] / "shared"                       # 2026-10-31 lb_weather moved to line bookie\\shared
if str(_SHARED) not in sys.path:
    sys.path.append(str(_SHARED))
import lb_weather as W
import sc_common as C
import sc_data as D
import sc_venues as V

CACHE = C.SHARED / "weather"
CAL_FILE = C.CONFIG / "weather_cal.json"


def cal():
    c = C.read_json(CAL_FILE, {}) or {}
    b = c.get("buckets") or {}
    out = {}
    for key, bk in (("rain_goals", "heavy rain"), ("wind_goals", "wind"), ("snow_goals", "snow"), ("heat_goals", "heat")):
        if bk in b and b[bk].get("n", 0) >= 20:
            out[key] = min(1.03, max(0.97, b[bk]["shrunk"]))      # conservative: +-3% on goals
    return out


def kickoff(club, when_et, event=None, refresh=False):
    v = V.get(club)
    if not v:
        return {"wx": dict(W.NEUTRAL, source="no venue"), "fx": W.effects(None), "venue": None}
    key = f"{event or club}_{when_et.strftime('%Y%m%d%H')}"
    f = CACHE / f"{key}.json"
    hit = C.read_json(f, None) if not refresh else None
    age_ok = hit and hit.get("wx", {}).get("ok") and (C.now_et() - C.to_et(hit.get("pulled"))).total_seconds() < 6 * 3600 \
        if hit and hit.get("pulled") else False
    if age_ok:
        wx = hit["wx"]
    else:
        if (when_et - C.now_et()).days > 15 or when_et < C.now_et() - timedelta(days=2):
            wx = dict(W.NEUTRAL, source="outside forecast range")
        else:
            wx = W.forecast(v["lat"], v["lon"], when_et.astimezone(timezone.utc))
        if wx.get("ok"):
            C.write_json(f, {"club": club, "when": when_et.isoformat(), "pulled": C.now_et().isoformat(), "wx": wx})
    fx = W.effects(wx, v["roof"], cal())
    if v["roof"] in ("retractable", "closed") and wx.get("ok") and W.flags(wx):
        fx["note"] = None                     # roof: exempt, nothing to say
    return {"wx": wx, "fx": fx, "venue": v}


def job(window_h=26):
    import sc_match as SM
    n = 0
    for lg in C.LEAGUE_ORDER:
        for fx in SM.fixtures(lg, days=2):
            hrs = (fx["date"] - C.now_et()).total_seconds() / 3600
            if 0 <= hrs <= window_h:
                kickoff(fx["home"], fx["date"], fx.get("event"), refresh=True)
                n += 1
    return {"pulled": n}


def calibrate():
    import sc_model as M
    rows, errs = [], 0
    for lg in C.LEAGUE_ORDER:
        prior = M.season_pair(lg)[0]
        ms = [m for m in D.load_matches(lg, prior) if m.get("completed") and m["home"].get("goals") is not None]
        if not ms:
            continue
        lgg = sum(m["home"]["goals"] + m["away"]["goals"] for m in ms) / len(ms)
        ids = {}
        for club in C.clubs(lg):
            tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
            ids[str(tj.get("espn_team_id"))] = club
        by_club = {}
        for m in ms:
            c = ids.get(str(m["home"]["id"]))
            if c and V.get(c):
                by_club.setdefault(c, []).append(m)
        for club, cm in by_club.items():
            v = V.get(club)
            if v["roof"] != "open":
                continue
            ds = sorted(C.to_et(m["date"]).astimezone(timezone.utc) for m in cm)
            try:
                hist = W.archive(v["lat"], v["lon"], ds[0].date(), ds[-1].date() + timedelta(days=1))
            except Exception:                           # noqa: BLE001
                errs += 1
                continue
            for m in cm:
                when = C.to_et(m["date"]).astimezone(timezone.utc)
                rows.append({"wx": W.window(hist, when), "goals": m["home"]["goals"] + m["away"]["goals"], "exp": lgg,
                             "league": lg})
    out = {"built": C.now_et().isoformat(), "matches": len(rows), "errors": errs, "buckets": W.calibrate(rows),
           "note": "Open-Meteo archive at each open-air ground, last season; goal ratio vs 'normal' weather, shrunk k=60, cap +-5%"}
    C.write_json(CAL_FILE, out)
    return out


if __name__ == "__main__":
    import json
    if sys.argv[1:2] == ["calibrate"]:
        print(json.dumps(calibrate(), indent=1))
    elif sys.argv[1:2] == ["job"]:
        print(job())
    else:
        print(__doc__)
