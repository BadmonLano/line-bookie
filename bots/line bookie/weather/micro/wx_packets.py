#!/usr/bin/env python3
r"""wx_packets.py - Line Bookie weather packets with sports parity (2026-10-28, owner: "the same things that arrive in the
sports packet should be in the weather packet"). Paper data only: no orders, no Kalshi auth, public sources.

One weather "game" = one city x kind (high|low) x climate day. Packets mirror the sports lane:
  slate_package   (weather slate: every city/kind on today's board + tomorrow preview, schedule of packets)
  game_package    (per market: sim/model probabilities per bracket, Kalshi prices + edge after fees, sources and
                   conflicts, story behind the number, lineup_check analog = station/obs freshness, sim_runs_info,
                   learnings excerpt, stake_zone, decision fields)
  packet_update   (same shape, re-run at later slots; carries `changes` vs the last packet)
  autopsy         (after settlement: actual vs forecast, bracket grades, our tickets graded, LEARNINGS.md stub)

    python wx_packets.py due [--test] [--out DIR]          what the scheduler runs (gated by the ONE switch)
    python wx_packets.py slate [--test] [--out DIR] [--date YYYY-MM-DD]
    python wx_packets.py market --st NYC --kind high [--date D] [--test] [--out DIR]
    python wx_packets.py autopsy [--date D] [--test] [--out DIR]
    python wx_packets.py validate DIR                       schema check of packets in DIR

SCHEDULE (station-local wall clock unless marked ET; see TIMING below):
  slate            07:00 ET  today's board          21:30 ET  tomorrow preview (after 18z runs + 19:30 ensemble save)
  LOW  game_package 08:00 local D0 (overnight low mostly in; 06z/12z runs + HRRR)
  HIGH game_package 10:00 local D0 (12z runs + HRRR, morning obs pace)
  HIGH packet_update 13:00 local (always; best backtest slot)   16:00 local (only if material change)
  LOW  packet_update 16:00 local (only if material change: evening front / late-day drop risk)
  autopsy          10:00 ET and 15:30 ET for yesterday (CLI out overnight; Kalshi expected settle ~15:00 ET D+1)
Gate: config\bookie_tunables.json cadence_enabled AND lane_weather (one switch for everything)."""
import argparse, json, math, os, re, sys, time, traceback
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np

from wx_common import KALSHI, UTC, WX, LOGS, DATA, db, ENS_DB_PATH, get_json, get_text, kalshi_fee, log, lst_day_window_utc, lst_offset_hours, stations

ROOT = WX.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ET = ZoneInfo("America/New_York")
STATE = LOGS / "wx_packets_state.json"
LEDGER = LOGS / "market" / "wx_packets.jsonl"
KEPT = WX / "packets" / "sent"
POINTS = DATA / "nws_points.json"
LEARN_ROOT = ROOT / "weather" / "locations"             # 2026-10-31 moved from teams\weather
OM_MODELS = ["ncep_nbm_conus", "gfs_hrrr", "gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless"]
W = {"ncep_nbm_conus": 0.25, "gfs_hrrr": 0.15, "nws": 0.20, "gfs_seamless": 0.10, "ecmwf_ifs025": 0.15, "icon_seamless": 0.08, "gem_seamless": 0.07}
SIMS = 20000
SLOTS = {"high": [(10, "game_package", True), (13, "packet_update", True), (16, "packet_update", False)],
         "low": [(8, "game_package", True), (16, "packet_update", False)]}
ET_JOBS = [((7, 0), "slate_today"), ((21, 30), "slate_tomorrow"), ((10, 0), "autopsy"), ((15, 30), "autopsy")]
WINDOW_MIN = 25          # a slot is due from its time until +25 min (scheduler ticks every 15)
QUIRKS = {
    "NYC": "KNYC Central Park: hourly METAR only (:51); tree canopy runs cool on sunny afternoons; CLI max often ~1F above hourly METAR max.",
    "AUS": "Settles on Bergstrom (KAUS), not Camp Mabry.", "DEN": "Airport KDEN ~20mi NE of downtown; downslope/upslope swings, big bust risk with fronts.",
    "DFW": "DFW airport, not Love Field.", "HOU": "Hobby (KHOU), not IAH; Gulf moisture keeps lows up.", "MDW": "Midway, not O'Hare; lake breeze cools highs.",
    "SDF": "Louisville; series title says SATX (Kalshi naming quirk).", "SFO": "Marine layer / fog caps highs.", "SAN": "Marine layer caps highs.",
    "LAX": "Coastal; marine layer and offshore (Santa Ana) winds swing highs.", "SEA": "Marine air; clouds cap highs.", "BOS": "Sea breeze off the water cuts highs.",
    "MSY": "Gulf wind keeps lows up.", "PHX": "Clear-sky desert: highs track forecast closely; lows urban-heat elevated.", "LAS": "Desert; big diurnal range."}
TIMING = {
    "summary": "Highs: main look 10:00 local, best entry 13:00 local (backtest), last call 16:00 local. Lows: main look 08:00 local on the day "
               "(overnight low mostly in), watch 16:00 local for evening cold fronts. Next-day markets open 10:00 ET D-1; the 21:30 ET preview is for "
               "liquidity checks only (books thin, 1-3c post-update moves are smaller than taker fees). Prefer resting limit orders (maker fee ~1/4 of taker).",
    "market_open": "10:00 ET the day before", "trading_close": "11:59 PM local standard time on the day (1 AM ET for Eastern during DST)",
    "settlement": "final NWS Daily Climate Report (CLI) value for the named station; expected expiration ~3 PM ET next day; read rules_primary in the packet",
}


# ------------------------------------------------------------------ switch + helpers
def tunables():
    p = ROOT / "config" / "bookie_tunables.json"
    t = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {k: (v.get("value") if isinstance(v, dict) else v) for k, v in t.items()}


def switch_on():
    t = tunables()
    return bool(t.get("cadence_enabled")) and bool(t.get("lane_weather", True)), t


SIM_CFG = WX / "config" / "wx_sim_config.json"
BRIER_LOG = LOGS / "wx_brier.jsonl"
BIAS_NOTE = ("BIAS IS ALREADY IN THE SIM CENTER: every model was corrected by its own 21-day raw-minus-CLI bias for this city "
             "before blending (see sources.blend.model_bias). Do NOT add a warm/cold shift again in the chair.")


def sim_cfg():
    d = {"bias_window_days": 21, "bias_min_days": 7, "bias_shrink": 1.0, "sigma_floor_pre_peak_f": 1.5, "pre_peak_hours": 3,
         "sigma_floor_late_f": 1.0, "late_local_hour": 14, "prob_clip": [0.02, 0.98], "brier_log": True,
         "blend_weights": dict(W), "hrrr_ramp": None, "sigma_calibration": {"enabled": False}, "obs_weight": None, "sigma_table": {}}
    try:
        d.update({k: v for k, v in json.loads(SIM_CFG.read_text(encoding="utf-8-sig")).items() if not k.startswith("_")})
    except (OSError, ValueError):
        pass
    return d


def clip_p(p, C=None):
    lo, hi = (C or sim_cfg()).get("prob_clip") or [0.02, 0.98]
    return None if p is None else min(max(float(p), lo), hi)


def model_bias(st, kind, days=21):
    """Per-model bias for this city: mean(raw lead-1 forecast - CLI) over the last `days` days. Positive = model ran warm."""
    c = db(); col = "tmax" if kind == "high" else "tmin"
    q = f"""SELECT f.model, f.{col}, cl.{kind} FROM fc_daily f JOIN cli cl ON cl.station=f.station AND cl.date=f.date
            WHERE f.station=? AND f.lead=1 AND f.date >= ? AND f.date < ?"""
    rows = c.execute(q, (st, (date.today() - timedelta(days=days)).isoformat(), date.today().isoformat())).fetchall()
    by = {}
    for m, fc, a in rows:
        if fc is not None and a is not None:
            by.setdefault(m, []).append(fc - a)
    return {m: {"n": len(v), "bias_f": round(float(np.mean(v)), 2)} for m, v in by.items()}


def jl(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, default=str) + "\n")


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(s):
    STATE.write_text(json.dumps(s, indent=1, default=str))


def inbox_dir():
    sys.path.insert(0, str(ROOT))
    try:
        from line_bookie import P
        return Path(P.inbox), Path(P.comms_orders), Path(P.comms_relay)
    except Exception:
        c = ROOT / "comms"
        return c / "inbox", c / "orders", c / "relay"


def write_packet(pk, name, out=None):
    """out=None -> real delivery: comms\\inbox + kept copy in weather\\packets\\sent. out=DIR -> test folder only."""
    tgt = Path(out) if out else inbox_dir()[0]
    if not out:   # 2026-10-30 nowcast leak fix: live inbox only takes non-paper packets with no pre-filled decision
        if pk.get("paper") or str(pk.get("lane", "")).lower() in ("paper", "nowcast") or pk.get("layer") == "net":
            raise ValueError(f"paper/nowcast packet refused for live inbox: {name}")
        pk["decision"] = None
        for k in ("action", "recommendation"):
            if isinstance(pk.get(k), str) and pk[k].upper() == "BET" or k == "recommendation" and isinstance(pk.get(k), dict) and pk[k].get("action") == "BET":
                pk.pop(k)
    # public build: the weather lane ships ON as a labeled EXAMPLE lane (study and adapt it; tickets still need
    # the user's typed confirmation like every other lane)
    pk.setdefault("example_lane", True)
    pk.setdefault("example_note", "EXAMPLE LANE (public build): weather sims are a worked example to study and adapt. "
                  "Every ticket still waits for your confirmation (python line_bookie.py confirm).")
    sys.path.insert(0, str(ROOT))
    from line_bookie import readiness_attach
    pk["bet_probability_layer"] = "weather_model_mc"
    readiness_attach(pk)
    tgt.mkdir(parents=True, exist_ok=True)
    tmp = (tgt / name).with_suffix(".tmp")
    tmp.write_text(json.dumps(pk, indent=1, default=str), encoding="utf-8"); tmp.replace(tgt / name)
    if not out:
        KEPT.mkdir(parents=True, exist_ok=True)
        (KEPT / name).write_text(json.dumps(pk, indent=1, default=str), encoding="utf-8")
    return str(tgt / name)


def now_et():
    return datetime.now(ET)


def ev_code(D):
    return f"{D:%y}{D.strftime('%b').upper()}{D:%d}"


# ------------------------------------------------------------------ sources
def kalshi_event(series, D):
    out = []
    for ser in series:
        r = get_json(f"{KALSHI}/markets", {"series_ticker": ser, "event_ticker": f"{ser}-{ev_code(D)}", "limit": 100})
        out += r.get("markets") or []
    return out


def f2(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def in_bucket_int(ks, m):
    st, fl, cp = m.get("strike_type"), f2(m.get("floor_strike")), f2(m.get("cap_strike"))
    if st == "greater":
        return ks > fl
    if st == "less":
        return ks < cp
    if st == "between":
        return (ks >= fl) & (ks <= cp)
    return np.zeros_like(ks, dtype=bool)


def om_forecast(S, D):
    """Open-Meteo: per-model hourly temps (+ cloud, dewpoint, wind, precip prob, pressure) -> LST-day max/min per model."""
    p = {"latitude": S["lat"], "longitude": S["lon"], "hourly": "temperature_2m,cloud_cover,dew_point_2m,wind_speed_10m,wind_direction_10m,pressure_msl,precipitation_probability",
         "models": ",".join(OM_MODELS), "temperature_unit": "fahrenheit", "wind_speed_unit": "kn", "timezone": "GMT",
         "start_date": (D - timedelta(days=1)).isoformat(), "end_date": (D + timedelta(days=1)).isoformat()}
    d = get_json("https://api.open-meteo.com/v1/forecast", p, timeout=60)
    h = d.get("hourly") or {}
    times = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in h.get("time", [])]
    w0, w1 = lst_day_window_utc(D, S["tz"])
    idx = [i for i, t in enumerate(times) if w0 <= t < w1]
    models, feats = {}, {}
    nowu = datetime.now(UTC)
    for m in OM_MODELS:
        allv = [(times[i], h.get(f"temperature_2m_{m}", [None] * len(times))[i]) for i in idx]
        v = [x for _, x in allv if x is not None]
        if len(v) >= 18:
            rest_tv = [(t, x) for t, x in allv if x is not None and t >= nowu - timedelta(minutes=30)]
            rest = [x for _, x in rest_tv]
            models[m] = {"tmax": round(max(v), 1), "tmin": round(min(v), 1), "hours": len(v),
                         "rest_max": round(max(rest), 1) if rest else None, "rest_min": round(min(rest), 1) if rest else None, "rest_hours": len(rest)}
            # 2026-10-30 chair fix: WHEN the rest-of-day extreme happens, so the obs-gap pull fades with hours to THAT extreme
            # (before: hours to the whole-day extreme hour-of-day; an end-of-day 00:00 low or an already-passed midnight peak gave
            #  negative hours -> full x1.00 weight on tonight's low, e.g. EWR low +3.4F from the afternoon high's gap).
            if rest_tv:
                models[m]["rest_max_at"] = max(rest_tv, key=lambda z: z[1])[0].isoformat()
                models[m]["rest_min_at"] = min(rest_tv, key=lambda z: z[1])[0].isoformat()
            # peak fix 2026-10-28: model temp at the current hour + whether the model's daily max/min hour has passed
            cur = [x for t, x in allv if x is not None and abs((t - nowu).total_seconds()) <= 1800]
            pk_hi = max(((t, x) for t, x in allv if x is not None), key=lambda z: z[1])[0]
            pk_lo = min(((t, x) for t, x in allv if x is not None), key=lambda z: z[1])[0]
            models[m].update({"now_val": round(cur[0], 1) if cur else None, "peak_passed_high": nowu > pk_hi + timedelta(minutes=30), "peak_passed_low": nowu > pk_lo + timedelta(minutes=30)})
            # 2026-10-30 obs-gap time fix: keep the last ~6h of model hours so the gap compares the reading to the model AT THE READING'S TIME
            # (api.weather.gov obs lag ~60-90 min; on the morning ramp a 08:52 reading vs the 10:00 model value faked a -6F cold gap).
            models[m]["recent_hourly"] = [[t.isoformat(), round(x, 1)] for t, x in allv if x is not None and nowu - timedelta(hours=6) <= t <= nowu + timedelta(minutes=90)]
            # 2026-10-31 chair fix: keep the rest-of-day hourly series so the obs gap can fade PER HOUR (see simulate). Before, a morning
            # reading-vs-model gap was added to the single rest-of-day min: EWR/NYC low 10-31 08:00, models' min sat at "now" (x1.00 weight)
            # so +3.9F also lifted tonight's 1 AM EDT cooling and the sim locked the low at the morning reading (EWR 47+ at 89% vs market 29%).
            models[m]["rest_hourly"] = [[t.isoformat(), round(x, 1)] for t, x in rest_tv]
    def series(var):
        for m in ("ncep_nbm_conus", "gfs_hrrr", "gfs_seamless", "ecmwf_ifs025"):
            v = h.get(f"{var}_{m}")
            if v and sum(x is not None for x in (v[i] for i in idx)) >= 18:
                return [v[i] for i in idx], m
        return [], None
    tz = ZoneInfo(S["tz"])
    loc = [times[i].astimezone(tz) for i in idx]
    cc, src = series("cloud_cover"); dp, _ = series("dew_point_2m"); ws, _ = series("wind_speed_10m"); wd, _ = series("wind_direction_10m")
    pr, _ = series("pressure_msl"); pp, _ = series("precipitation_probability")
    day = [i for i, t in enumerate(loc) if 10 <= t.hour <= 17]
    night = [i for i, t in enumerate(loc) if t.hour <= 8 or t.hour >= 21]
    def avg(a, ii):
        v = [a[i] for i in ii if i < len(a) and a[i] is not None]
        return round(sum(v) / len(v), 1) if v else None
    feats = {"source_model": src, "cloud_day_pct": avg(cc, day), "cloud_night_pct": avg(cc, night), "dewpt_avg_f": avg(dp, range(len(dp))),
             "wind_max_kt": round(max([x for x in ws if x is not None]), 1) if ws and any(x is not None for x in ws) else None,
             "wind_dir_am": avg(wd, [i for i, t in enumerate(loc) if 6 <= t.hour <= 9]), "wind_dir_pm": avg(wd, [i for i, t in enumerate(loc) if 15 <= t.hour <= 18]),
             "pressure_change_hpa": round(pr[-1] - pr[0], 1) if pr and pr[0] is not None and pr[-1] is not None else None,
             "precip_prob_max": max([x for x in pp if x is not None], default=None) if pp else None}
    # hour of extreme (nbm or first model) for timing context
    tv, _ = series("temperature_2m")
    if tv and any(x is not None for x in tv):
        good = [(x, loc[i]) for i, x in enumerate(tv) if x is not None]
        feats["hour_of_high_local"] = max(good)[1].strftime("%H:%M"); feats["hour_of_low_local"] = min(good)[1].strftime("%H:%M")
    return models, feats


def nws_point(S, st):
    pts = json.loads(POINTS.read_text()) if POINTS.exists() else {}
    if st not in pts:
        r = get_json(f"https://api.weather.gov/points/{S['lat']:.4f},{S['lon']:.4f}")
        pr = r.get("properties") or {}
        pts[st] = {"grid": pr.get("forecastGridData"), "forecast": pr.get("forecast"), "office": pr.get("gridId")}
        POINTS.write_text(json.dumps(pts, indent=1))
    return pts[st]


def nws_forecast(S, st, D, kind):
    """NWS gridpoint max/min temperature for the day (the human forecast; its own office, the settlement authority's forecast)."""
    try:
        g = nws_point(S, st)["grid"]
        r = get_json(g)
        var = (r.get("properties") or {}).get("maxTemperature" if kind == "high" else "minTemperature") or {}
        tz = ZoneInfo(S["tz"])
        for v in var.get("values") or []:
            start = datetime.fromisoformat(v["validTime"].split("/")[0])
            ld = start.astimezone(tz).date()
            # maxT period starts ~7am local on D; minT period starts ~7pm local on D-1
            if (kind == "high" and ld == D) or (kind == "low" and (ld == D - timedelta(days=1) and start.astimezone(tz).hour >= 12 or ld == D and start.astimezone(tz).hour < 6)):
                c = v["value"]
                return round(c * 9 / 5 + 32, 1) if c is not None else None, (r.get("properties") or {}).get("updateTime")
    except Exception as e:
        return None, f"error {e}"
    return None, None


def afd_excerpt(S, n=1400):
    try:
        wfo = S.get("wfo")
        lst = get_json(f"https://api.weather.gov/products/types/AFD/locations/{wfo}")
        items = lst.get("@graph") or []
        if not items:
            return None
        p = get_json(items[0]["@id"])
        txt = p.get("productText") or ""
        m = re.search(r"\.(KEY MESSAGES|SYNOPSIS|NEAR TERM|SHORT TERM)[^\n]*\n(.+?)(\n&&|\n\.[A-Z ]+\.\.\.)", txt, re.S)
        body = (m.group(2) if m else txt[:n]).strip()
        return {"office": wfo, "issued": p.get("issuanceTime"), "section": m.group(1) if m else "head", "text": re.sub(r"\s+", " ", body)[:n]}
    except Exception as e:
        return {"error": str(e)[:200]}


def ensemble(st, D):
    c = db(ENS_DB_PATH)
    row = c.execute("SELECT max(saved_utc) FROM ens_daily WHERE station=? AND lst_date=?", (st, D.isoformat())).fetchone()
    if not row or not row[0]:
        return None
    rows = c.execute("SELECT model, tmax, tmin FROM ens_daily WHERE station=? AND lst_date=? AND saved_utc=?", (st, D.isoformat(), row[0])).fetchall()
    by = {}
    for m, a, b in rows:
        by.setdefault(m, []).append((a, b))
    return {"saved_utc": row[0], "models": {m: len(v) for m, v in by.items()}, "members": [(a, b) for v in by.values() for a, b in v if a is not None and b is not None]}


def recent_bias(st, kind, days=21):
    """Forecast (lead-1 multi-model mean) minus CLI over the last `days` settled days: bias and MAE, plus last 7 rows."""
    c = db()
    col = "tmax" if kind == "high" else "tmin"
    q = f"""SELECT f.date, AVG(f.{col}), cl.{kind} FROM fc_daily f JOIN cli cl ON cl.station=f.station AND cl.date=f.date
            WHERE f.station=? AND f.lead=1 AND f.date >= ? GROUP BY f.date ORDER BY f.date"""
    r = c.execute(q, (st, (date.today() - timedelta(days=days)).isoformat())).fetchall()
    r = [(d, fc, a) for d, fc, a in r if fc is not None and a is not None]
    if not r:
        return {"n": 0}
    err = [fc - a for _, fc, a in r]
    return {"n": len(r), "bias_f": round(float(np.mean(err)), 2), "mae_f": round(float(np.mean(np.abs(err))), 2),
            "last7": [{"date": d, "fc": round(fc, 1), "actual": a, "miss": round(fc - a, 1)} for d, fc, a in r[-7:]],
            "note": "bias = forecast minus actual (positive = forecasts ran warm)"}


def obs_today(S, D):
    """Settlement-station obs so far in the LST climate day + freshness (lineup_check analog)."""
    now = datetime.now(UTC)
    w0, w1 = lst_day_window_utc(D, S["tz"])
    out = {"station": S["icao"], "source": "api.weather.gov observations (METAR)", "checked_at": now_et().isoformat(timespec="seconds")}
    if now <= w0:
        out.update({"status": "day not started", "so_far_max": None, "so_far_min": None})
        return out
    try:
        d = get_json(f"https://api.weather.gov/stations/{S['icao']}/observations",
                     {"start": w0.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": min(now, w1).strftime("%Y-%m-%dT%H:%M:%SZ")})
        pts = []
        for f in d.get("features") or []:
            p = f["properties"]; t = p.get("temperature") or {}
            if t.get("value") is not None:
                pts.append((datetime.fromisoformat(p["timestamp"]), round(t["value"] * 9 / 5 + 32, 1), p))
        # whole-C 5-min obs (no METAR T-group): true value is in [C-0.5, C+0.5), so the certain max/min so far is the bound (fix 2026-10-28)
        def _bound(v_f, p, hi):
            if re.search(r"\sT[01]\d{3}[01]\d{3}", p.get("rawMessage") or ""):
                return v_f
            c = (v_f - 32) * 5 / 9
            return round((round(c) + (-0.5 if hi else 0.5)) * 9 / 5 + 32, 1) if abs(c - round(c)) < 0.06 else v_f
        pts.sort(key=lambda x: x[0])
        if not pts:
            out.update({"status": "no obs", "so_far_max": None, "so_far_min": None}); return out
        last_t, last_v, lp = pts[-1]
        age = (now - last_t).total_seconds() / 60
        wind = (lp.get("windSpeed") or {}).get("value"); wdir = (lp.get("windDirection") or {}).get("value")
        dew = (lp.get("dewpoint") or {}).get("value")
        sky = [c.get("amount") for c in (lp.get("cloudLayers") or [])]
        so_max, so_min, src2 = max(_bound(v, p, True) for _, v, p in pts), min(_bound(v, p, False) for _, v, p in pts), "hourly temps"
        try:   # wx_live.live_obs: METAR T-group tenths + 6-hr max/min groups + IEM ASOS 5-min (what the CLI actually sees)
            import wx_live
            lo = wx_live.live_obs(S, D, now)
            if lo:
                so_max, so_min, src2 = max(so_max, lo["max"]), min(so_min, lo["min"]), "METAR T-group + 6h max/min groups + IEM 5-min"
        except Exception:
            pass
        out.update({"status": "ok" if age <= 90 else "stale", "extremes_source": src2, "n_obs": len(pts), "last_obs_utc": last_t.isoformat(), "last_obs_age_min": round(age),
                    "last_temp_f": last_v, "so_far_max": round(so_max, 1), "so_far_min": round(so_min, 1),
                    "dewpt_f": None if dew is None else round(dew * 9 / 5 + 32, 1), "wind_kmh": wind, "wind_dir": wdir, "sky": sky,
                    "temp_3h_ago": next((v for t, v, _ in reversed(pts) if (last_t - t).total_seconds() >= 3 * 3600), None),
                    "note": "hourly METAR temps are whole-C rounded; CLI max often lands ~1F above the hourly max"})
    except Exception as e:
        out.update({"status": f"error {str(e)[:120]}", "so_far_max": None, "so_far_min": None})
    return out


def learnings(st, S):
    d = LEARN_ROOT / st; d.mkdir(parents=True, exist_ok=True)
    f = d / "LEARNINGS.md"
    if not f.exists():
        f.write_text(f"""# {st} {S.get('name')} ({S.get('icao')}) - LEARNINGS (weather)

Agent notebook for this station. The bookie appends a results stub after every settled day (`## Result <date> <kind>`).
The agent fills the blanks and keeps the sections below current. Append only: never delete old entries.

## Recent results vs sim
(date, kind, actual, sim center, Kalshi favorite, miss F)

## Station quirks
{QUIRKS.get(st, '(settlement station specifics: siting, sea breeze, marine layer, urban heat, sensor rounding)')}

## Model tendencies
(which model runs warm/cold here by season and setup: NBM, HRRR, GFS, ECMWF, NWS office)

## Setups / story
(fronts, clouds, wind direction, rain-cooled highs, radiational cooling lows, timing of the extreme)

## Kalshi line tendencies
(where the market prices this city vs the sim: favorite bracket bias, tails, late moves)

## Hypotheses
(H<n> | claim | evidence for/against | status testing/confirmed/rejected | last date)

## Bets: hit / missed and why
(request id, bet, price, sim_p, result, loss category: sim_wrong / late_front / station_quirk / price_chase / variance)

## Results log
""", encoding="utf-8")
    txt = f.read_text(encoding="utf-8")
    return str(f), txt[-1500:]


# ------------------------------------------------------------------ the sim
def blend_weights(comps, C, hrs_ahead):
    """2026-10-29: config blend_weights; HRRR ramps in only near the extreme (short-range model); NBM keeps a minimum share."""
    base = dict(C.get("blend_weights") or W)
    w = {m: float(base.get(m, 0.05)) for m in comps}
    R_ = C.get("hrrr_ramp")
    if R_ and "gfs_hrrr" in w:
        full, zero, mx = float(R_.get("full_within_hours", 12)), float(R_.get("zero_beyond_hours", 36)), float(R_.get("max_weight", 0.3))
        h = max(0.0, hrs_ahead)
        f = 1.0 if h <= full else 0.0 if h >= zero else (zero - h) / (zero - full)
        others = sum(v for m, v in w.items() if m != "gfs_hrrr") or 1.0
        hw = mx * f
        w = {m: (hw if m == "gfs_hrrr" else v / others * (1 - hw)) for m, v in w.items()}
    if R_ and "ncep_nbm_conus" in w:
        tot = sum(w.values()) or 1.0; mn = float(R_.get("nbm_min_share", 0.0))
        if w["ncep_nbm_conus"] / tot < mn:
            rest = tot - w["ncep_nbm_conus"]
            w = {m: (mn * tot if m == "ncep_nbm_conus" else v / rest * (1 - mn) * tot) for m, v in w.items()}
    return w


def calibrated_sigma(st, kind, lead_days, hrs_ahead, model_sd, C):
    """2026-10-29: sigma from the city's historical blend error (sigma_table, fit by wx_calibrate.py). None = off."""
    S_ = C.get("sigma_calibration") or {}
    if not S_.get("enabled"):
        return None
    lead = "lead1" if lead_days <= 0 else "lead2"
    e = (((C.get("sigma_table") or {}).get(st) or {}).get(kind) or {}).get(lead)
    base = float(e["sd"]) if e else float((S_.get("default_sd_f") or {}).get(lead, 2.6 if lead == "lead1" else 3.1))
    if lead_days >= 2:
        base *= 1 + 0.15 * (lead_days - 1)
    ref = (e or {}).get("mstd") or model_sd or 1.0
    k = float(S_.get("spread_k", 0.3))
    adj = min(float(S_.get("spread_adj_max", 1.3)), max(float(S_.get("spread_adj_min", 0.85)), 1 + k * ((model_sd + 0.5) / (ref + 0.5) - 1)))
    frac = 1.0
    if lead_days <= 0:   # same day: the forecast part shrinks as the extreme nears
        frac = min(1.0, max(float(S_.get("d0_min_frac", 0.45)), math.sqrt(max(0.0, hrs_ahead) / float(S_.get("d0_decay_ref_hours", 12)))))
    sig = max(float(S_.get("sigma_min_f", 1.5)) if hrs_ahead >= 3 else 1.0, base * float(S_.get("inflate", 1.0)) * adj * frac)
    return {"sigma": round(sig, 2), "table_sd": base, "spread_adj": round(adj, 3), "time_frac": round(frac, 3), "lead": lead, "from_table": bool(e)}


def market_anchor(p, mid, bid, ask, C):
    """2026-10-29: p = w x sim + (1-w) x market mid, w = market_anchor.sim_weight (1.0 = off). Only on a real two-sided
    book no wider than max_spread_c; otherwise the sim stands alone."""
    M = C.get("market_anchor") or {}
    w = float(M.get("sim_weight", 1.0))
    if p is None or mid is None or w >= 1.0 or bid <= 0 or ask >= 1 or round((ask - bid) * 100, 6) > float(M.get("max_spread_c", 10)):   # 2026-10-30: round, 44/54 read as 10.000000000000009c
        return p
    return w * p + (1 - w) * mid


def anchor_board(items, C):
    """2026-10-30 chair: coherent market anchor for one event. items = [(p_sim, mid, bid, ask)] for every bracket.
    Tight-book lines get market_anchor(); the rest keep the sim's shape but are rescaled so the board still sums to 1
    (PHX low 10-30 11:00 summed to 0.55: only the tight lines were pulled to the market, the wide ones kept the raw sim).
    Only when the sim brackets cover the whole outcome space (sim sum ~1)."""
    out = [market_anchor(p, mid, bid, ask, C) for p, mid, bid, ask in items]
    ps = [it[0] for it in items]
    if not out or any(p is None for p in ps) or abs(sum(ps) - 1) > 0.02:
        return out
    anch = [q != p for q, p in zip(out, ps)]
    if not any(anch):
        return out
    A = sum(q for q, a in zip(out, anch) if a); U = sum(q for q, a in zip(out, anch) if not a)
    if A < 1 and U > 1e-9:
        k = (1 - A) / U
        return [q if a else q * k for q, a in zip(out, anch)]
    tot = A + U
    return [q / tot for q in out] if tot > 0 else out


def _model_at(mv, at_iso):
    """2026-10-30: model temp at the obs time (linear between hourly values); falls back to now_val (old packets / no series)."""
    try:
        ser = mv.get("recent_hourly") or []
        if at_iso and len(ser) >= 2:
            ta = datetime.fromisoformat(at_iso).astimezone(UTC)
            pts = [(datetime.fromisoformat(s).astimezone(UTC), float(v)) for s, v in ser]
            for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
                if t0 <= ta <= t1:
                    f = (ta - t0).total_seconds() / max(1.0, (t1 - t0).total_seconds())
                    return v0 + f * (v1 - v0)
    except Exception:
        pass
    return mv.get("now_val")


def _hrs_to_rest_extreme(models, rest, kind, fallback):
    """2026-10-30: hours from now to the models' rest-of-day extreme (median over models). Falls back to the old hrs_ahead
    for packets/caches built before rest_max_at/rest_min_at existed."""
    k = "rest_max_at" if kind == "high" else "rest_min_at"
    try:
        nowu = datetime.now(UTC)
        hs = sorted((datetime.fromisoformat(models[m][k]).astimezone(UTC) - nowu).total_seconds() / 3600.0
                    for m in rest if models.get(m, {}).get(k))
        if hs:
            return max(0.0, hs[len(hs) // 2])
    except Exception:
        pass
    return fallback


def obs_gap(gap, hrs_ahead, C):
    """2026-10-29: weight of (latest reading - model now) on the rest-of-day forecast decays with hours to the extreme."""
    O = C.get("obs_weight")
    if not O:
        return gap, 1.0
    w = math.exp(-max(0.0, hrs_ahead) / float(O.get("gap_decay_hours", 4.0)))
    cap = float(O.get("gap_max_f", 4.0))
    return max(-cap, min(cap, gap * w)), w


def simulate(st, S, kind, D, models, nws_v, ens, bias, obs, seed=0, feats=None, C=None):
    C = C or sim_cfg()
    key = "tmax" if kind == "high" else "tmin"
    comps = {m: v[key] for m, v in models.items()}
    if nws_v is not None:
        comps["nws"] = nws_v
    if not comps:
        return None
    tz = ZoneInfo(S["tz"]); nl = datetime.now(tz)
    pk_s = (feats or {}).get("hour_of_high_local" if kind == "high" else "hour_of_low_local") or ("15:00" if kind == "high" else "06:00")
    ph, pm_ = map(int, pk_s.split(":"))
    hrs_ahead = (D - nl.date()).days * 24 + (ph + pm_ / 60) - (nl.hour + nl.minute / 60)   # hours until the extreme (any day)
    Wd = blend_weights(comps, C, hrs_ahead)
    W_ = lambda m: Wd.get(m, 0.0)                                                            # noqa: E731
    wsum = sum(W_(m) for m in comps) or 1.0
    center_raw = sum(W_(m) * v for m, v in comps.items()) / wsum
    # 2026-10-29: per-city/per-model bias (rolling window raw - CLI) replaces the flat half-strength shift. Applied ONCE, here.
    mn = int(C.get("bias_min_days", 7)); shr = float(C.get("bias_shrink", 1.0))
    city_b = (bias.get("bias_f") or 0.0) if bias.get("n", 0) >= mn else 0.0
    bym = bias.get("by_model") or {}
    def mb(m):
        x = bym.get(m) or {}
        return shr * (x["bias_f"] if x.get("n", 0) >= mn else city_b)
    mbias = {m: round(mb(m), 2) for m in comps}
    b = city_b                                       # kept for ensemble shift / notes
    center = sum(W_(m) * (v - mbias[m]) for m, v in comps.items()) / wsum
    mvals = np.array(list(comps.values()))
    ens_sd = None
    if ens and ens["members"]:
        ev = np.array([a if kind == "high" else bb for a, bb in ens["members"]])
        ens_sd = float(ev.std())
    mae = bias.get("mae_f") or 2.0
    lead_days = (D - date.today()).days
    floor = 1.8 if lead_days <= 0 else 2.3 + 0.4 * (lead_days - 1)      # D0 / D-1 floors (Kalshi day-0 miss ~1.0-1.3F, MAE->sd x1.25)
    if lead_days <= 0:   # day-0: same-morning runs beat the lead-1 record used for mae (Kalshi day-0 center miss ~1.0-1.6F)
        sigma = max(1.4, math.sqrt((0.95 * mae) ** 2 + (0.3 * (ens_sd or 0)) ** 2 + (0.3 * float(mvals.std())) ** 2))
    else:
        sigma = max(floor, math.sqrt((1.25 * mae) ** 2 + (0.5 * (ens_sd or 0)) ** 2 + (0.5 * float(mvals.std())) ** 2))
    sigma_old = sigma
    cal = calibrated_sigma(st, kind, lead_days, hrs_ahead, float(mvals.std()), C)
    if cal is not None:
        sigma = cal["sigma"]
    # 2026-10-29 uncertainty floor: >= 1.5F while the extreme is 3h+ away, >= 1.0F after that / after 2 PM local
    hrs_to_peak = 99.0
    if D == nl.date() and (feats or {}).get("hour_of_high_local" if kind == "high" else "hour_of_low_local"):
        hrs_to_peak = hrs_ahead
    elif D < nl.date():
        hrs_to_peak = -99.0
    late = D == nl.date() and nl.hour >= int(C.get("late_local_hour", 14))
    sfloor = float(C["sigma_floor_pre_peak_f"]) if (hrs_to_peak >= float(C.get("pre_peak_hours", 3)) and not late) else float(C["sigma_floor_late_f"])
    sigma = max(sigma, sfloor)
    rng = np.random.default_rng(seed)
    draws = rng.standard_t(6, SIMS) * sigma * math.sqrt(4 / 6) + center          # fat tails (t6, unit-variance scaled)
    floor_note = None
    if obs and obs.get("so_far_max") is not None:
        # Day under way: final = max(observed so far, rest-of-day max) for highs / min(...) for lows.
        # Hourly METAR temps are whole-C rounded and the CLI uses the higher-res sensor: observed extreme gets
        # a +0..+1F (high) / -1..0F (low) jitter. Rest-of-day extreme comes from the models' remaining hours.
        rk = "rest_max" if kind == "high" else "rest_min"
        rest = {m: v[rk] for m, v in models.items() if v.get(rk) is not None and v.get("rest_hours", 0) >= 1}
        o = obs["so_far_max"] if kind == "high" else obs["so_far_min"]
        OWj = C.get("obs_weight") or {}
        j0, j1 = OWj.get("obs_jitter_f") or [0.0, 0.6]
        jit = (rng.uniform(float(j0), float(j1), SIMS) + rng.normal(0.0, float(OWj.get("obs_sensor_sd_f", 0.0)), SIMS)) * (1 if kind == "high" else -1)
        ob_draw = o + jit
        if rest:
            rw = sum(W_(m) for m in rest) or 1.0
            rc = sum(W_(m) * v for m, v in rest.items()) / rw
            # peak fix 2026-10-28 (backtested Jul-Oct 2026: Brier 0.0975->0.0945, edges>=10c on the wrong side 13883->12777):
            # shift rest-of-day by (latest real reading - model at this hour); drop the bias correction once the model peak has passed.
            nv = {m: _model_at(models[m], obs.get("last_obs_utc")) for m in rest}
            nv = {m: v for m, v in nv.items() if v is not None}
            gap = 0.0; gap_raw = 0.0; gw = 1.0
            if nv and obs.get("last_temp_f") is not None and (obs.get("last_obs_age_min") or 999) <= 90:
                gap_raw = obs["last_temp_f"] - sum(W_(m) * v for m, v in nv.items()) / (sum(W_(m) for m in nv) or 1.0)
                gap, gw = obs_gap(gap_raw, _hrs_to_rest_extreme(models, rest, kind, hrs_ahead), C)   # pull fades with hours to the REST-OF-DAY extreme (2026-10-30 fix)
            pk = "peak_passed_high" if kind == "high" else "peak_passed_low"
            past = any(models[m].get(pk) for m in rest) and sum(bool(models[m].get(pk)) for m in rest) * 2 >= len(rest)
            rb = sum(W_(m) * mb(m) for m in rest) / rw
            per_hour = False
            OWg = C.get("obs_weight") or {}
            if OWg and all(models[m].get("rest_hourly") for m in rest):
                # 2026-10-31 chair fix: extreme over the remaining hours of (model + gap x exp(-hours_to_that_hour / decay)), per model.
                # A morning gap now fades for tonight's hours instead of riding the whole rest of day.
                g = max(-float(OWg.get("gap_max_f", 4.0)), min(float(OWg.get("gap_max_f", 4.0)), gap_raw))
                dec = float(OWg.get("gap_decay_hours", 4.0)); nowu_ = datetime.now(UTC); ext = {}
                for m in rest:
                    vals = [float(v) + g * math.exp(-max(0.0, (datetime.fromisoformat(t).astimezone(UTC) - nowu_).total_seconds() / 3600.0) / dec)
                            for t, v in models[m]["rest_hourly"] if v is not None]
                    if vals:
                        ext[m] = max(vals) if kind == "high" else min(vals)
                if len(ext) == len(rest):
                    rc = sum(W_(m) * v for m, v in ext.items()) / rw - (0.0 if past else rb)
                    per_hour = True
            if not per_hour:
                rc = rc + gap - (0.0 if past else rb)       # per-model bias, once (gap already re-anchors to the live reading)
            hrs_left = max(v.get("rest_hours", 0) for v in models.values())
            OW = C.get("obs_weight") or {}
            rs = max(sfloor, sigma * max(float(OW.get("rest_sigma_min_frac", 0.4)), min(1.0, 0.4 + hrs_left / 24)))
            rdraw = rng.standard_t(6, SIMS) * rs * math.sqrt(4 / 6) + rc
            draws = np.maximum(ob_draw, rdraw) if kind == "high" else np.minimum(ob_draw, rdraw)
            floor_note = f"day under way: observed {'max' if kind == 'high' else 'min'} so far {o}F (+sensor jitter) vs rest-of-day model {'max' if kind == 'high' else 'min'} {rc:.1f}F (sd {rs:.1f}, {hrs_left}h left, obs-model gap {gap_raw:+.1f}F {'faded per hour' if per_hour else f'x{gw:.2f} = {gap:+.1f}F'}, {'peak passed, no bias' if past else 'bias applied'})"
        else:
            draws = ob_draw; floor_note = f"climate day over per models: observed {o}F (+sensor jitter)"
    ints = np.rint(draws).astype(int)
    ens_ints = None
    if ens and ens["members"]:
        ens_ints = np.rint(np.array([a if kind == "high" else bb for a, bb in ens["members"]]) - shr * (b or 0.0)).astype(int)
    return {"ints": ints, "ens_ints": ens_ints, "center": round(float(draws.mean()), 2), "forecast_center": round(center, 2), "center_raw": round(center_raw, 2), "sigma": round(sigma, 2),
            "components": {m: round(v, 1) for m, v in comps.items()}, "weights": {m: round(W_(m) / wsum, 3) for m in comps},
            "ens_sd": None if ens_sd is None else round(ens_sd, 2), "bias_applied": round(center - center_raw, 2), "model_bias": mbias, "sigma_floor": sfloor,
            "sigma_old_formula": round(sigma_old, 2), "sigma_cal": cal, "hrs_ahead": round(hrs_ahead, 1),
            "hrs_to_peak": None if abs(hrs_to_peak) == 99.0 else round(hrs_to_peak, 1), "obs_constraint": floor_note,
            "p10": int(np.percentile(ints, 10)), "p50": int(np.percentile(ints, 50)), "p90": int(np.percentile(ints, 90))}


# ------------------------------------------------------------------ packet builders
def build_market(st, kind, D, ptype="game_package", prev=None, seed=0):
    Sall = stations()["stations"]; S = Sall[st]
    t0 = time.time(); errors = {}
    series = S.get("series_high" if kind == "high" else "series_low") or []
    try:
        mk = kalshi_event(series, D)
    except Exception as e:
        mk, errors["kalshi"] = [], str(e)[:200]
    try:
        models, feats = om_forecast(S, D)
    except Exception as e:
        models, feats, errors["open_meteo"] = {}, {}, str(e)[:200]
    nws_v, nws_upd = nws_forecast(S, st, D, kind)
    ens = ensemble(st, D)
    C = sim_cfg()
    bias = recent_bias(st, kind, int(C["bias_window_days"]))
    try:
        bias["by_model"] = model_bias(st, kind, int(C["bias_window_days"]))
    except Exception as e:
        bias["by_model"] = {}; errors["model_bias"] = str(e)[:200]
    bias["note"] = (bias.get("note") or "") + ". " + BIAS_NOTE
    obs = obs_today(S, D) if D <= date.today() else {"status": "future day", "so_far_max": None, "so_far_min": None}
    sim = simulate(st, S, kind, D, models, nws_v, ens, bias, obs, seed, feats=feats, C=C)
    lpath, lex = learnings(st, S)
    tun = tunables()
    ks = np.arange(-60, 141)
    lines, conflicts = [], []
    best = None
    pre = {}
    if sim:   # 2026-10-30 chair: anchor the whole board at once so the brackets still sum to 1 (anchor_board)
        _items, _tk = [], []
        for m in mk:
            b_, a_ = f2(m.get("yes_bid_dollars")) or 0.0, f2(m.get("yes_ask_dollars")) or 1.0
            md_ = (b_ + a_) / 2 if 0 < a_ <= 1 and b_ < a_ else None
            v_ = sim["ints"]
            _items.append((float(in_bucket_int(v_, m).mean()) if v_ is not None and len(v_) else None, md_, b_, a_)); _tk.append(m["ticker"])
        pre = dict(zip(_tk, anchor_board(_items, C)))
    for m in sorted(mk, key=lambda m: (f2(m.get("floor_strike")) or f2(m.get("cap_strike")) or 0)):
        bid, ask = f2(m.get("yes_bid_dollars")) or 0.0, f2(m.get("yes_ask_dollars")) or 1.0
        row = {"ticker": m["ticker"], "label": m.get("yes_sub_title"), "strike_type": m.get("strike_type"), "floor": f2(m.get("floor_strike")), "cap": f2(m.get("cap_strike")),
               "kalshi_bid": round(bid * 100), "kalshi_ask": round(ask * 100), "bid_size": f2(m.get("yes_bid_size_fp")), "ask_size": f2(m.get("yes_ask_size_fp")),
               "last": round((f2(m.get("last_price_dollars")) or 0) * 100), "prev_close": round((f2(m.get("previous_price_dollars")) or 0) * 100),
               "volume": f2(m.get("volume_fp")), "volume_24h": f2(m.get("volume_24h_fp")), "open_interest": f2(m.get("open_interest_fp")), "status": m.get("status"),
               "result": m.get("result") or None}
        if sim:
            def pf(v):
                return float(in_bucket_int(v, m).mean()) if v is not None and len(v) else None
            sp_raw = pf(sim["ints"]); ep = pf(sim["ens_ints"])
            mid = (bid + ask) / 2 if 0 < ask <= 1 and bid < ask else None
            sp_sim = sp_raw
            sp_raw = pre[m["ticker"]] if m["ticker"] in pre else market_anchor(sp_raw, mid, bid, ask, C)   # 2026-10-29: shrink toward the market; 2026-10-30 board-coherent
            sp = clip_p(sp_raw, C); ep = clip_p(ep, C)          # 2026-10-29: clip [0.02, 0.98] before any edge math
            row["sim_p"] = round(sp, 4); row["sim_p_raw"] = round(sp_raw, 4); row["sim_only_p"] = round(sp_sim, 4)
            row["ensemble_p"] = None if ep is None else round(ep, 4)
            row["market_mid_p"] = None if mid is None else round(mid, 3)
            ey = sp - ask - kalshi_fee(ask) if 0 < ask < 1 else None
            en = (1 - sp) - (1 - bid) - kalshi_fee(1 - bid) if 0 < bid < 1 else None
            row["edge_yes_c"] = None if ey is None else round(ey * 100, 1)
            row["edge_no_c"] = None if en is None else round(en * 100, 1)
            row["maker_edge_yes_c"] = None if mid is None else round((sp - bid - kalshi_fee(bid, 0.0175)) * 100, 1) if bid > 0 else None
            if mid is not None and abs(sp - mid) >= 0.10:
                row["divergence"] = f"sim {sp:.2f} vs market {mid:.2f}"
            for side, e in (("yes", ey), ("no", en)):
                if e is not None and (best is None or e > best["edge_c"] / 100):
                    best = {"ticker": m["ticker"], "label": m.get("yes_sub_title"), "side": side, "edge_c": round(e * 100, 1), "sim_p_yes": round(sp, 4),
                            "price_c": round((ask if side == "yes" else 1 - bid) * 100)}
        lines.append(row)
    # market-implied center
    mk_center = None
    mids = [(l["market_mid_p"], l) for l in lines if l.get("market_mid_p")]
    if mids:
        cen = []
        for p, l in mids:
            c = (l["floor"] + l["cap"]) / 2 if l["strike_type"] == "between" else ((l["floor"] + 1.5) if l["strike_type"] == "greater" else (l["cap"] - 1.5))
            cen.append((p, c))
        tot = sum(p for p, _ in cen)
        mk_center = round(sum(p * c for p, c in cen) / tot, 2) if tot else None
    # conflicts (data_conflicts analog)
    if sim:
        comp = sim["components"]
        if len(comp) >= 3 and max(comp.values()) - min(comp.values()) >= 4:
            conflicts.append({"what": "model spread", "detail": f"{min(comp, key=comp.get)} {min(comp.values())}F vs {max(comp, key=comp.get)} {max(comp.values())}F", "severity": "high" if max(comp.values()) - min(comp.values()) >= 6 else "medium"})
        if "nws" in comp and "ncep_nbm_conus" in comp and abs(comp["nws"] - comp["ncep_nbm_conus"]) >= 3:
            conflicts.append({"what": "NWS office vs NBM", "detail": f"NWS {comp['nws']}F vs NBM {comp['ncep_nbm_conus']}F", "severity": "medium"})
        if "gfs_hrrr" in comp and abs(comp["gfs_hrrr"] - sim["forecast_center"]) >= 3:
            conflicts.append({"what": "HRRR vs blend", "detail": f"HRRR {comp['gfs_hrrr']}F vs blend {sim['center']}F", "severity": "medium"})
        if mk_center is not None and abs(mk_center - sim["center"]) >= 2:
            conflicts.append({"what": "sim vs market center", "detail": f"sim {sim['center']}F vs market ~{mk_center}F", "severity": "info"})
    if obs.get("status") == "stale":
        conflicts.append({"what": "stale station obs", "detail": f"last obs {obs.get('last_obs_age_min')} min old", "severity": "high"})
    if bias.get("n", 0) >= 7 and abs(bias.get("bias_f") or 0) >= 1.5:
        conflicts.append({"what": "recent forecast bias", "detail": f"forecasts ran {'warm' if bias['bias_f'] > 0 else 'cold'} by {abs(bias['bias_f'])}F over {bias['n']} days", "severity": "info"})
    # story behind the number
    story = []
    if feats.get("cloud_day_pct") is not None:
        story.append(f"daytime cloud ~{feats['cloud_day_pct']:.0f}% ({'caps the high' if feats['cloud_day_pct'] >= 70 else 'sunny, full heating' if feats['cloud_day_pct'] <= 25 else 'partly cloudy'})" if kind == "high"
                     else f"overnight cloud ~{feats.get('cloud_night_pct') or 0:.0f}% ({'insulates, low stays up' if (feats.get('cloud_night_pct') or 0) >= 70 else 'clear: radiational cooling, low can undercut' if (feats.get('cloud_night_pct') or 0) <= 25 else 'mixed'})")
    if feats.get("pressure_change_hpa") is not None and abs(feats["pressure_change_hpa"]) >= 4:
        story.append(f"pressure {'rising' if feats['pressure_change_hpa'] > 0 else 'falling'} {abs(feats['pressure_change_hpa'])} hPa over the day: front/system passing")
    if feats.get("wind_dir_am") is not None and feats.get("wind_dir_pm") is not None and abs(((feats["wind_dir_pm"] - feats["wind_dir_am"] + 180) % 360) - 180) >= 90:
        story.append(f"wind shift {feats['wind_dir_am']:.0f} -> {feats['wind_dir_pm']:.0f} deg (frontal passage / sea breeze)")
    if (feats.get("precip_prob_max") or 0) >= 50:
        story.append(f"rain chance up to {feats['precip_prob_max']}%: rain-cooled high / timing risk")
    if feats.get("hour_of_high_local") and kind == "high":
        story.append(f"model peak at {feats['hour_of_high_local']} local")
    if feats.get("hour_of_low_local") and kind == "low":
        story.append(f"model low at {feats['hour_of_low_local']} local" + (" (late-day low: the climate-day low may come at night, not dawn)" if feats["hour_of_low_local"] >= "18" else ""))
    afd = afd_excerpt(S)
    first = mk[0] if mk else {}
    D_s = D.isoformat()
    pk = {
        "from": "line_bookie", "sector": "weather", "kind": ptype,
        "what": "Weather sim (multi-model blend + ensemble + NWS office) per bracket vs Kalshi. Not a bet." if ptype == "game_package" else "Weather packet update: re-run with fresh obs/forecasts. Not a bet.",
        "made_at": now_et().isoformat(timespec="seconds"),
        "id": f"lb-wx-{st}-{kind}-{D:%Y%m%d}-{now_et():%H%M}", "game_key": f"weather:{st}:{kind}:{D_s}",
        "game": {"station_code": st, "city": S.get("name"), "station": S.get("icao"), "cli": S.get("cli"), "kind": kind, "date": D_s, "tz": S.get("tz"),
                 "wfo": S.get("wfo"), "lat": S.get("lat"), "lon": S.get("lon"), "elev_m": S.get("elev_m"), "coast_km": S.get("coast_km"), "series": series,
                 "event_ticker": first.get("event_ticker"), "close_time": first.get("close_time"), "expected_expiration": first.get("expected_expiration_time"),
                 "day_rule": S.get("day_rule")},
        "expectation": None if not sim else {"sims": SIMS, "center_f": sim["center"], "forecast_center_f": sim["forecast_center"], "median_f": sim["p50"], "p10_f": sim["p10"], "p90_f": sim["p90"], "sigma_f": sim["sigma"],
                                             "market_center_f": mk_center, "gap_f": None if mk_center is None else round(sim["center"] - mk_center, 2)},
        "sources": {"models_lst_day": models, "nws_office_forecast_f": nws_v, "nws_updated": nws_upd,
                    "ensemble": None if not ens else {"saved_utc": ens["saved_utc"], "members_by_model": ens["models"], "n": len(ens["members"]),
                                                      "p10": float(np.percentile([a if kind == 'high' else b for a, b in ens['members']], 10)),
                                                      "p90": float(np.percentile([a if kind == 'high' else b for a, b in ens['members']], 90))},
                    "blend": None if not sim else {"components": sim["components"], "weights": sim["weights"], "center_raw": sim["center_raw"], "bias_applied": sim["bias_applied"],
                                                   "model_bias": sim["model_bias"], "bias_note": BIAS_NOTE}},
        "data_conflicts": conflicts,
        "context": {"story": story, "features": feats, "afd": afd, "station_quirks": QUIRKS.get(st), "recent_bias": bias,
                    "settlement_rules": first.get("rules_primary"), "settlement_rules_more": (first.get("rules_secondary") or "")[:400]},
        "lineup_check": {**obs, "ensemble_saved_utc": ens and ens["saved_utc"], "material_change": False,
                         "what": "weather analog of the lineup check: settlement-station obs freshness + what has already happened today"},
        "data_freshness": {"ok": obs.get("status") in ("ok", "future day", "day not started") and not errors, "errors": errors,
                           "ensemble_age_h": None if not ens else round((datetime.now(UTC) - datetime.strptime(ens["saved_utc"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=UTC)).total_seconds() / 3600, 1)},
        "lines": lines,
        "best_edge": best,
        "kalshi": {"found": bool(mk), "event_ticker": first.get("event_ticker"), "markets": len(mk), "fee_note": "taker 0.07*P*(1-P) rounded up per contract; maker ~0.0175"},
        "sim_runs_info": None if not sim else {"engine": "multi-model weighted blend -> Student-t(6) Monte Carlo, integer-rounded, obs floor/cap", "sims": SIMS, "seed": seed,
                                               "sigma_parts": {"ens_sd": sim["ens_sd"], "recent_mae": bias.get("mae_f"), "model_spread_sd": round(float(np.std(list(sim["components"].values()))), 2),
                                                               "sigma_floor": sim["sigma_floor"], "hrs_to_peak": sim["hrs_to_peak"], "prob_clip": C.get("prob_clip")},
                                               "obs_constraint": sim["obs_constraint"], "runtime_s": round(time.time() - t0, 1),
                                               "calibration": "NOT yet backtested vs Kalshi (wx_net/wx_mos backtests: no layer earned after fees on average; best slot highs 13:00 local). Treat edges > 15c as likely sim overconfidence until autopsies build a record."},
        "timing": TIMING,
        "stake_zone": {"min_usd": tun.get("stake_min_usd", 0.5), "max_usd": tun.get("stake_max_usd", 10), "cost": "count x limit_price_cents / 100, per bet"},
        "team_learnings": {"station": lpath}, "learnings_excerpt": lex,
        "chair_rules": {"bias": BIAS_NOTE,
                        "p_model": "Order p_model = this packet's sim_p for the bracket (NO side: 1 - sim_p). Move it at most +-10pp, with p_adjust_reason. edge_c alone is refused.",
                        "live_obs": "Send live_obs {station, value_f, at} copied from a fresh fetch (lineup_check.last_temp_f / last_obs_utc is the packet's copy).",
                        "obs_pace": "Before 2 PM station-local, 'X F ahead/behind NWS' cannot justify a bet unless the latest HRRR/NBM agrees: send model_check {model, value_f, run, agrees:true}.",
                        "limits": "No weather bets under 5c, no lottery tickets, one bracket per city/day, never against our own position, max 3 weather cities/day (config\\risk_limits.json weather_orders)."},
        "decision": None, "decision_owner": "agent", "order_intake": str(inbox_dir()[1]), "receipts": str(inbox_dir()[2]),
        "agent_execution_enabled": bool(tun.get("agent_execution_enabled")),
    }
    if ptype == "packet_update" and not prev:
        pk["changes"] = {"note": "no earlier packet for this game in state (first look)"}
    if prev:
        ch = {}
        pe, ne = prev.get("expectation") or {}, pk["expectation"] or {}
        if pe.get("center_f") is not None and ne.get("center_f") is not None:
            ch["center_f"] = {"was": pe["center_f"], "now": ne["center_f"], "delta": round(ne["center_f"] - pe["center_f"], 2)}
        if pe.get("market_center_f") is not None and ne.get("market_center_f") is not None:
            ch["market_center_f"] = {"was": pe["market_center_f"], "now": ne["market_center_f"]}
        pb, nb = prev.get("best_edge") or {}, pk.get("best_edge") or {}
        ch["best_edge"] = {"was": pb, "now": nb}
        pmx = (prev.get("lineup_check") or {}).get("so_far_max"); nmx = obs.get("so_far_max")
        ch["obs_so_far"] = {"was": [pmx, (prev.get("lineup_check") or {}).get("so_far_min")], "now": [nmx, obs.get("so_far_min")]}
        material = abs((ch.get("center_f") or {}).get("delta") or 0) >= 1.0 or (pb.get("ticker"), pb.get("side")) != (nb.get("ticker"), nb.get("side")) \
            or abs((nb.get("edge_c") or 0) - (pb.get("edge_c") or 0)) >= 5
        pk["changes"] = ch; pk["lineup_check"]["material_change"] = bool(material); pk["previous_packet"] = prev.get("_path")
    from line_bookie import readiness_attach
    pk["bet_probability_layer"] = "weather_model_mc"
    readiness_attach(pk)
    return pk


def build_slate(D, label="today"):
    Sall = stations()["stations"]
    sched = []
    for st, S in Sall.items():
        tz = ZoneInfo(S["tz"])
        for kind in ("high", "low"):
            if not S.get("series_high" if kind == "high" else "series_low"):
                continue
            for h, typ, always in SLOTS[kind]:
                t = datetime(D.year, D.month, D.day, h, tzinfo=tz).astimezone(ET)
                sched.append({"game_key": f"weather:{st}:{kind}:{D.isoformat()}", "label": f"{st} {kind.upper()} {S.get('name')}", "packet": typ,
                              "at_et": t.isoformat(timespec="minutes"), "always": always})
    sched.sort(key=lambda r: r["at_et"])
    board = []
    for st, S in Sall.items():
        try:
            m, f = om_forecast(S, D)
            hi = [v["tmax"] for v in m.values()]; lo = [v["tmin"] for v in m.values()]
            board.append({"station_code": st, "city": S.get("name"), "high_range_f": [min(hi), max(hi)] if hi else None, "low_range_f": [min(lo), max(lo)] if lo else None,
                          "cloud_day_pct": f.get("cloud_day_pct"), "precip_prob_max": f.get("precip_prob_max"),
                          "spread_flag": bool(hi and max(hi) - min(hi) >= 4) or bool(lo and max(lo) - min(lo) >= 4)})
        except Exception as e:
            board.append({"station_code": st, "error": str(e)[:120]})
    tun = tunables()
    return {"kind": "slate_package", "sector": "weather", "from": "line_bookie", "date": D.isoformat(), "slate_for": label, "made_at": now_et().isoformat(timespec="seconds"),
            "decision_owner": "agent", "stake_zone": {"min_usd": tun.get("stake_min_usd", 0.5), "max_usd": tun.get("stake_max_usd", 10)},
            "max_tickets_per_idea": tun.get("max_tickets_per_idea", 3), "schedule": sched, "board": board, "timing": TIMING,
            "how": ["One weather game = city x high/low x climate day. Packets: game_package (first look), packet_update (later slots, carries `changes`), autopsy (after settlement).",
                    "Highs: decide at the 13:00-local update unless the 10:00 packet already shows a clear edge with resting-order liquidity.",
                    "Lows: decide on the 08:00-local packet; the 16:00 update only arrives if a late front changes the picture.",
                    "spread_flag = models disagree by 4F+: wider uncertainty, tails cheaper to sell, favorites riskier.",
                    "Move each packet to done after logging bet / pass / expired, same as sports."]}


def build_autopsy(st, kind, D, S, mk, last_pk):
    actual = None; src = None
    for m in mk:
        if m.get("result") == "yes":
            src = "kalshi result"; actual_label = m.get("yes_sub_title"); break
    else:
        actual_label = None
    try:
        c = db(); r = c.execute(f"SELECT {kind} FROM cli WHERE station=? AND date=?", (st, D.isoformat())).fetchone()
        if r and r[0] is not None:
            actual = r[0]; src = (src + " + CLI") if src else "CLI (wx.sqlite)"
    except Exception:
        pass
    if actual is None:
        try:
            j = get_json("https://mesonet.agron.iastate.edu/json/cli.py", {"station": S["icao"], "year": D.year})
            for row in j.get("results") or []:
                if row.get("valid") == D.isoformat():
                    v = row.get("high" if kind == "high" else "low")
                    if v not in (None, "M"):
                        actual = float(v); src = (src + " + IEM CLI") if src else "IEM CLI"
        except Exception:
            pass
    settled = any(m.get("result") in ("yes", "no") for m in mk)
    if actual is None and not settled:
        return None
    graded, brier = [], []
    lines = {l["ticker"]: l for l in (last_pk or {}).get("lines", [])}
    for m in mk:
        res = m.get("result")
        l = lines.get(m["ticker"], {})
        y = 1 if res == "yes" else 0 if res == "no" else None
        if y is not None and l.get("sim_p") is not None:
            brier.append((l["sim_p"] - y) ** 2)
        graded.append({"ticker": m["ticker"], "label": m.get("yes_sub_title"), "result": res, "sim_p": l.get("sim_p"), "market_mid_p": l.get("market_mid_p")})
    exp = (last_pk or {}).get("expectation") or {}
    mbr = [(l.get("market_mid_p") - (1 if m.get("result") == "yes" else 0)) ** 2 for m in mk for l in [lines.get(m["ticker"], {})]
           if m.get("result") in ("yes", "no") and l.get("market_mid_p") is not None]
    C = sim_cfg()
    RC = C.get("recalibration") or {}
    dv = float(RC.get("divergence_p", 0.15))
    div = [(l["sim_p"], l["market_mid_p"], 1 if m.get("result") == "yes" else 0) for m in mk for l in [lines.get(m["ticker"], {})]
           if m.get("result") in ("yes", "no") and l.get("sim_p") is not None and l.get("market_mid_p") is not None and abs(l["sim_p"] - l["market_mid_p"]) >= dv]
    div_held = sum(abs(sp - y) < abs(mp - y) for sp, mp, y in div)        # sim closer to the result than the market
    sig = exp.get("sigma_f")
    miss0 = None if actual is None or exp.get("center_f") is None else exp["center_f"] - actual
    if brier and C.get("brier_log", True):
        try:
            jl(BRIER_LOG, {"date": D.isoformat(), "st": st, "kind": kind, "sim_brier": round(float(np.mean(brier)), 4), "market_brier": round(float(np.mean(mbr)), 4) if mbr else None,
                           "sim_miss_f": None if miss0 is None else round(miss0, 2), "sigma_f": sig, "z": None if miss0 is None or not sig else round(miss0 / sig, 2),
                           "div_n": len(div), "div_held": div_held,
                           "n_brackets": len(brier), "packet": (last_pk or {}).get("id"), "model_bias": (((last_pk or {}).get("sources") or {}).get("blend") or {}).get("model_bias"),
                           "logged": now_et().isoformat(timespec="seconds")})
        except Exception:
            pass
    tickets = []
    _, orders, relay = inbox_dir()
    ev = mk[0]["event_ticker"] if mk else None
    if ev:
        for d in [relay, orders, ROOT / "comms" / "done" / "orders"]:
            if d.exists():
                for f in d.rglob("*.json*"):
                    try:
                        t = f.read_text(encoding="utf-8", errors="ignore")
                        if ev in t:
                            tickets.append(str(f))
                    except Exception:
                        pass
    lpath, _ = learnings(st, S)
    miss = None if actual is None or exp.get("center_f") is None else round(exp["center_f"] - actual, 2)
    with open(lpath, "a", encoding="utf-8") as f:
        f.write(f"\n## Result {D.isoformat()} {kind}  <!-- game:weather:{st}:{kind}:{D.isoformat()} -->\n"
                f"actual {actual}F ({src}); sim center {exp.get('center_f')} (p10-p90 {exp.get('p10_f')}-{exp.get('p90_f')}); market center {exp.get('market_center_f')}; "
                f"miss {miss}F; winning bracket {actual_label}; tickets {len(tickets)}\n- why it missed / held: \n- model that nailed it: \n- learning: \n")
    rcd = recal_directive(st, kind, C)
    return {"kind": "autopsy", "sector": "weather", "from": "line_bookie", "game_key": f"weather:{st}:{kind}:{D.isoformat()}",
            "label": f"{st} {kind.upper()} {S.get('name')} {D.isoformat()}", "created": now_et().isoformat(timespec="seconds"),
            "packet": (last_pk or {}).get("_path"), "sim_vs_actual": {"actual_f": actual, "actual_source": src, "winning_bracket": actual_label,
            "sim_center_f": exp.get("center_f"), "sim_p10_p90": [exp.get("p10_f"), exp.get("p90_f")], "market_center_f": exp.get("market_center_f"), "sim_miss_f": miss,
            "market_miss_f": None if actual is None or exp.get("market_center_f") is None else round(exp["market_center_f"] - actual, 2),
            "components_at_packet": ((last_pk or {}).get("sources") or {}).get("blend")},
            "brackets_graded": graded, "brier": round(float(np.mean(brier)), 4) if brier else None, "settled": settled,
            "tickets_found": tickets, "learnings": {"station": lpath},
            "recalibration": rcd,
            "agent_tasks": (["RECALIBRATE: see 'recalibration' (knobs, why, evidence). Back up, change, test, report each change."] if rcd.get("action") == "recalibrate" else []) + ["Fill the Result stub in the station LEARNINGS.md: why it missed/held, which model nailed it, setup (front/cloud/wind).",
                            "Grade any weather tickets in tickets_found (won/lost, CLV vs closing price).", "Move this autopsy to done."]}


def recal_directive(st, kind, C=None, rows=None):
    """2026-10-29: read the graded history (wx_brier.jsonl) and tell the chair whether to recalibrate, which knobs, why.
    Thresholds: wx_sim_config.json -> recalibration. Returns {"action": "recalibrate"|"none", "checks": [...], ...}."""
    C = C or sim_cfg(); RC = C.get("recalibration") or {}
    if RC.get("enabled") is False:
        return {"action": "none", "why": "recalibration checks off"}
    win = int(RC.get("window_days", 14)); mn = int(RC.get("min_samples", 6))
    cut = (date.today() - timedelta(days=win)).isoformat()
    if rows is None:
        rows = []
        try:
            with open(BRIER_LOG, encoding="utf-8") as f:
                for x in f:
                    try:
                        d = json.loads(x)
                    except ValueError:
                        continue
                    if d.get("date", "") >= cut:
                        rows.append(d)
        except OSError:
            pass
    last = {}
    for d in rows:                                           # one row per city/kind/day (latest wins)
        last[(d.get("st"), d.get("kind"), d.get("date"))] = d
    rows = list(last.values())
    city = [d for d in rows if d.get("st") == st and d.get("kind") == kind]
    checks = []

    def add(name, scope, value, limit, knobs, why, ev):
        checks.append({"check": name, "scope": scope, "value": value, "threshold": limit, "knobs": knobs, "why": why, "evidence": ev})
    # 1) Brier drift vs the market (all cities)
    pr = [d for d in rows if d.get("sim_brier") is not None and d.get("market_brier") is not None]
    if len(pr) >= mn:
        gap = float(np.mean([d["sim_brier"] - d["market_brier"] for d in pr]))
        if gap > float(RC.get("brier_gap_max", 0.01)):
            add("brier_vs_market", "all cities", round(gap, 4), RC.get("brier_gap_max", 0.01), ["market_anchor.sim_weight (lower by 0.1)"],
                "the sim scored worse than the market's own prices; lean more on the market", f"{len(pr)} graded boards in {win}d: sim Brier {np.mean([d['sim_brier'] for d in pr]):.4f} vs market {np.mean([d['market_brier'] for d in pr]):.4f}")
    # 2) spread: misses vs sigma (all cities, then this city)
    zs = [abs(d["z"]) for d in rows if d.get("z") is not None]
    if len(zs) >= mn:
        za = float(RC.get("z_abs", 2.0)); hi = sum(z > za for z in zs) / len(zs); tight = sum(z < 0.5 for z in zs) / len(zs)
        if hi > float(RC.get("z_rate_max", 0.12)):
            add("spread_too_tight", "all cities", round(hi, 3), RC.get("z_rate_max", 0.12), ["sigma_calibration.inflate (raise ~0.1)", "or rerun micro\\wx_calibrate.py --write"],
                f"misses beyond {za} sigma happen more than a calibrated spread allows (~5%)", f"{sum(z > za for z in zs)}/{len(zs)} misses beyond {za} sigma")
        elif tight > float(RC.get("z_tight_rate_max", 0.6)):
            add("spread_too_wide", "all cities", round(tight, 3), RC.get("z_tight_rate_max", 0.6), ["sigma_calibration.inflate (lower ~0.1)"],
                "almost every miss is inside half a sigma; the spread is wider than the errors", f"{sum(z < 0.5 for z in zs)}/{len(zs)} misses under 0.5 sigma")
    cz = [d for d in city if d.get("sim_miss_f") is not None]
    if len(cz) >= max(3, mn // 2):
        b = float(np.mean([d["sim_miss_f"] for d in cz]))
        if abs(b) > float(RC.get("city_bias_max_f", 1.5)):
            add("city_bias", f"{st} {kind}", round(b, 2), RC.get("city_bias_max_f", 1.5), ["bias_shrink (per-city bias strength)", f"sigma_table.{st}.{kind} (rerun wx_calibrate.py)"],
                f"the sim ran {'warm' if b > 0 else 'cold'} here on average after the bias correction", f"{len(cz)} days, mean miss {b:+.2f}F: " + ", ".join(f"{d['date']} {d['sim_miss_f']:+.1f}" for d in cz[-5:]))
    # 3) edges that didn't hold (sim vs market divergences that the market won)
    dn = sum(int(d.get("div_n") or 0) for d in rows); dh = sum(int(d.get("div_held") or 0) for d in rows)
    if dn >= int(RC.get("min_divergences", 10)):
        fail = 1 - dh / dn
        if fail > float(RC.get("edge_fail_rate_max", 0.6)):
            add("edges_not_holding", "all cities", round(fail, 3), RC.get("edge_fail_rate_max", 0.6), ["market_anchor.sim_weight (lower by 0.1)", "risk_limits.json weather_orders min edge"],
                "when the sim disagreed with the market by a lot, the market was closer most of the time", f"market closer on {dn - dh}/{dn} big sim-vs-market gaps in {win}d")
    out = {"action": "recalibrate" if checks else "none", "window_days": win, "graded_rows": len(rows), "checks": checks,
           "config": "weather\\config\\wx_sim_config.json (thresholds: recalibration)"}
    if checks:
        out["chair_steps"] = ["Back up wx_sim_config.json first (backups\\wx_recal_<stamp>).", "Change only the knobs named, one small step each.",
                              "Run python tests\\test_wx_calibration.py and python tests\\replay_wx_calibration.py; keep the change only if Brier does not get worse.",
                              "Report each change to owner: knob, old -> new, the evidence line."]
    return out


# ------------------------------------------------------------------ runners
def last_packet(state, gk):
    p = (state.get("packets") or {}).get(gk)
    if p and Path(p).exists():
        d = json.loads(Path(p).read_text(encoding="utf-8")); d["_path"] = p; return d
    return None


def do_market(st, kind, D, ptype, out, state, always=True):
    gk = f"weather:{st}:{kind}:{D.isoformat()}"
    prev = last_packet(state, gk) if ptype == "packet_update" else None
    pk = build_market(st, kind, D, ptype, prev)
    if ptype == "packet_update" and not always and not pk["lineup_check"]["material_change"]:
        return f"{st} {kind} update skipped (no material change)"
    name = f"line_bookie - weather_{st}_{kind}_{ptype}_{datetime.now():%Y%m%d_%H%M%S}.json"
    path = write_packet(pk, name, out)
    if not out:
        state.setdefault("packets", {})[gk] = str(KEPT / name)
    jl(LEDGER, {"at": pk["made_at"], "game_key": gk, "kind": ptype, "path": path, "test": bool(out), "center": (pk["expectation"] or {}).get("center_f"),
                "best_edge": pk.get("best_edge")})
    be = pk.get("best_edge") or {}
    return f"{st} {kind} {ptype}: center {(pk['expectation'] or {}).get('center_f')} mkt {(pk['expectation'] or {}).get('market_center_f')} best {be.get('side')} {be.get('label')} {be.get('edge_c')}c -> {path}"


def do_slate(D, label, out, state):
    pk = build_slate(D, label)
    path = write_packet(pk, f"line_bookie - weather_slate_{label}_{datetime.now():%Y%m%d_%H%M%S}.json", out)
    jl(LEDGER, {"at": pk["made_at"], "kind": "slate", "label": label, "path": path, "test": bool(out)})
    return f"slate {label} {D}: {len(pk['schedule'])} slots -> {path}"


def do_autopsy(D, out, state):
    Sall = stations()["stations"]; msgs = []
    done = state.setdefault("autopsied", {})
    for st, S in Sall.items():
        for kind in ("high", "low"):
            gk = f"weather:{st}:{kind}:{D.isoformat()}"
            series = S.get("series_high" if kind == "high" else "series_low") or []
            if not series or (gk in done and not out):
                continue
            last = last_packet(state, gk)
            if not last and not out:
                continue                          # only autopsy games we actually sent packets for
            try:
                mk = kalshi_event(series, D)
                au = build_autopsy(st, kind, D, S, mk, last)
            except Exception as e:
                msgs.append(f"{gk} autopsy error {e}"); continue
            if not au:
                msgs.append(f"{gk}: not settled yet"); continue
            path = write_packet(au, f"line_bookie - autopsy_weather_{st}_{kind}_{D:%Y%m%d}_{datetime.now():%H%M%S}.json", out)
            if not out:
                done[gk] = path
            msgs.append(f"{gk} autopsy -> {path}")
            if out:
                return msgs        # test: one sample is enough
    return msgs


def due(out=None, force_now=None):
    on, _ = switch_on()
    if not on and not out:
        return ["switch off (cadence_enabled/lane_weather): idle"]
    state = load_state(); fired = state.setdefault("fired", {}); msgs = []
    now = force_now or datetime.now(UTC)
    net = now.astimezone(ET)
    for (h, mi), job in ET_JOBS:
        t = net.replace(hour=h, minute=mi, second=0, microsecond=0)
        key = f"{job}:{net.date()}:{h:02d}{mi:02d}"
        if t <= net < t + timedelta(minutes=WINDOW_MIN) and key not in fired:
            try:
                if job == "slate_today":
                    msgs.append(do_slate(net.date(), "today", out, state))
                elif job == "slate_tomorrow":
                    msgs.append(do_slate(net.date() + timedelta(days=1), "tomorrow", out, state))
                elif job == "autopsy":
                    msgs += do_autopsy(net.date() - timedelta(days=1), out, state)
                fired[key] = now.isoformat()
            except Exception as e:
                msgs.append(f"{job} error {e}")
    for st, S in stations()["stations"].items():
        tz = ZoneInfo(S["tz"]); loc = now.astimezone(tz); D = loc.date()
        for kind in ("high", "low"):
            if not S.get("series_high" if kind == "high" else "series_low"):
                continue
            for h, typ, always in SLOTS[kind]:
                t = loc.replace(hour=h, minute=0, second=0, microsecond=0)
                key = f"{st}:{kind}:{D}:{h}"
                if t <= loc < t + timedelta(minutes=WINDOW_MIN) and key not in fired:
                    try:
                        gk = f"weather:{st}:{kind}:{D.isoformat()}"
                        typ2 = "game_package" if typ == "packet_update" and not last_packet(state, gk) else typ
                        msgs.append(do_market(st, kind, D, typ2, out, state, always or typ2 == "game_package"))
                        fired[key] = now.isoformat()
                    except Exception as e:
                        msgs.append(f"{key} error {e}")
    # prune fired keys older than 3 days
    cut = (now - timedelta(days=3)).isoformat()
    state["fired"] = {k: v for k, v in fired.items() if v >= cut}
    if not out:
        save_state(state)
    return msgs or ["nothing due"]


REQ = {"game_package": ["from", "sector", "kind", "made_at", "id", "game_key", "game", "expectation", "sources", "data_conflicts", "context", "lineup_check",
                        "data_freshness", "lines", "kalshi", "sim_runs_info", "stake_zone", "team_learnings", "decision", "decision_owner", "order_intake", "receipts"],
       "slate_package": ["kind", "sector", "date", "made_at", "schedule", "board", "how", "stake_zone"],
       "autopsy": ["kind", "sector", "game_key", "sim_vs_actual", "brackets_graded", "learnings", "agent_tasks"]}
REQ["packet_update"] = REQ["game_package"] + ["changes"]


def validate(d):
    bad, n = [], 0
    for f in Path(d).glob("*.json"):
        n += 1
        pk = json.loads(f.read_text(encoding="utf-8"))
        miss = [k for k in REQ.get(pk.get("kind"), []) if k not in pk]
        if pk.get("kind") in ("game_package", "packet_update"):
            if not pk["lines"]:
                miss.append("lines empty")
            elif any(l.get("sim_p") is None for l in pk["lines"]):
                miss.append("sim_p missing")
            else:
                s = sum(l["sim_p"] for l in pk["lines"])
                if not 0.97 <= s <= 1.03:
                    miss.append(f"bracket sim_p sums to {s:.3f}")
        if miss:
            bad.append((f.name, miss))
    return n, bad


def main(a):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd"); ap.add_argument("path", nargs="?")
    ap.add_argument("--st"); ap.add_argument("--kind", default="high"); ap.add_argument("--date"); ap.add_argument("--test", action="store_true")
    ap.add_argument("--out"); ap.add_argument("--type", default="game_package")
    x = ap.parse_args(a)
    out = x.out or (str(WX / "packets" / "test") if x.test else None)
    D = date.fromisoformat(x.date) if x.date else None
    state = load_state()
    if x.cmd == "due":
        r = due(out)
    elif x.cmd == "slate":
        r = [do_slate(D or now_et().date(), "today" if not D or D == now_et().date() else "tomorrow", out, state)]
    elif x.cmd == "market":
        S = stations()["stations"][x.st]
        r = [do_market(x.st, x.kind, D or datetime.now(ZoneInfo(S["tz"])).date(), x.type, out, state)]
    elif x.cmd == "all":                       # every city x kind for a date (dry runs / catch-up)
        r = []
        for st, S in stations()["stations"].items():
            for kind in ("high", "low"):
                if S.get("series_high" if kind == "high" else "series_low"):
                    try:
                        r.append(do_market(st, kind, D or datetime.now(ZoneInfo(S["tz"])).date(), x.type, out, state))
                    except Exception as e:
                        r.append(f"{st} {kind} error {e}")
    elif x.cmd == "autopsy":
        r = do_autopsy(D or now_et().date() - timedelta(days=1), out, state)
    elif x.cmd == "validate":
        n, bad = validate(x.path or out)
        r = [f"{n} packets, {len(bad)} bad"] + [f"  {a}: {b}" for a, b in bad]
    else:
        print(__doc__); return 2
    if not out and x.cmd in ("slate", "market", "autopsy", "all"):
        save_state(state)
    print("\n".join(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
