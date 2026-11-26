# -*- coding: utf-8 -*-
r"""
lb_weather.py - sport-agnostic match weather (2026-10-17, Phase 4b). No soccer imports, so a later
weather.py sector, basketball (outdoor = none) or other sports can import it as-is.

Source: Open-Meteo (free, keyless; forecast + historical archive). Fetch fails -> neutral weather.
  forecast(lat, lon, when_utc)          hourly values at kickoff (+2h window mean)
  effects(wx, roof, cal=None)           capped multipliers + a short note (None when not notable)
  archive(lat, lon, start, end)         hourly history (for calibration)
  calibrate(rows)                       rows = [{wx..., goals}] -> per-bucket goal ratios (shrunk)

Effects (all capped; roof 'retractable'/'closed' -> neutral):
  heavy rain (>= 3 mm/h)   goals x0.97, pass/quality x0.98, errors (fouls) x1.02
  strong wind (>= 35 km/h) crosses/long balls land less: quality x0.98, per-match variance up
  heat (feels >= 29 C)     fatigue +0.02 (more with humidity), late pressing/fouls down
  cold (<= 0 C) / snow     flagged; snow goals x0.97
A calibration file can replace the default goal factors (shrunk toward 1.0, capped +-5%).
"""
import json
import math
import time
import urllib.request
from datetime import datetime, timedelta, timezone

FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
HOURLY = "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,snowfall,wind_speed_10m,wind_gusts_10m"
UA = "Mozilla/5.0 LineBookieWeather/1.0"
NEUTRAL = {"ok": False, "temp": None, "feels": None, "rh": None, "rain": 0.0, "snow": 0.0, "wind": 0.0, "gust": 0.0}
DEFAULT_CAL = {"rain_goals": 0.97, "wind_goals": 0.99, "snow_goals": 0.97, "heat_goals": 0.99}
CAP = 0.05


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _hourly(d):
    h = d.get("hourly") or {}
    ts = h.get("time") or []
    rows = []
    for i, t in enumerate(ts):
        rows.append({"t": t, "temp": (h.get("temperature_2m") or [None])[i], "feels": (h.get("apparent_temperature") or [None])[i],
                     "rh": (h.get("relative_humidity_2m") or [None])[i], "rain": (h.get("precipitation") or [0])[i] or 0.0,
                     "snow": (h.get("snowfall") or [0])[i] or 0.0, "wind": (h.get("wind_speed_10m") or [0])[i] or 0.0,
                     "gust": (h.get("wind_gusts_10m") or [0])[i] or 0.0})
    return rows


def window(rows, when_utc, hours=2):
    """Mean of the kickoff hour and the next `hours` hours (rain = max hourly)."""
    k = when_utc.replace(minute=0, second=0, microsecond=0)
    keys = {(k + timedelta(hours=i)).strftime("%Y-%m-%dT%H:00") for i in range(hours + 1)}
    sel = [r for r in rows if r["t"] in keys]
    if not sel:
        return dict(NEUTRAL)
    mean = lambda k_: (sum(r[k_] for r in sel if r[k_] is not None) / max(1, len([r for r in sel if r[k_] is not None]))) \
        if any(r[k_] is not None for r in sel) else None
    return {"ok": True, "temp": mean("temp"), "feels": mean("feels"), "rh": mean("rh"), "rain": max(r["rain"] for r in sel),
            "snow": max(r["snow"] for r in sel), "wind": mean("wind"), "gust": max(r["gust"] for r in sel)}


def forecast(lat, lon, when_utc, retries=1):
    """-> weather dict at kickoff; neutral (ok False) on any failure."""
    if when_utc.tzinfo is None:
        when_utc = when_utc.replace(tzinfo=timezone.utc)
    when_utc = when_utc.astimezone(timezone.utc)
    d0 = when_utc.date()
    url = (f"{FORECAST}?latitude={lat:.3f}&longitude={lon:.3f}&hourly={HOURLY}&timezone=UTC"
           f"&start_date={d0}&end_date={d0 + timedelta(days=1)}&wind_speed_unit=kmh")
    for i in range(retries + 1):
        try:
            return dict(window(_hourly(_get(url)), when_utc), fetched=datetime.now(timezone.utc).isoformat(), source="open-meteo")
        except Exception:                               # noqa: BLE001
            time.sleep(1.0 + i)
    return dict(NEUTRAL, source="neutral (fetch failed)")


def archive(lat, lon, start, end):
    url = (f"{ARCHIVE}?latitude={lat:.3f}&longitude={lon:.3f}&hourly={HOURLY}&timezone=UTC"
           f"&start_date={start}&end_date={end}&wind_speed_unit=kmh")
    return _hourly(_get(url, timeout=40))


def flags(wx):
    f = []
    if not wx or not wx.get("ok"):
        return f
    if (wx.get("rain") or 0) >= 3.0:
        f.append("heavy rain")
    elif (wx.get("rain") or 0) >= 1.0:
        f.append("rain")
    if (wx.get("wind") or 0) >= 35 or (wx.get("gust") or 0) >= 60:
        f.append("strong wind")
    if (wx.get("feels") if wx.get("feels") is not None else wx.get("temp") or 15) >= 29:
        f.append("heat")
    if (wx.get("snow") or 0) > 0.05:
        f.append("snow")
    if wx.get("temp") is not None and wx["temp"] <= 0:
        f.append("cold")
    return f


def effects(wx, roof="open", cal=None):
    """-> {goals, quality, foul, fatigue, late_press, var, flags, note}. Neutral under a roof / no data."""
    out = {"goals": 1.0, "quality": 1.0, "foul": 1.0, "fatigue": 0.0, "late_press": 1.0, "var": 0.0, "flags": [], "note": None}
    if roof in ("retractable", "closed") or not wx or not wx.get("ok"):
        out["note"] = None
        out["roof"] = roof
        return out
    cal = dict(DEFAULT_CAL, **(cal or {}))
    cap = lambda x: min(1 + CAP, max(1 - CAP, x))
    fl = flags(wx)
    if "heavy rain" in fl:
        out["goals"] *= cal["rain_goals"]; out["quality"] *= 0.98; out["foul"] *= 1.02
    elif "rain" in fl:
        out["quality"] *= 0.99
    if "strong wind" in fl:
        out["goals"] *= cal["wind_goals"]; out["quality"] *= 0.98; out["var"] += 0.05
    if "heat" in fl:
        hum = (wx.get("rh") or 50) / 100.0
        out["fatigue"] += min(0.035, 0.015 + 0.02 * hum)
        out["late_press"] *= 0.95; out["goals"] *= cal["heat_goals"]
    if "snow" in fl:
        out["goals"] *= cal["snow_goals"]; out["quality"] *= 0.98
    out["goals"], out["quality"], out["foul"] = cap(out["goals"]), cap(out["quality"]), cap(out["foul"])
    out["flags"] = fl
    if fl:
        bits = []
        if wx.get("temp") is not None:
            bits.append(f"{wx['temp']:.0f}C")
        if "rain" in " ".join(fl):
            bits.append(f"{wx['rain']:.1f}mm/h rain")
        if "strong wind" in fl:
            bits.append(f"wind {wx['wind']:.0f} km/h (gusts {wx['gust']:.0f})")
        if "heat" in fl:
            bits.append(f"feels {wx.get('feels', 0):.0f}C, {wx.get('rh') or 0:.0f}% RH")
        if "snow" in fl:
            bits.append("snow")
        if "cold" in fl and "snow" not in fl:
            bits.append("freezing")
        out["note"] = "WX " + ", ".join(bits)
    return out


def bucket(wx):
    f = flags(wx)
    return ("heavy rain" if "heavy rain" in f else "rain" if "rain" in f else
            "wind" if "strong wind" in f else "heat" if "heat" in f else "snow" if "snow" in f else "cold" if "cold" in f else "normal")


def calibrate(rows, k=60.0):
    """rows: [{'wx': {...}, 'goals': total goals, 'exp': model/league expected goals}]. Shrunk ratio per bucket."""
    agg = {}
    for r in rows:
        b = bucket(r["wx"])
        a = agg.setdefault(b, [0.0, 0.0, 0])
        a[0] += r["goals"]; a[1] += r.get("exp") or 0.0; a[2] += 1
    base = agg.get("normal", [1, 1, 1])
    base_ratio = base[0] / max(1e-9, base[1])
    out = {}
    for b, (g, e, n) in agg.items():
        ratio = (g / max(1e-9, e)) / max(1e-9, base_ratio)
        shr = n / (n + k)
        out[b] = {"n": n, "raw": round(ratio, 3), "shrunk": round(min(1 + CAP, max(1 - CAP, 1 + (ratio - 1) * shr)), 3),
                  "goals_pm": round(g / max(1, n), 3)}
    return out
