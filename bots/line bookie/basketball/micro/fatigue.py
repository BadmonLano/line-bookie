# -*- coding: utf-8 -*-
r"""
fatigue.py - schedule fatigue beyond the existing back-to-back / 3-in-4 rest model (2026-10-17).

From the team's stored schedule (team.json) and a small arena table, for the game on game_date:
  travel       miles from the previous game's city, only when that game was 0-1 days ago
  time zones   zones crossed since the last game; eastward costs more than westward
               (the body clock loses time going east), decays with rest days
  4-in-6       4th game in 6 nights (3-in-4 is already priced by lineup_rest.apply_rest)
  altitude     visitor in Denver or Salt Lake (5,280 / 4,265 ft); a bit more on a back-to-back
All terms are points per 100 possessions taken off this team's efficiency, kept modest and
capped (FATIGUE_CAP_PTS). Returned as an efficiency multiplier that lineup_rest multiplies into
rest_eff_mult, so the Monte Carlo and the single-game court see the same number.
No stored game on game_date -> no effect. KALSHI_FATIGUE=0 turns it off.
Dates are compared on the Eastern calendar (the schedule stores UTC tip times).
"""
import math
import os
from datetime import date, timedelta

ON = os.environ.get("KALSHI_FATIGUE", "1") != "0"

# (lat, lon, altitude_ft, tz_index) tz_index ET=0 CT=1 MT=2 PT=3; same table as team_tracker
ARENAS = {
    "ATL": (33.76, -84.40, 1050, 0), "BOS": (42.37, -71.06, 20, 0), "BKN": (40.68, -73.97, 30, 0),
    "CHA": (35.23, -80.84, 750, 0), "CHI": (41.88, -87.67, 600, 1), "CLE": (41.50, -81.69, 650, 0),
    "DAL": (32.79, -96.81, 430, 1), "DEN": (39.75, -105.00, 5280, 2), "DET": (42.34, -83.05, 600, 0),
    "GSW": (37.77, -122.39, 20, 3), "HOU": (29.75, -95.36, 50, 1), "IND": (39.76, -86.16, 715, 0),
    "LAC": (34.04, -118.27, 300, 3), "LAL": (34.04, -118.27, 300, 3), "MEM": (35.14, -90.05, 260, 1),
    "MIA": (25.78, -80.19, 10, 0), "MIL": (43.04, -87.92, 600, 1), "MIN": (44.98, -93.28, 830, 1),
    "NOP": (29.95, -90.08, 5, 1), "NYK": (40.75, -73.99, 40, 0), "OKC": (35.46, -97.52, 1200, 1),
    "ORL": (28.54, -81.38, 100, 0), "PHI": (39.90, -75.17, 40, 0), "PHX": (33.45, -112.07, 1090, 2),
    "POR": (45.53, -122.67, 50, 3), "SAC": (38.58, -121.50, 30, 3), "SAS": (29.42, -98.49, 650, 1),
    "TOR": (43.64, -79.38, 250, 0), "UTA": (40.77, -111.90, 4265, 2), "WAS": (38.90, -77.02, 25, 0),
}
HIGH_ALT_FT = 3000

# points per 100 possessions (modest, literature-sized; see the calibration note in the report)
TRAVEL_PTS_PER_1000MI = 0.30     # only when the last game was 0-1 days ago
TZ_EAST_PTS = 0.40               # per zone crossed going east
TZ_WEST_PTS = 0.15               # per zone crossed going west
FOUR_IN_SIX_PTS = 0.60
ALTITUDE_VISITOR_PTS = 0.60
ALTITUDE_B2B_EXTRA_PTS = 0.40
FATIGUE_CAP_PTS = 2.0
SCALE = 1.0                      # tunables.json fatigue_scale (tune.py)
PTS_PER_EFF = 112.0              # pts/100 -> efficiency multiplier


def _canon(a):
    try:
        import teamabbr as TA
        return TA.canon(a)
    except Exception:                                # noqa: BLE001
        return str(a or "").upper()


def _arena(abbr):
    return ARENAS.get(_canon(abbr))


def _haversine_mi(a, b):
    r = 3958.8
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = math.radians(b[0] - a[0]), math.radians(b[1] - a[1])
    x = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(x))


def _et_day(iso):
    try:
        import lineup_rest as LR
        s = LR.et_day(iso)
    except Exception:                                # noqa: BLE001
        s = str(iso or "")[:10]
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def fatigue(schedule, my_abbr, game_date):
    """{'applied', 'pts', 'eff_mult', 'terms': {...}, 'note'} for the game on game_date."""
    out = {"applied": False, "pts": 0.0, "eff_mult": 1.0, "terms": {}}
    if not ON:
        out["note"] = "off (KALSHI_FATIGUE=0)"; return out
    try:
        day = date.fromisoformat(str(game_date)[:10])
    except (TypeError, ValueError):
        out["note"] = "no game date"; return out
    rows = []
    for g in schedule or []:
        if not isinstance(g, dict):
            continue
        d = _et_day(g.get("date"))
        if d is None:
            continue
        loc = my_abbr if g.get("home_away") == "home" else g.get("opponent")
        rows.append((d, g, _arena(loc)))
    rows.sort(key=lambda r: r[0])
    cur = [r for r in rows if r[0] == day]
    if not cur:
        out["note"] = "no stored game on this date"; return out
    _, g, here = cur[0]
    prev = [r for r in rows if r[0] < day]
    terms = {}
    if prev and here and prev[-1][2]:
        pd_, _, there = prev[-1]
        rest = (day - pd_).days - 1
        miles = _haversine_mi(there, here)
        dz = here[3] - there[3]                      # >0 = moved west (tz index grows westward)
        if rest <= 1 and miles >= 300:
            terms["travel"] = round(TRAVEL_PTS_PER_1000MI * miles / 1000.0, 2)
        if dz:
            per = TZ_EAST_PTS if dz < 0 else TZ_WEST_PTS
            terms["time_zones"] = round(per * abs(dz) / (1 + max(0, rest)), 2)
        out.update(miles=round(miles), rest_days=rest, zones=dz)
    n6 = sum(1 for r in rows if 0 <= (day - r[0]).days <= 5)
    if n6 >= 4:
        terms["four_in_six"] = FOUR_IN_SIX_PTS
    if g.get("home_away") != "home" and here and here[2] >= HIGH_ALT_FT:
        b2b = any((day - r[0]).days == 1 for r in rows)
        terms["altitude"] = ALTITUDE_VISITOR_PTS + (ALTITUDE_B2B_EXTRA_PTS if b2b else 0.0)
    pts = min(FATIGUE_CAP_PTS, sum(terms.values()) * SCALE)
    out.update(applied=pts > 0, pts=round(pts, 2), eff_mult=round(1.0 - pts / PTS_PER_EFF, 5), terms=terms)
    return out


def brief(f):
    """'travel 1.2k mi, 2 TZ east, 4-in-6, altitude' or ''."""
    if not f or not f.get("applied"):
        return ""
    t = f.get("terms") or {}
    bits = []
    if "travel" in t:
        bits.append(f"travel {f.get('miles', 0) / 1000:.1f}k mi")
    if "time_zones" in t:
        z = f.get("zones") or 0
        bits.append(f"{abs(z)} TZ {'east' if z < 0 else 'west'}")
    if "four_in_six" in t:
        bits.append("4-in-6")
    if "altitude" in t:
        bits.append("altitude")
    return ", ".join(bits) + f" (-{f['pts']:.1f}/100)"


if __name__ == "__main__":
    sch = [{"date": "2026-11-01T00:00Z", "home_away": "home", "opponent": "LAL"},
           {"date": "2026-11-02T02:00Z", "home_away": "away", "opponent": "DEN"},
           {"date": "2026-11-03T01:00Z", "home_away": "away", "opponent": "UTA"},
           {"date": "2026-11-05T00:00Z", "home_away": "away", "opponent": "NYK"}]
    for d in ("2026-10-31", "2026-11-01", "2026-11-02", "2026-11-04"):
        print(d, fatigue(sch, "BOS", d))
