#!/usr/bin/env python3
r"""wx_live.py - PAPER-ONLY game-day temperature tracker (no orders, no auth, no money).
Every ~5 min per configured city: live settlement-station obs (NWS api.weather.gov METARs, IEM fallback)
-> observed high/low so far in the LST climate day -> empirical nowcast table (how much more the CLI
high rises / low drops after this local hour, given the forecast's excess over the obs so far; trained on
cached METAR+CLI+model history) -> bracket probabilities -> live Kalshi public prices -> flag when
our edge beats fee + margin. Flags -> logs/wx_live_flags.jsonl, results -> logs/wx_live_results.jsonl.
    python wx_live.py once            one pass, prints readout, logs flags
    python wx_live.py run             loop every interval_min (Ctrl+C to stop)
    python wx_live.py grade           grade settled flags
    python wx_live.py report          flag scorecard
    python wx_live.py replay [--st NYC] [--kind high]   replay flag logic on cached candles
Quirks: KNYC only sends hourly METARs (:51), no 5-min. The hourly T-group is 0.1C; the CLI max comes from
higher-res sensor data, so it often lands ~1F above the hourly METAR max. The table learns that bias.
METAR 6-hr max/min groups (1sTTT/2sTTT) are used when present."""
import argparse, json, re, sys, time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import numpy as np, pandas as pd
import wx_backtest as B
from wx_collect import ev_date
from wx_common import KALSHI, UTC, WX, LOGS, DATA, CONFIG, db, get_json, kalshi_fee, local_to_utc, log, lst_day_window_utc, stations

CFG_PATH = CONFIG / "wx_live_config.json"
DEFAULT_CFG = {"cities": ["NYC"], "kinds": ["high"], "interval_min": 5, "margin": 0.05,
               "high_hours": [9, 23], "low_hours": [0, 23], "train_days": 1100, "refit_hours": 12,
               "reflag_minutes": 60, "net_slots": [{"st": "PHX", "kind": "high", "hour": 10}, {"st": "PHX", "kind": "high", "hour": 13}, {"st": "SEA", "kind": "high", "hour": 10}, {"st": "ATL", "kind": "high", "hour": 13}, {"st": "NYC", "kind": "high", "hour": 16}], "net_margin": 0.05, "deliver_inbox": False, "net_cadence_min": None, "use_curve": True, "blend_w": 1.0, "flag_from_hour": 14, "reflag_edge_jump": 0.03, "min_price": 0.02, "max_price": 0.98}
NET_PACKETS, NET_TEST = LOGS / "market" / "wx_net_packets.jsonl", LOGS / "market" / "wx_net_packets_test.jsonl"
FLAGS, RESULTS, STATE = LOGS / "market" / "wx_live_flags.jsonl", LOGS / "autopsy" / "wx_live_results.jsonl", LOGS / "wx_live_state.json"
MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless", "ncep_nbm_conus"]
KS = np.arange(-40, 131)
EXC = (-4, 16)


def cfg():
    if not CFG_PATH.exists():
        CFG_PATH.write_text(json.dumps(DEFAULT_CFG, indent=1))
    return {**DEFAULT_CFG, **json.loads(CFG_PATH.read_text())}


# ------------------------------------------------------------------ hourly forecast curve (Open-Meteo previous-runs, day-1 runs, incl. NBM)
_HR = {}


def hourly(st, S, refresh=False):
    path = WX / "cache" / f"wx_live_hourly_{st}.csv"
    df = pd.read_csv(path, index_col=0, parse_dates=True) if path.exists() else pd.DataFrame()
    if refresh or df.empty:
        start = (date.today() - timedelta(days=3)).isoformat() if len(df) else "2023-06-01"
        d = get_json("https://previous-runs-api.open-meteo.com/v1/forecast", {"latitude": S["lat"], "longitude": S["lon"], "start_date": start,
                     "end_date": (date.today() + timedelta(days=1)).isoformat(), "hourly": "temperature_2m_previous_day1",
                     "models": ",".join(MODELS), "temperature_unit": "fahrenheit", "timezone": "GMT"}, timeout=180)
        h = d["hourly"]
        new = pd.DataFrame({m: h.get(f"temperature_2m_previous_day1_{m}") for m in MODELS}, index=pd.to_datetime(h["time"], utc=True))
        df = pd.concat([df[~df.index.isin(new.index)], new]).sort_index() if len(df) else new
        df.to_csv(path)
    df.index = pd.to_datetime(df.index, utc=True)
    return df.mean(axis=1, skipna=True).dropna()


def rest_ext(hs, tau, w1, kind):
    x = hs[(hs.index >= pd.Timestamp(tau)) & (hs.index < pd.Timestamp(w1))]
    return (float(x.max()) if kind == "high" else float(x.min())) if len(x) else None


# ------------------------------------------------------------------ empirical nowcast table
def hist_rows(st, kind, tz, hours, end=None, days=1100):
    hs = hourly(st, stations()["stations"][st])
    c = db()
    cli = pd.read_sql_query("SELECT date, high, low FROM cli WHERE station=?", c, params=(st,)).dropna()
    fc = pd.read_sql_query("SELECT date, model, tmax, tmin FROM fc_daily WHERE station=? AND lead=1", c, params=(st,))
    obs = pd.read_sql_query("SELECT valid_utc, tmpf FROM obs WHERE station=?", c, params=(st,)).dropna()
    obs["t"] = pd.to_datetime(obs.valid_utc, utc=True)
    obs = obs.sort_values("t").set_index("t").tmpf
    col = "tmax" if kind == "high" else "tmin"
    fcm = fc.groupby("date")[col].mean()
    end = end or date.today()
    rows = []
    for r in cli.itertuples():
        D = date.fromisoformat(r.date)
        if D >= end or D < end - timedelta(days=days) or r.date not in fcm.index:
            continue
        w0, w1 = lst_day_window_utc(D, tz)
        day = obs[(obs.index >= w0) & (obs.index < w1)]
        if len(day) < 18:
            continue
        y = r.high if kind == "high" else r.low
        for h in range(hours[0], hours[1] + 1):
            tau = min(local_to_utc(D, h, tz), w1)
            so = day[day.index < tau]
            if len(so) < 1:
                continue
            ob = round(so.max() if kind == "high" else so.min())
            rows.append((r.date, h, ob, fcm[r.date], rest_ext(hs, tau, w1, kind), y))
    return pd.DataFrame(rows, columns=["date", "h", "ob", "fc", "rest", "y"])


def build_table(df, kind, use_curve=True):
    """Per local hour: linear fit of rise (signed) on forecast excess over obs-so-far (daily), plus,
    with use_curve, the excess of the rest-of-day hourly forecast curve. Empirical residuals for spread."""
    sgn = 1 if kind == "high" else -1
    df = df.copy()
    df["exc"] = np.clip(sgn * (df.fc - df.ob), EXC[0], EXC[1])
    df["exr"] = np.clip(sgn * (df.rest.fillna(df.ob - 30 * sgn) - df.ob), -15, EXC[1])
    df["rise"] = sgn * (df.y - df.ob)
    fits = {}
    for h, g in df.groupby("h"):
        if len(g) < 40:
            continue
        X = np.column_stack([np.ones(len(g)), g.exc] + ([g.exr, np.maximum(g.exr, 0)] if use_curve else []))
        beta = np.linalg.lstsq(X, g.rise.values, rcond=None)[0]
        fits[h] = (beta, g.rise.values - X @ beta)
    return {"sgn": sgn, "fits": fits, "n": len(df), "curve": use_curve}


def dist(T, h, ob, fc, rest=None):
    """P(final integer value) over KS."""
    if h not in T["fits"]:
        h = min(T["fits"], key=lambda x: abs(x - h))
    beta, res = T["fits"][h]
    e = float(np.clip(T["sgn"] * (fc - ob), EXC[0], EXC[1]))
    x = [1.0, e]
    if T["curve"]:
        er = float(np.clip(T["sgn"] * ((rest if rest is not None and not pd.isna(rest) else ob - 30 * T["sgn"]) - ob), -15, EXC[1]))
        x += [er, max(er, 0.0)]
    rise = np.maximum(np.round(float(np.dot(beta, x)) + res), 0)
    vals = ob + T["sgn"] * rise
    out = np.zeros(len(KS))
    np.add.at(out, np.clip(vals - KS[0], 0, len(KS) - 1).astype(int), 1.0)
    return out / out.sum(), len(res)


def blend(p, bid, ask, w):
    mid = (bid + ask) / 2 if 0 < ask <= 1 and bid < ask else None
    return p if mid is None or w >= 1 else w * p + (1 - w) * mid


# ------------------------------------------------------------------ live inputs
def c2f(c):
    return c * 9 / 5 + 32


def metar_temp(raw):
    m = re.search(r"\sT([01])(\d{3})([01])(\d{3})", raw or "")
    if m:
        return c2f((-1 if m.group(1) == "1" else 1) * int(m.group(2)) / 10)
    return None


def metar_6h(raw):
    out = {}
    for tag, key in (("1", "max6"), ("2", "min6")):
        m = re.search(rf"\s{tag}([01])(\d{{3}})(?=\s|$)", (raw or "").split(" RMK ")[-1])
        if m:
            out[key] = c2f((-1 if m.group(1) == "1" else 1) * int(m.group(2)) / 10)
    return out


def live_obs(S, D, now):
    w0, w1 = lst_day_window_utc(D, S["tz"])
    # 2026-10-31 fix (LAX low): fetch 6h before the official day too. A 6-hour max/min group whose window starts
    # before the day is no longer dropped: it counts only when it is beyond every pre-day reading in its window
    # (so the extreme must have happened inside the day). Pre-day readings never count as the day's temps.
    pre_s = w0 - pd.Timedelta(hours=6)
    d = get_json(f"https://api.weather.gov/stations/{S['icao']}/observations",
                 {"start": pre_s.strftime("%Y-%m-%dT%H:%M:%SZ"), "end": min(now, w1).strftime("%Y-%m-%dT%H:%M:%SZ")})
    pts, six, pre, part = [], [], [], []
    T0 = pd.Timestamp(w0)
    for f in d.get("features") or []:
        p = f["properties"]; t = pd.Timestamp(p["timestamp"])
        if t < T0:                                        # pre-day: kept only as evidence for partial 6h groups
            tf0 = metar_temp(p.get("rawMessage"))
            cv0 = (p.get("temperature") or {}).get("value")
            if tf0 is not None:
                pre.append((t, tf0, tf0))
            elif cv0 is not None:
                pre.append((t, c2f(cv0 - 0.5), c2f(cv0 + 0.5)))
            continue
        tf = metar_temp(p.get("rawMessage"))
        hi = lo = tf
        if tf is None and (p.get("temperature") or {}).get("value") is not None:
            cv = p["temperature"]["value"]; tf = c2f(cv)
            if float(cv).is_integer():   # 5-min obs are whole-C rounded: true value in [C-0.5, C+0.5) -> only a bound is certain (fix 2026-10-28)
                hi, lo = c2f(cv - 0.5), c2f(cv + 0.5)
            else:
                hi = lo = tf
        if tf is not None:
            pts.append((t, tf, hi, lo))
        x = metar_6h(p.get("rawMessage"))
        if x and t - pd.Timedelta(hours=6) >= T0 - pd.Timedelta(minutes=10):
            six.append(x)
        elif x:
            part.append((t, x))
    try:  # aviationweather.gov METARs as a third source: api.weather.gov can lag an hour+ (KNYC 2026-10-29: 19:51Z ob missing at 20:20Z) (fix 2026-10-29)
        hrs = int(max(1, min(36, (now - w0).total_seconds() // 3600 + 8)))
        aw = get_json("https://aviationweather.gov/api/data/metar", {"ids": S["icao"], "hours": hrs, "format": "json"})
        seen = {x[0] for x in pts}
        for m in aw if isinstance(aw, list) else []:
            if not m.get("obsTime"):
                continue
            t = pd.Timestamp(int(m["obsTime"]), unit="s", tz="UTC")
            raw = m.get("rawOb") or ""
            if t < T0 and t >= pd.Timestamp(pre_s) and t not in {q[0] for q in pre}:
                tf0 = metar_temp(raw) if metar_temp(raw) is not None else (c2f(float(m["temp"])) if m.get("temp") is not None else None)
                if tf0 is not None:
                    pre.append((t, tf0, tf0))
                continue
            if t < T0 or t > pd.Timestamp(min(now, w1)) or t in seen:
                continue
            tf = metar_temp(raw)
            if tf is None and m.get("temp") is not None:
                tf = c2f(float(m["temp"]))
            if tf is not None:
                pts.append((t, tf, tf, tf))
            x = metar_6h(raw)
            if x and t - pd.Timedelta(hours=6) >= T0 - pd.Timedelta(minutes=10):
                six.append(x)
            elif x:
                part.append((t, x))
    except Exception:
        pass
    try:  # IEM ASOS archive as a second source (NWS API often drops hourly obs)
        from wx_paper import live_obs as iem
        imx, imn = iem(S, D, now)
        if imx is not None:
            pts += [(pd.Timestamp(now), None)] if False else []
            six.append({"max6": imx, "min6": imn})
    except Exception:
        pass
    if not pts:
        return None
    pts.sort(key=lambda x: x[0])
    mx = max(h for _, _, h, _ in pts); mn = min(l for _, _, _, l in pts)
    for x in six:
        mx = max(mx, x.get("max6", -999)); mn = min(mn, x.get("min6", 999))
    part_used = 0
    for t, x in part:                                    # 6h group straddling the day start
        pw = [q for q in pre if t - pd.Timedelta(hours=6) - pd.Timedelta(minutes=10) <= q[0] < T0]
        if not pw:
            continue                                     # pre-day part unknown: can't tell when the extreme happened
        if "min6" in x and x["min6"] < min(q[1] for q in pw) - 0.05:
            mn = min(mn, x["min6"]); part_used += 1
        if "max6" in x and x["max6"] > max(q[2] for q in pw) + 0.05:
            mx = max(mx, x["max6"]); part_used += 1
    return {"part6_used": part_used, "n": len(pts), "last_t": pts[-1][0].isoformat(), "last": round(pts[-1][1], 1), "max": round(mx, 1), "min": round(mn, 1)}


def live_fc(S, D):
    from wx_paper import live_fc as lf
    v = lf(S, D, 1)
    return (float(np.mean([a for a, _ in v.values()])) if v else None, float(np.mean([b for _, b in v.values()])) if v else None, len(v))


def kalshi_markets(series, D):
    out = []
    for ser in series:
        for m in get_json(f"{KALSHI}/markets", {"series_ticker": ser, "status": "open", "limit": 100}).get("markets") or []:
            if ev_date(m["event_ticker"]) == D.isoformat():
                out.append(m)
    return out


def bucket_p(P, m):
    f = m.get("floor_strike"); c = m.get("cap_strike")
    return float(P[B.in_bucket(KS, m.get("strike_type"), f, c)].sum())


def edges(p, bid, ask):
    ey = p - ask - kalshi_fee(ask) if 0 < ask < 1 else None
    en = (1 - p) - (1 - bid) - kalshi_fee(1 - bid) if 0 < bid < 1 else None
    return ey, en


# ------------------------------------------------------------------ live loop
_TABLES = {}


def table(st, kind, S, C):
    k = (st, kind)
    if k not in _TABLES or time.time() - _TABLES[k][1] > C["refit_hours"] * 3600:
        hrs = C["high_hours"] if kind == "high" else C["low_hours"]
        _TABLES[k] = (build_table(hist_rows(st, kind, S["tz"], hrs, days=C["train_days"]), kind, C["use_curve"]), time.time())
    return _TABLES[k][0]


def jl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj) + "\n")


def once(C, quiet=False):
    Sall = stations()["stations"]
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now = datetime.now(UTC)
    lines, nflag = [], 0
    for st in C["cities"]:
        S = Sall[st]; tz = ZoneInfo(S["tz"])
        loc = now.astimezone(tz); D = loc.date(); h = loc.hour
        try:
            ob = live_obs(S, D, now)
            fmx, fmn, nm = live_fc(S, D)
            hs = hourly(st, S, refresh=True)
            w1 = lst_day_window_utc(D, S["tz"])[1]
        except Exception as e:
            lines.append(f"{st}: data error {e}"); continue
        if not ob:
            lines.append(f"{st}: no obs yet"); continue
        lines.append(f"{st} {loc:%a %I:%M %p} | last {ob['last']}F @ {pd.Timestamp(ob['last_t']).tz_convert(tz):%I:%M %p} | hi so far {ob['max']} lo so far {ob['min']} | fc hi {fmx and round(fmx,1)} lo {fmn and round(fmn,1)} ({nm} models)")
        for kind in C["kinds"]:
            hrs = C["high_hours"] if kind == "high" else C["low_hours"]
            series = S.get("series_high" if kind == "high" else "series_low") or []
            fc = fmx if kind == "high" else fmn
            if not series or fc is None or not (hrs[0] <= h <= hrs[1]):
                continue
            T = table(st, kind, S, C)
            obv = round(ob["max"] if kind == "high" else ob["min"])
            rest = rest_ext(hs, now, w1, kind)
            P, nsup = dist(T, h, obv, fc, rest)
            mu = float((P * KS).sum())
            lines.append(f"  {kind.upper()}: proj {mu:.1f}F (obs {obv}, rest-of-day curve {rest and round(rest,1)}, n={nsup}, blend w={C['blend_w']})")
            for m in sorted(kalshi_markets(series, D), key=lambda m: (m.get("floor_strike") or m.get("cap_strike") or 0)):
                p = bucket_p(P, m)
                bid, ask = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 1)
                p = blend(p, bid, ask, C["blend_w"])
                ey, en = edges(p, bid, ask)
                tag = ""
                if h < C["flag_from_hour"]:
                    ey = en = None
                for side, e, px in (("yes", ey, ask), ("no", en, 1 - bid)):
                    if e is None or e <= C["margin"] or not (C["min_price"] <= px <= C["max_price"]):
                        continue
                    key = f"{m['ticker']}|{side}"; prev = state.get(key)
                    if prev and (now.timestamp() - prev["ts"] < C["reflag_minutes"] * 60) and e < prev["edge"] + C["reflag_edge_jump"]:
                        tag += f" *{side}"; continue
                    fid = f"{m['ticker']}|{side}|{now:%Y%m%dT%H%M}"
                    jl(FLAGS, {"id": fid, "logged_utc": now.isoformat(timespec="seconds"), "local": loc.isoformat(timespec="minutes"),
                               "station": st, "kind": kind, "date": D.isoformat(), "hour": h, "ticker": m["ticker"], "side": side,
                               "p_yes": round(p, 4), "bid": bid, "ask": ask, "price": round(px, 4), "edge": round(e, 4),
                               "obs": obv, "fc": round(fc, 1), "proj": round(mu, 2), "table_n": nsup, "paper": True})
                    state[key] = {"ts": now.timestamp(), "edge": e}
                    nflag += 1; tag += f" FLAG {side.upper()} +{e*100:.0f}c"
                lines.append(f"    {m.get('yes_sub_title','?'):>14}  us {p*100:5.1f}%  mkt {bid*100:.0f}/{ask*100:.0f}c{tag}")
    STATE.write_text(json.dumps(state))
    txt = "\n".join(lines)
    if not quiet:
        print(txt, flush=True)
    log(f"live pass: {nflag} new flags", "wx_live")
    return nflag


def slot_stats(st, kind, h):
    p = WX / "diag" / "wx_net_backtest_20261025.csv"
    if not p.exists():
        return None
    d = pd.read_csv(p); d = d[(d.station == st) & (d.kind == kind) & (d.hour == h)]
    return {r.model: {k: (None if pd.isna(getattr(r, k)) else getattr(r, k)) for k in ("days", "miss_f", "kalshi_miss_f", "fav_hit", "kalshi_fav_hit", "n_flags", "c_per_ct", "total")}
            for r in d.itertuples()} | {"window": "last 365d walk-forward, hourly candles, first flag per bracket, after fees"}


def recommend(pk, f, C, sgn):
    """One plain bet call or PASS. Gate: edge >= net_margin after fees, slot earned in backtest (NET c/ct > 0),
    and both the target's 3h trend and the neighbours agree with the direction of the bet."""
    bt = (pk.get("backtest") or {}).get("NET") or {}
    earning = (bt.get("c_per_ct") or 0) > 0
    mk = [b for b in pk["brackets"] if 0 < b["yes_ask"] <= 1 and b["yes_bid"] < b["yes_ask"]]
    mids = [((b["yes_bid"] + b["yes_ask"]) / 2) for b in mk]
    kal_mean = None
    if mk and sum(mids) > 0:
        cen = []
        for b in mk:
            t = b["ticker"].split("-")[-1]
            n = float(t[1:])
            cen.append(n if t[0] == "B" else (n + 1.5 if b is mk[-1] else n - 1.5))
        kal_mean = sum(m * c for m, c in zip(mids, cen)) / sum(mids)
    direction = None if kal_mean is None else ("warmer" if pk["projection"]["mean"] > kal_mean else "cooler")
    want = 1 if direction == "warmer" else -1
    rate, nb_max, nb_now = sgn * f["rate"], sgn * f["nb_max"], sgn * f["nb_now"]
    trend_ok = direction is not None and (rate * want > 0 or (want < 0 and rate <= 0))
    nb_ok = direction is not None and f["nn"] >= 2 and (nb_max * want >= 0) and (nb_now * want >= -0.5)
    best = max(pk["flags"], key=lambda x: x["edge"]) if pk["flags"] else None
    checks = {"edge_ge_margin": bool(best and best["edge"] >= C["net_margin"]), "slot_earning": earning, "trend_agrees": bool(trend_ok), "neighbors_agree": bool(nb_ok),
              "market_mean": None if kal_mean is None else round(kal_mean, 2), "our_mean": pk["projection"]["mean"], "direction": direction}
    if not all(checks[k] for k in ("edge_ge_margin", "slot_earning", "trend_agrees", "neighbors_agree")):
        miss = [k for k in ("edge_ge_margin", "slot_earning", "trend_agrees", "neighbors_agree") if not checks[k]]
        return {"action": "PASS", "why": "failed: " + ", ".join(miss), "checks": checks}
    p_side = best["our_p_yes"] if best["side"] == "yes" else 1 - best["our_p_yes"]
    mx = p_side - C["net_margin"]
    while mx > 0.01 and p_side - mx - kalshi_fee(mx) < C["net_margin"]:
        mx -= 0.01
    return {"action": "BET", "ticker": best["ticker"], "bracket": best["bracket"], "side": best["side"].upper(),
            "price_now": best["price"], "max_price": round(mx, 2), "edge_after_fees": best["edge"], "our_prob": round(p_side, 3),
            "size": "paper only - 1 unit; no real order (Kalshi not tied in)",
            "why": f"we project {pk['projection']['mean']}F vs market ~{checks['market_mean']}F ({direction}); 3h trend {round(rate,1):+}F, neighbours {round(nb_max,1):+}F vs station so far; slot backtest {bt.get('c_per_ct')}c/ct over {bt.get('n_flags')} flags",
            "checks": checks}


def deliver(pk, C, test):
    r"""Mirror Line Bookie basketball send_to_agent: workspace\inbox (kalshi_paths P.inbox / KALSHI_INBOX),
    'line_bookie - weather_<ST>_<kind>_<YYYYMMDD_HHMMSS>.json', written .tmp then renamed. Always keeps a copy in weather\packets\."""
    stamp = datetime.now(ZoneInfo("America/New_York")).strftime("%Y%m%d_%H%M%S")
    # 2026-10-30 nowcast leak fix: paper lane NEVER writes the live chair inbox and never pre-fills a BET.
    # The model's call is kept as paper_call (info only); decision stays None, the chair decides.
    rec = pk.pop("recommendation", None) or {}
    pk["paper_call"] = rec
    pk["id"] = f"lb-weather-{pk.get('station_code')}-{pk.get('market_kind')}-{stamp}"
    pk["decision"] = None
    pk["decision_owner"] = "agent"
    pk["paper"] = True
    for k in ("ticker", "side", "limit_price_cents", "count", "action"):
        pk.pop(k, None)
    name = f"line_bookie - weather_{pk['station_code']}_{pk['market_kind']}_{stamp}.json"
    pdir = WX / "packets" / ("test" if test else "bets"); pdir.mkdir(parents=True, exist_ok=True)
    (pdir / name).write_text(json.dumps(pk, indent=1, default=str), encoding="utf-8")
    sent = None   # deliver_inbox ignored for this lane (hard-locked off)
    return str(pdir / name), sent


def net_pass(C, test=False):
    """Nearby-station network layer, only for configured slots, paper only. Logs a full packet per slot evaluation."""
    import wx_net as N
    Sall = stations()["stations"]
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    now = datetime.now(UTC); out = []
    for sl in C.get("net_slots", []):
        st, kind, hr = sl["st"], sl["kind"], int(sl["hour"])
        S = Sall[st]; tz = ZoneInfo(S["tz"]); loc = now.astimezone(tz); D = loc.date()
        key = f"net|{st}|{kind}|{hr}|{D}"
        if not test and (loc.hour != hr or key in state):
            continue
        try:
            obs, tid, nbs = N.live_obs_frames(st, D)
            fmx, fmn, nm = live_fc(S, D)
            fcv = fmx if kind == "high" else fmn
            from wx_paper import live_fc as lf
            rng = lf(S, D, 1)
            vals = [v[0] if kind == "high" else v[1] for v in rng.values()]
            hs = hourly(st, S, refresh=True)
            f = N.feat(obs, tid, nbs, D, now, kind, fcv, hs, S["tz"], detail=True)
            if not f:
                out.append(f"{st} {kind} {hr}h: not enough obs yet"); continue
            M = N.train_slot(st, kind, hr)
            fr = N.prep(pd.DataFrame([{k: v for k, v in f.items() if k != "_detail"} | {"y": f["ob"]}]))
            pred = float(np.dot(M["beta"], [1.0] + [float(fr[k].iloc[0]) for k in M["feats"]]))
            sgn = 1 if kind == "high" else -1
            P = N.dist(pred, np.array(M["res"]), f["ob"], sgn); mu = float((P * N.KS).sum())
            brackets, flags = [], []
            series = S.get("series_high" if kind == "high" else "series_low") or []
            for m in sorted(kalshi_markets(series, D), key=lambda m: (m.get("floor_strike") or m.get("cap_strike") or 0)):
                pb = float(P[B.in_bucket(N.KS, m.get("strike_type"), m.get("floor_strike"), m.get("cap_strike"))].sum())
                bid, ask = float(m.get("yes_bid_dollars") or 0), float(m.get("yes_ask_dollars") or 1)
                ey, en = edges(pb, bid, ask)
                b = {"ticker": m["ticker"], "bracket": m.get("yes_sub_title"), "yes_bid": bid, "yes_ask": ask, "our_p": round(pb, 4),
                     "edge_yes": None if ey is None else round(ey, 4), "edge_no": None if en is None else round(en, 4)}
                brackets.append(b)
                for side, e, px in (("yes", ey, ask), ("no", en, 1 - bid)):
                    if e is not None and e > C["net_margin"] and C["min_price"] <= px <= C["max_price"]:
                        flags.append({"ticker": m["ticker"], "bracket": m.get("yes_sub_title"), "side": side, "price": round(px, 4), "edge": round(e, 4), "our_p_yes": round(pb, 4)})
            det = f.pop("_detail")
            pk = {"id": f"{key}|{now:%H%M}", "paper": True, "test": test, "logged_utc": now.isoformat(timespec="seconds"), "local": loc.isoformat(timespec="minutes"),
                  "city": S["name"], "station": S["icao"], "kind": kind, "slot_hour": hr, "date": D.isoformat(),
                  "so_far": f["ob"], "forecast": {"mean": None if fcv is None else round(fcv, 1), "min": round(min(vals), 1) if vals else None, "max": round(max(vals), 1) if vals else None,
                  "models": nm, "rest_of_day_curve": det["rest_of_day_curve"]},
                  "now": {"temp": det["target_now"], "at_utc": det["target_at"], "rise_3h": round(det["target_now"] - det["temp_3h_ago"], 1), "dewpt": det["dewpt"],
                          "dew_change_3h": None if det["dewpt"] is None or det["dew_3h_ago"] is None else round(det["dewpt"] - det["dew_3h_ago"], 1),
                          "clouds": det["sky_cover"], "clouds_3h_ago": det["sky_3h_ago"], "wind_dir": det["wind_dir"], "wind_kt": det["wind_kt"], "wind_shift_deg": det["wind_shift_deg"]},
                  "neighbors": det["neighbors"], "network": {"nb_so_far_vs_target": round(sgn * f["nb_max"], 1), "nb_rate_3h": round(sgn * f["nb_rate"], 1), "nb_now_vs_target": round(sgn * f["nb_now"], 1), "n": f["nn"]},
                  "projection": {"mean": round(mu, 2), "pred_rise": round(pred, 2), "p10": int(N.KS[np.searchsorted(P.cumsum(), 0.1)]), "p90": int(N.KS[np.searchsorted(P.cumsum(), 0.9)])},
                  "active_layers": ["obs_so_far", "daily_fc_excess", "hourly_curve", "rise_rate", "dewpoint", "clouds", "wind", "neighbors"],
                  "model": {"trained_rows": M["n"], "trained": M["trained"]}, "margin": C["net_margin"],
                  "brackets": brackets, "flags": flags, "backtest": slot_stats(st, kind, hr)}
            pk["recommendation"] = recommend(pk, f, C, sgn)
            pk = {"from": "line_bookie", "sector": "weather", "kind": "bet_packet", "type": "kalshi_weather_bet", "lane": "queue", "priority": "normal",
                  "from_user": {"username": "@line_bookie", "friendship_tier": "system", "user_id": "line_bookie_weather"},
                  "what": "PAPER weather bet packet (nearby-station nowcast). No order placed.", "made_at": datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds"),
                  "station_code": st} | {k: v for k, v in pk.items() if k != "kind"} | {"market_kind": kind}
            kept, sent = deliver(pk, C, test)
            pk["saved_to"], pk["delivered_to"] = kept, sent
            jl(NET_TEST if test else NET_PACKETS, pk)
            if not test:
                for fl in flags:
                    jl(FLAGS, {"id": f"{fl['ticker']}|{fl['side']}|net|{now:%Y%m%dT%H%M}", "logged_utc": pk["logged_utc"], "local": pk["local"], "station": st, "kind": kind,
                               "date": D.isoformat(), "hour": loc.hour, "ticker": fl["ticker"], "side": fl["side"], "p_yes": fl["our_p_yes"], "price": fl["price"],
                               "edge": fl["edge"], "layer": "net", "packet": pk["id"], "paper": True})
                state[key] = now.timestamp()
            out.append(f"{st} {kind} {hr}h slot: so far {f['ob']} proj {mu:.1f} ({pk['projection']['p10']}-{pk['projection']['p90']}), {len(flags)} flags, call: {pk['paper_call'].get('action')} {pk['paper_call'].get('bracket') or pk['paper_call'].get('why')}" + (" [TEST]" if test else ""))
        except Exception as e:
            out.append(f"{st} {kind} {hr}h: net error {e}")
    STATE.write_text(json.dumps(state))
    if out:
        print("NET LAYER\n  " + "\n  ".join(out), flush=True)


def run(C):
    log("wx_live loop start (paper only)", "wx_live")
    while True:
        try:
            once(C); net_pass(C)
        except Exception as e:
            log(f"pass failed: {e}", "wx_live")
        time.sleep(C["interval_min"] * 60)


def grade(C):
    done = {json.loads(l)["id"] for l in RESULTS.open(encoding="utf-8")} if RESULTS.exists() else set()
    flags = [json.loads(l) for l in FLAGS.open(encoding="utf-8")] if FLAGS.exists() else []
    cache, n = {}, 0
    for f in flags:
        if f["id"] in done:
            continue
        if f["ticker"] not in cache:
            cache[f["ticker"]] = (get_json(f"{KALSHI}/markets/{f['ticker']}").get("market") or {}).get("result")
        res = cache[f["ticker"]]
        if res not in ("yes", "no"):
            continue
        win = (res == f["side"])
        jl(RESULTS, {"id": f["id"], "result": res, "win": win, "pnl": round((1.0 if win else 0.0) - f["price"] - kalshi_fee(f["price"]), 4),
                     "graded_utc": datetime.now(UTC).isoformat(timespec="seconds")})
        n += 1
    print(f"graded {n} new flags")


def report(C):
    if not FLAGS.exists():
        print("no flags yet"); return
    fl = pd.DataFrame([json.loads(l) for l in FLAGS.open(encoding="utf-8")])
    rs = pd.DataFrame([json.loads(l) for l in RESULTS.open(encoding="utf-8")]) if RESULTS.exists() else pd.DataFrame(columns=["id", "win", "pnl"])
    d = fl.merge(rs, on="id", how="left")
    g = d[d.pnl.notna()]
    print(f"flags {len(d)}, graded {len(g)}")
    if len(g):
        print(f"win {g.win.mean()*100:.0f}%  avg pnl/contract {g.pnl.mean()*100:+.1f}c  total {g.pnl.sum():+.2f}")
        print(g.groupby(["station", "kind", "hour"]).agg(n=("id", "size"), win=("win", "mean"), pnl=("pnl", "mean")).round(3))


# ------------------------------------------------------------------ replay on cached hourly candles
def replay(C, st, kind, test_days=365, use_curve=True, w=1.0, from_hour=None, quiet=False):
    S = stations()["stations"][st]; tz = S["tz"]
    hrs = C["high_hours"] if kind == "high" else C["low_hours"]
    cut = date.today() - timedelta(days=test_days)
    T = build_table(hist_rows(st, kind, tz, hrs, end=cut, days=C["train_days"]), kind, use_curve)
    te = hist_rows(st, kind, tz, hrs, end=date.today(), days=test_days)
    if from_hour is not None:
        te = te[te.h >= from_hour]
    c = db()
    mk = B.fix_strikes(pd.read_sql_query("SELECT ticker, event, date, strike_type, floor, cap, result FROM markets WHERE station=? AND kind=? AND date>=?",
                                         c, params=(st, kind, cut.isoformat())))
    mk = mk[mk.result.isin(["yes", "no"])]
    cd = pd.read_sql_query(f"SELECT ticker, end_ts, yes_bid, yes_ask FROM candles WHERE ticker IN ({','.join('?'*len(mk))})", c, params=list(mk.ticker))
    cd = {t: g.sort_values("end_ts") for t, g in cd.groupby("ticker")}
    rows = []
    for r in te.itertuples():
        P, nsup = dist(T, r.h, r.ob, r.fc, r.rest)
        tau = local_to_utc(date.fromisoformat(r.date), r.h, tz).timestamp()
        for m in mk[mk.date == r.date].itertuples():
            g = cd.get(m.ticker)
            if g is None:
                continue
            g = g[(g.end_ts <= tau) & (g.end_ts > tau - 3600)]
            if not len(g):
                continue
            bid, ask = float(g.yes_bid.iloc[-1] or 0), float(g.yes_ask.iloc[-1] or 1)
            p0 = float(P[B.in_bucket(KS, m.strike_type, m.floor, m.cap)].sum())
            for ww in (w if isinstance(w, (list, tuple)) else [w]):
                p = blend(p0, bid, ask, ww)
                ey, en = edges(p, bid, ask)
                for side, e, px in (("yes", ey, ask), ("no", en, 1 - bid)):
                    if e is not None and e > C["margin"] and C["min_price"] <= px <= C["max_price"]:
                        win = m.result == side
                        rows.append((ww, r.date, r.h, m.ticker, side, px, e, win, (1.0 if win else 0.0) - px - kalshi_fee(px)))
    d = pd.DataFrame(rows, columns=["w", "date", "h", "ticker", "side", "px", "edge", "win", "pnl"])
    out = WX / "diag" / f"wx_live_replay_{st}_{kind}.csv"; d.to_csv(out, index=False)
    return d


def summ(x):
    f1 = x.sort_values("h").groupby(["ticker", "side"]).head(1)
    return f"n={len(f1)} days={f1.date.nunique()} hit {f1.win.mean()*100:.0f}% {f1.pnl.mean()*100:+.1f}c/ct total {f1.pnl.sum():+.2f}" if len(f1) else "n=0 (no flags)"


def study(C, st="NYC"):
    """Walk-forward, one change at a time (first flag per bracket/side, hourly candle prices)."""
    print("A baseline (v1: daily fc only, high, all hours):", summ(replay(C, st, "high", use_curve=False)))
    print("B + hourly curve:", summ(replay(C, st, "high", use_curve=True)))
    W = [1.0, 0.75, 0.5, 0.35, 0.25, 0.15, 0.1]
    d = replay(C, st, "high", use_curve=True, w=W)
    mid = sorted(d.date.unique())[len(d.date.unique()) // 2] if len(d) else ""
    print("C market blend, tune on first half, test on second half:")
    best, bv = None, -9
    for ww in W:
        x = d[d.w == ww]; a, b = x[x.date < mid], x[x.date >= mid]
        fa = a.sort_values("h").groupby(["ticker", "side"]).head(1)
        sc = fa.pnl.mean() if len(fa) >= 20 else -9
        if sc > bv: best, bv = ww, sc
        print(f"   w={ww}: tune {summ(a)} | test {summ(b)}")
    print(f"   picked w={best} on tune half -> test half:", summ(d[(d.w == best) & (d.date >= mid)]))
    d2 = replay(C, st, "high", use_curve=True, w=W, from_hour=C["flag_from_hour"])
    print(f"D + flag only from {C['flag_from_hour']}:00 (high only):")
    for ww in W:
        x = d2[d2.w == ww]
        print(f"   w={ww}: all {summ(x)} | 2nd half {summ(x[x.date >= mid])}")
    return best


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("job", choices=["once", "run", "grade", "report", "replay", "study"])
    ap.add_argument("--st", default="NYC"); ap.add_argument("--kind", default="high"); ap.add_argument("--margin", type=float); ap.add_argument("--net-test", action="store_true", help="evaluate every net slot now, log to wx_net_packets_test.jsonl only")
    ap.add_argument("--net-only", action="store_true", help="skip the 24-city pass, only the net slots")
    a = ap.parse_args(); C = cfg()
    if a.margin is not None:
        C["margin"] = a.margin
    {"once": lambda: (None if a.net_only else once(C), net_pass(C, a.net_test)), "run": lambda: run(C), "grade": lambda: grade(C), "report": lambda: report(C),
     "replay": lambda: print(summ(replay(C, a.st, a.kind, use_curve=C["use_curve"], w=C["blend_w"], from_hour=C["flag_from_hour"]))),
     "study": lambda: study(C, a.st)}[a.job]()



