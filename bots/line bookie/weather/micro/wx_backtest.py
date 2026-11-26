#!/usr/bin/env python3
r"""wx_backtest.py - walk-forward backtest of the weather engine vs Kalshi prices vs NWS CLI settlement.
Only information available at each decision time is used:
  forecasts: Open-Meteo previous-runs (lead 2 days for D-1 decisions, lead 1 day for D0 decisions - conservative, no leakage)
             NBM text (NBS) - latest runtime at least 90 min before the decision time
  truth:     NWS CLI (Kalshi expiration_value cross-checked); history only up to the last CLI published before the decision
  market:    last hourly Kalshi candle that closed at/before the decision time (yes bid/ask close)
Layers:
  L0 climatology (prior years, +-15 days)
  L1 raw model mean + fixed sigma (no bias correction)       ~ the old OG bot
  L2 per-station EMOS: mu = a + b*model_mean (+ c*NBM), sigma from model spread, fit by min CRPS on the past 365 days
  L3 L2 + 'tolerance': seasonal bias terms + the station's recent error (last known residual, 7-day mean residual)
  L3o L3 + observed-so-far floor/ceiling (D0 decisions only; running max/min from METARs)
Scores: RPS over Kalshi's 6 strikes, Brier, log loss, ECE; fee-aware PnL (take at ask, post at bid).
    python wx_backtest.py --st NYC [--kind high] [--edge 0.03]
"""
import argparse, json, math, sys
from datetime import date, datetime, timedelta
import numpy as np
import pandas as pd
from wx_common import DIAG, UTC, db, kalshi_fee, local_to_utc, log, lst_day_window_utc, stations

DECISIONS = [("D-1 11am", -1, 11), ("D-1 6pm", -1, 18), ("D0 8am", 0, 8), ("D0 1pm", 0, 13), ("D0 4pm", 0, 16)]
LAYERS = ["L0", "L1", "L2", "L3", "L3o", "L4"]
# optional factor layers (2026-10-25), all = L2 + one factor; off unless --extra / WX_EXTRA_LAYERS=1
#   L2c  + forecast cloud cover & dewpoint (Open-Meteo previous-runs day1, D0 decisions only)
#   L2w  + forecast wind u/v (onshore/sea-breeze, warm/cold advection direction), D0 only
#   L2cw + both
#   L2s  seasonal-regime EMOS: trained on +-45 days of year over the past 3 years instead of the last 365 days
import os
EXTRA = os.environ.get("WX_EXTRA_LAYERS", "0") == "1"
FEAT = {"L2c": ["cloud", "dewpt"], "L2w": ["wu", "wv"], "L2cw": ["cloud", "dewpt", "wu", "wv"]}
MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless", "ncep_nbm_conus"]
SQ2PI = math.sqrt(2 * math.pi)


def ncdf(x):
    from math import erf
    return 0.5 * (1 + np.vectorize(erf)(np.asarray(x) / math.sqrt(2)))


def crps_norm(y, mu, sig):
    z = (y - mu) / sig
    return sig * (z * (2 * ncdf(z) - 1) + 2 * np.exp(-z * z / 2) / SQ2PI - 1 / math.sqrt(math.pi))


# ------------------------------------------------------------------ load
def load(st, kind, obs_src="1min"):
    c = db()
    q = lambda s, p=(): pd.read_sql_query(s, c, params=p)
    cli = q("SELECT date, high, low FROM cli WHERE station=?", (st,))
    cli["y"] = cli[kind]
    cli = cli.dropna(subset=["y"]).set_index("date")["y"]
    mk = q("SELECT * FROM markets WHERE station=? AND kind=? AND result IN ('yes','no')", (st, kind))
    fc = q("SELECT date, model, lead, tmax, tmin FROM fc_daily WHERE station=?", (st,))
    fc["v"] = fc["tmax" if kind == "high" else "tmin"]
    nbs = q("SELECT runtime, ftime, txn FROM nbs WHERE station=?", (st,))
    obs = q("SELECT valid_utc, tmpf FROM obs1 WHERE station=?", (st,)) if obs_src == "1min" else pd.DataFrame()
    OBS_SRC[0] = "1min"
    if len(obs):
        # CLI max/min = extreme of the 5-minute average temperature: round(max 5-min mean) == CLI on 98% of NYC days
        t = pd.to_datetime(obs.valid_utc, utc=True)
        r5 = pd.Series(obs.tmpf.values, index=t).sort_index().rolling("5min", min_periods=4).mean().dropna()
        obs = pd.DataFrame({"valid_utc": r5.index.strftime("%Y-%m-%dT%H:%MZ"), "tmpf": r5.values})
    else:  # fallback: hourly METAR + specials (undercounts the continuous max on ~55% of days)
        obs = q("SELECT valid_utc, tmpf FROM obs WHERE station=?", (st,))
        OBS_SRC[0] = "metar"
    tick = tuple(mk["ticker"]) or ("",)
    cand = pd.concat([q(f"SELECT ticker, end_ts, yes_bid, yes_ask, p_low, p_high FROM candles WHERE ticker IN ({','.join('?'*len(ch))})", ch)
                      for ch in [tick[i:i + 900] for i in range(0, len(tick), 900)]], ignore_index=True)
    c.close()
    return cli, mk, fc, nbs, obs, cand


# ------------------------------------------------------------------ strikes
def fix_strikes(mk):
    """Fill strike fields for markets where Kalshi left strike_type NULL (older listings), from the ticker:
    -B<x> = 'x-0.5 to x+0.5' band; -T<x> = tail: lowest T in the event is 'below x' (less, cap=x), highest is 'above x' (greater, floor=x)."""
    mk = mk.copy()
    mk["code"] = mk.ticker.str.extract(r"-([BT])(-?\d+(?:\.\d+)?)$")[0]
    mk["num"] = mk.ticker.str.extract(r"-[BT](-?\d+(?:\.\d+)?)$")[0].astype(float)
    for ev, g in mk[mk.strike_type.isna()].groupby("event"):
        allg = mk[mk.event == ev]
        ts = allg[allg.code == "T"].num
        for i, r in g.iterrows():
            if r.code == "B":
                mk.loc[i, ["strike_type", "floor", "cap"]] = ["between", r.num - 0.5, r.num + 0.5]
            elif r.code == "T" and len(ts) == 2 and (allg.code == "B").any():
                if r.num == ts.min():
                    mk.loc[i, ["strike_type", "cap"]] = ["less", r.num]
                else:
                    mk.loc[i, ["strike_type", "floor"]] = ["greater", r.num]
    return mk


def in_bucket(k, st_type, floor, cap):
    if st_type == "greater":
        return k > floor
    if st_type == "less":
        return k < cap
    if st_type == "between":
        return (k >= floor) & (k <= cap)
    return np.zeros_like(k, dtype=bool)


def valid_event(ev, y):
    """Buckets must partition the integers (each whole degree in exactly one market) and the settled value
    must land in the market that resolved YES. Events failing this are dropped (old ladder-style listings)."""
    ks = np.arange(-60, 151)
    cover = np.zeros(len(ks), int)
    for m in ev.itertuples():
        if m.strike_type not in ("greater", "less", "between"):
            return False, "null strike"
        cover += in_bucket(ks, m.strike_type, m.floor, m.cap).astype(int)
    if not (cover == 1).all():
        return False, "not a partition"
    if y is None or (isinstance(y, float) and math.isnan(y)):
        return False, "no settled value"
    yes = ev[ev.result == "yes"]
    if len(yes) != 1:
        return False, "yes count"
    m = yes.iloc[0]
    if not in_bucket(np.array([round(y)]), m.strike_type, m.floor, m.cap)[0]:
        return False, "truth not in YES bucket"
    return True, ""


# ------------------------------------------------------------------ features
DROPS = {}
OBS_SRC = ["1min"]


def build_rows(st, kind, cli, mk, fc, nbs, obs, tz):
    fcp = fc.pivot_table(index=["date", "lead"], columns="model", values="v")
    nbs = nbs.copy()
    nbs["rt"] = pd.to_datetime(nbs["runtime"], utc=True)
    nbs["ft"] = pd.to_datetime(nbs["ftime"], utc=True)
    obs = obs.copy()
    obs["t"] = pd.to_datetime(obs["valid_utc"], utc=True)
    obs = obs.sort_values("t")
    cli_dates = pd.to_datetime(pd.Series(cli.index))
    cli_arr = pd.Series(cli.values, index=cli_dates)
    rows = []
    for d_str, g in mk.groupby("date"):
        if d_str is None or d_str not in cli.index:
            continue
        D = date.fromisoformat(d_str)
        ev_vals = g.exp_value.dropna()
        y = float(ev_vals.iloc[0]) if len(ev_vals) else float(cli[d_str])
        ok, why = valid_event(g, y)
        if not ok:
            DROPS[why] = DROPS.get(why, 0) + 1
            continue
        w0, w1 = lst_day_window_utc(D, tz)
        for name, off, hr in DECISIONS:
            tau = local_to_utc(D + timedelta(days=off), hr, tz)
            lead = 2 if off < 0 else 1
            r = {"date": d_str, "dec": name, "tau": tau, "y": y, "lead": lead}
            if (d_str, lead) in fcp.index:
                vals = fcp.loc[(d_str, lead)]
                for m in MODELS:
                    r[m] = vals.get(m, np.nan)
            # NBM: latest runtime <= tau-90min, ftime = max/min period ending for this LST day
            lo, hi = (pd.Timestamp(w1.replace(hour=0), tz=UTC) if False else None), None
            if kind == "high":
                f0 = pd.Timestamp(datetime(D.year, D.month, D.day, tzinfo=UTC) + timedelta(days=1))
                f1 = f0 + pd.Timedelta(hours=6)
            else:
                f0 = pd.Timestamp(datetime(D.year, D.month, D.day, 12, tzinfo=UTC))
                f1 = f0 + pd.Timedelta(hours=6)
            sel = nbs[(nbs.rt <= tau - pd.Timedelta(minutes=90)) & (nbs.ft >= f0) & (nbs.ft <= f1)]
            if len(sel):
                r["nbm_txt"] = float(sel.sort_values(["rt", "ft"]).iloc[-1]["txn"])
            # climatology from CLI strictly before the decision (prior years +-15 days)
            doy = D.timetuple().tm_yday
            past = cli_arr[(cli_arr.index < pd.Timestamp(D.year, 1, 1) - pd.Timedelta(days=0))]
            dd = np.abs(past.index.dayofyear - doy)
            dd = np.minimum(dd, 365 - dd)
            cw = past[dd <= 15]
            if len(cw) >= 30:
                r["clim_mu"], r["clim_sd"] = float(cw.mean()), float(max(cw.std(), 2.0))
            # last CLI known at tau (CLI for day X is out ~ next morning 7am local)
            known = D - timedelta(days=2 if (off < 0 or hr < 8) else 1)
            r["known_last"] = known.isoformat()
            # observed so far in the LST window
            if tau > w0:
                ob = obs[(obs.t >= w0) & (obs.t < min(tau, w1))]
                if len(ob):
                    r["obs_max"], r["obs_min"] = float(ob.tmpf.max()), float(ob.tmpf.min())
            r["doy"] = doy
            rows.append(r)
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ models
def fit_emos(X, y, spread):
    """least squares mean, then sigma = sqrt(s0^2 + s1*spread^2) picked by min CRPS on a small grid."""
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    res = y - X @ beta
    best = (1e9, 2.0, 0.0)
    for s0 in np.linspace(0.8, 6, 27):
        for s1 in (0.0, 0.25, 0.5, 1.0, 1.5):
            sig = np.sqrt(s0 ** 2 + s1 * spread ** 2)
            cr = float(np.mean(crps_norm(res, 0.0, sig)))
            if cr < best[0]:
                best = (cr, s0, s1)
    return beta, best[1], best[2]


def design(df, layer, use_nbm):
    mm = df[MODELS].mean(axis=1, skipna=True)
    cols = [np.ones(len(df)), mm.values]
    if use_nbm:
        cols.append(df["nbm_txt"].values)
    if layer in FEAT:
        cols += [df[c].values for c in FEAT[layer]]
    if layer == "L3":
        cols += [np.sin(2 * np.pi * df.doy / 365.25), np.cos(2 * np.pi * df.doy / 365.25),
                 df["res_last"].fillna(0).values, df["res_7"].fillna(0).values]
    return np.column_stack(cols)


def add_tolerance(df):
    """station 'tolerance': recent forecast error known at decision time (CLI already published), per decision type."""
    raw = df[MODELS].mean(axis=1, skipna=True)
    df["raw_err"] = df["y"] - raw
    df["res_last"], df["res_7"] = np.nan, np.nan
    for dec, g in df.groupby("dec"):
        by = g.set_index("date")["raw_err"].sort_index()
        dates = by.index.values
        for i, r in g.iterrows():
            j = np.searchsorted(dates, r["known_last"], side="right")
            hist = by.iloc[:j].dropna()
            if len(hist):
                df.at[i, "res_last"] = hist.iloc[-1]
            if len(hist) >= 3:
                df.at[i, "res_7"] = hist.iloc[-7:].mean()
    return df


def probs_int(mu, sig, ks):
    """P(T=k) for integer k after rounding the continuous forecast."""
    up = ncdf((ks + 0.5 - mu) / sig)
    dn = ncdf((ks - 0.5 - mu) / sig)
    p = np.clip(up - dn, 1e-6, None)
    return p / p.sum()


def market_prob(p_int, ks, m):
    return float(p_int[in_bucket(ks, m.strike_type, m.floor, m.cap)].sum())


def run(st, kind, edge=0.03, round_floor=None, obs_src="1min"):
    S = stations()["stations"][st]
    tz = S["tz"]
    cli, mk, fc, nbs, obs, cand = load(st, kind, obs_src)
    mk = fix_strikes(mk)
    DROPS.clear()
    if round_floor is None:
        round_floor = 0 if OBS_SRC[0] == "1min" else 1
    if mk.empty:
        log(f"backtest {st} {kind}: no settled markets cached", "backtest")
        return None
    df = build_rows(st, kind, cli, mk, fc, nbs, obs, tz)
    log(f"backtest {st} {kind}: dropped events {DROPS}", "backtest")
    df = add_tolerance(df)
    if EXTRA:
        c = db()
        ff = pd.read_sql_query("SELECT date, lead, cloud, dewpt, wspd, wdir FROM fc_feat WHERE station=?", c, params=(st,))
        c.close()
        ff["wu"] = -ff.wspd * np.sin(np.radians(ff.wdir))
        ff["wv"] = -ff.wspd * np.cos(np.radians(ff.wdir))
        df = df.merge(ff[["date", "lead", "cloud", "dewpt", "wu", "wv"]], on=["date", "lead"], how="left")
        df.loc[df.lead != 1, ["cloud", "dewpt", "wu", "wv"]] = np.nan
    df["mm"] = df[MODELS].mean(axis=1, skipna=True)
    df["spread"] = df[MODELS].std(axis=1, skipna=True).fillna(0)
    cand = cand.sort_values("end_ts")
    cgroups = {t: g for t, g in cand.groupby("ticker")}
    ks = np.arange(-40, 131)
    out, trades = [], []
    df["month"] = df["date"].str[:7]
    for (dec, month), g in df.groupby(["dec", "month"]):
        cutoff = (pd.Timestamp(month + "-01") - pd.Timedelta(days=2)).strftime("%Y-%m-%d")
        tr = df[(df.dec == dec) & (df.date < cutoff) & (df.date >= (pd.Timestamp(cutoff) - pd.Timedelta(days=365)).strftime("%Y-%m-%d"))]
        tr = tr.dropna(subset=["mm"])
        if len(tr) < 60:
            continue
        use_nbm = tr["nbm_txt"].notna().mean() > 0.9
        fits = {}
        raw_sig = float(np.sqrt(np.mean((tr.y - tr.mm) ** 2)))
        for L in ("L2", "L3"):
            t2 = tr.dropna(subset=["nbm_txt"]) if use_nbm else tr
            fits[L] = fit_emos(design(t2, L, use_nbm), t2.y.values, t2.spread.values)
        if EXTRA:
            base = tr.dropna(subset=["nbm_txt"]) if use_nbm else tr
            for L, cols in FEAT.items():
                t3 = base.dropna(subset=cols)
                if len(t3) >= 120:
                    fits[L] = fit_emos(design(t3, L, use_nbm), t3.y.values, t3.spread.values)
            mid = pd.Timestamp(month + "-15").dayofyear
            ts_ = df[(df.dec == dec) & (df.date < cutoff) & (df.date >= (pd.Timestamp(cutoff) - pd.Timedelta(days=1095)).strftime("%Y-%m-%d"))].dropna(subset=["mm"])
            if use_nbm:
                ts_ = ts_.dropna(subset=["nbm_txt"])
            dd = np.abs(ts_.doy - mid); dd = np.minimum(dd, 365 - dd)
            ts_ = ts_[dd <= 45]
            if len(ts_) >= 60:
                fits["L2s"] = fit_emos(design(ts_, "L2", use_nbm), ts_.y.values, ts_.spread.values)
        # L4 nowcast table: remaining rise (high) / drop (low) after the decision, vs the forecast's excess over obs-so-far
        t2 = (tr.dropna(subset=["nbm_txt"]) if use_nbm else tr).copy()
        rise_tab = None
        obs_col = "obs_max" if kind == "high" else "obs_min"
        if obs_col in t2 and t2[obs_col].notna().sum() >= 60:
            t2 = t2.dropna(subset=[obs_col])
            mu2 = design(t2, "L2", use_nbm) @ fits["L2"][0]
            sgn = 1 if kind == "high" else -1
            rise_tab = pd.DataFrame({"exc": np.clip(np.round(sgn * (mu2 - t2[obs_col].values)), -3, 8),
                                     "rise": np.clip(sgn * (t2.y.values - np.round(t2[obs_col].values)), -2, 20)})
        for _, r in g.iterrows():
            if pd.isna(r.mm):
                continue
            ev = mk[mk.date == r.date]
            tau_ts = int(r.tau.timestamp())
            # market quotes at tau
            quotes = []
            for m in ev.itertuples():
                cg = cgroups.get(m.ticker)
                if cg is None:
                    quotes = None; break
                before = cg[cg.end_ts <= tau_ts]
                if before.empty or pd.Timestamp(m.open_time) > r.tau or pd.Timestamp(m.close_time) <= r.tau:
                    quotes = None; break
                last = before.iloc[-1]
                b = 0.0 if pd.isna(last.yes_bid) else float(last.yes_bid)
                a = 1.0 if pd.isna(last.yes_ask) else float(last.yes_ask)
                later = cg[(cg.end_ts > tau_ts)]
                quotes.append((m, b, a, later))
            if not quotes or len(quotes) < 3:
                continue
            nb = r.get("nbm_txt")
            preds = {}
            if not pd.isna(r.get("clim_mu", np.nan)):
                preds["L0"] = (r.clim_mu, r.clim_sd)
            preds["L1"] = (r.mm, raw_sig)
            for L in ("L2", "L3"):
                if use_nbm and pd.isna(nb):
                    continue
                beta, s0, s1 = fits[L]
                x = design(pd.DataFrame([r]), L, use_nbm)[0]
                preds[L] = (float(x @ beta), float(math.sqrt(s0 ** 2 + s1 * r.spread ** 2)))
            if EXTRA and not (use_nbm and pd.isna(nb)):
                for L in list(FEAT) + ["L2s"]:
                    if L not in fits or (L in FEAT and any(pd.isna(r.get(c, np.nan)) for c in FEAT[L])):
                        continue
                    beta, s0, s1 = fits[L]
                    x = design(pd.DataFrame([r]), "L2" if L == "L2s" else L, use_nbm)[0]
                    preds[L] = (float(x @ beta), float(math.sqrt(s0 ** 2 + s1 * r.spread ** 2)))
            if "L3" in preds:
                preds["L3o"] = preds["L3"]
            if "L2" in preds and rise_tab is not None and r.lead == 1 and not pd.isna(r.get(obs_col, np.nan)):
                preds["L4"] = preds["L2"]
            outcome = np.array([1.0 if q[0].result == "yes" else 0.0 for q in quotes])
            mids = np.array([(q[1] + q[2]) / 2 for q in quotes])
            mprob = mids / mids.sum() if mids.sum() > 0 else mids
            order = np.argsort([(-1e9 if q[0].strike_type == "less" else (q[0].floor if q[0].floor is not None else 0)) for q in quotes])
            for L, (mu, sig) in preds.items():
                p = probs_int(mu, max(sig, 0.6), ks)
                if L == "L3o" and r.lead == 1 and not pd.isna(r.get("obs_max", np.nan)):
                    # 5-min-mean ASOS max/min (1-min source): CLI equals round(max) on ~98% of days -> floor=round(max);
                    # METAR fallback undercounts -> floor = round(max)-1.
                    # mass below the floor cut to a 1% leak (not 0) for sensor glitches
                    cut = (ks < round(r.obs_max) - round_floor) if kind == "high" else (ks > round(r.obs_min) + round_floor)
                    if p[~cut].sum() > 0:
                        p = np.where(cut, p * 0.01, p)
                    p = p / p.sum()
                if L == "L4":
                    sgn = 1 if kind == "high" else -1
                    ob = round(r[obs_col])
                    exc = float(np.clip(round(sgn * (mu - r[obs_col])), -3, 8))
                    sub = rise_tab[(rise_tab.exc - exc).abs() <= 1]
                    if len(sub) < 25:
                        sub = rise_tab
                    rs = np.arange(-2, 21)
                    cnt = np.array([(sub.rise == x).sum() for x in rs], float) + 0.2
                    p = np.full(len(ks), 1e-6)
                    for x, cc in zip(rs, cnt):
                        k = ob + sgn * x
                        if ks[0] <= k <= ks[-1]:
                            p[k - ks[0]] += cc
                    p = p / p.sum()
                pv = np.clip(np.array([market_prob(p, ks, q[0]) for q in quotes]), 1e-4, 1 - 1e-4)
                o, pm = outcome[order], pv[order]
                mo = mprob[order]
                rps = lambda v: float(np.sum((np.cumsum(v) - np.cumsum(o)) ** 2) / (len(o) - 1))
                out.append({"date": r.date, "dec": dec, "layer": L, "rps": rps(pm), "rps_mkt": rps(mo),
                            "brier": float(np.mean((pv - outcome) ** 2)), "brier_mkt": float(np.mean((mprob - outcome) ** 2)),
                            "ll": float(-np.log(max(pv[outcome == 1].sum(), 1e-3))) if outcome.sum() else np.nan,
                            "ll_mkt": float(-np.log(max(mprob[outcome == 1].sum(), 1e-3))) if outcome.sum() else np.nan,
                            "mu": mu, "sig": sig, "y": r.y, "probs": json.dumps([round(x, 4) for x in pv]),
                            "mkt": json.dumps([round(x, 3) for x in mids]), "tickers": json.dumps([q[0].ticker for q in quotes])})
                for (m, b, a, later), pp, oc in zip(quotes, pv, outcome):
                    # take
                    ev_y = pp - a - kalshi_fee(a)
                    ev_n = (1 - pp) - (1 - b) - kalshi_fee(1 - b)
                    if max(ev_y, ev_n) > edge and 0.02 <= a <= 0.98 and 0.02 <= b <= 0.98:
                        if ev_y >= ev_n:
                            pnl = oc - a - kalshi_fee(a)
                        else:
                            pnl = (1 - oc) - (1 - b) - kalshi_fee(1 - b)
                        trades.append({"date": r.date, "dec": dec, "layer": L, "mode": "take", "side": "yes" if ev_y >= ev_n else "no",
                                       "ticker": m.ticker, "p": pp, "price": a if ev_y >= ev_n else 1 - b, "pnl": pnl})
                    # post: rest at the bid (yes) / at 1-ask (no); filled only if the price later trades through
                    if 0.02 <= b and a <= 0.98:
                        py, pn = b, 1 - a
                        evpy = pp - py - kalshi_fee(py, 0.0175)
                        evpn = (1 - pp) - pn - kalshi_fee(pn, 0.0175)
                        if max(evpy, evpn) > edge and len(later):
                            if evpy >= evpn and (later.p_low.dropna() <= py - 0.01).any():
                                trades.append({"date": r.date, "dec": dec, "layer": L, "mode": "post", "side": "yes", "ticker": m.ticker,
                                               "p": pp, "price": py, "pnl": oc - py - kalshi_fee(py, 0.0175)})
                            elif evpn > evpy and (later.p_high.dropna() >= a + 0.01).any():
                                trades.append({"date": r.date, "dec": dec, "layer": L, "mode": "post", "side": "no", "ticker": m.ticker,
                                               "p": pp, "price": pn, "pnl": (1 - oc) - pn - kalshi_fee(pn, 0.0175)})
    res, trd = pd.DataFrame(out), pd.DataFrame(trades)
    return df, res, trd


def ece(res):
    p, o = [], []
    for r in res.itertuples():
        pv = json.loads(r.probs)
        p += pv
    return None


def boot_ci(x, n=2000, seed=7):
    if len(x) < 10:
        return (np.nan, np.nan)
    rng = np.random.default_rng(seed)
    m = [np.mean(rng.choice(x, len(x))) for _ in range(n)]
    return (float(np.percentile(m, 2.5)), float(np.percentile(m, 97.5)))


def report(st, kind, df, res, trd, mk):
    lines = [f"# Weather backtest {st} {kind} - {datetime.now():%Y-%m-%d %H:%M}",
             f"events with truth: {df.date.nunique()}  |  scored events (quotes + history): {res.date.nunique() if len(res) else 0}"
             f"  |  range {res.date.min() if len(res) else '-'} .. {res.date.max() if len(res) else '-'}", "",
             "RPS lower is better. dRPS = model - market (negative = we beat the market). CI = bootstrap 95% on per-event dRPS.", "",
             "| decision | layer | n | RPS | mkt RPS | dRPS | dRPS 95% CI | Brier | mkt Brier | logloss | mkt LL |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    summ = []
    for (dec, L), g in res.groupby(["dec", "layer"]):
        d = (g.rps - g.rps_mkt).values
        lo, hi = boot_ci(d)
        summ.append((dec, L, len(g), g.rps.mean(), g.rps_mkt.mean(), d.mean(), lo, hi, g.brier.mean(), g.brier_mkt.mean(), g.ll.mean(), g.ll_mkt.mean()))
    order = {n: i for i, (n, _, _) in enumerate(DECISIONS)}
    for s in sorted(summ, key=lambda s: (order[s[0]], s[1])):
        lines.append("| " + " | ".join([s[0], s[1], str(s[2])] + [f"{v:.4f}" for v in s[3:6]] + [f"[{s[6]:+.4f}, {s[7]:+.4f}]"] + [f"{v:.4f}" for v in s[8:]]) + " |")
    lines += ["", f"## Fee-aware PnL per contract (1 contract per signal, edge > threshold after fees)", "",
              "| decision | layer | mode | trades | win% | mean pnl/contract | 95% CI | total $ |", "|---|---|---|---|---|---|---|---|"]
    if len(trd):
        for (dec, L, mode), g in trd.groupby(["dec", "layer", "mode"]):
            lo, hi = boot_ci(g.pnl.values)
            lines.append(f"| {dec} | {L} | {mode} | {len(g)} | {100*(g.pnl>0).mean():.0f}% | {g.pnl.mean():+.4f} | [{lo:+.4f}, {hi:+.4f}] | {g.pnl.sum():+.2f} |")
    # calibration (ECE, 10 bins) on per-strike probabilities
    lines += ["", "## Calibration (ECE over per-strike probabilities, 10 bins)", "", "| decision | layer | ECE model | ECE market |", "|---|---|---|---|"]
    for (dec, L), g in res.groupby(["dec", "layer"]):
        P, M, O = [], [], []
        for r in g.itertuples():
            pv, mv, tk = json.loads(r.probs), json.loads(r.mkt), json.loads(r.tickers)
            res_map = dict(zip(mk.ticker, mk.result))
            oc = [1.0 if res_map.get(t) == "yes" else 0.0 for t in tk]
            P += pv; M += mv; O += oc
        P, M, O = map(np.array, (P, M, O))
        def _e(pp):
            b = np.minimum((pp * 10).astype(int), 9)
            return float(sum(abs(pp[b == i].mean() - O[b == i].mean()) * (b == i).mean() for i in range(10) if (b == i).any()))
        lines.append(f"| {dec} | {L} | {_e(P):.4f} | {_e(M):.4f} |")
    return "\n".join(lines), summ


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--st", default="NYC")
    ap.add_argument("--kind", default="both")
    ap.add_argument("--edge", type=float, default=0.03)
    ap.add_argument("--extra", action="store_true", help="add factor layers L2c/L2w/L2cw/L2s")
    ap.add_argument("--tag", default="", help="suffix for output files")
    a = ap.parse_args()
    global EXTRA
    EXTRA = EXTRA or a.extra
    out_md = []
    for st in a.st.split(","):
        for kind in (["high", "low"] if a.kind == "both" else [a.kind]):
            r = run(st, kind, a.edge)
            if not r:
                continue
            df, res, trd = r
            if res.empty:
                log(f"backtest {st} {kind}: nothing scored", "backtest"); continue
            _, mk, *_ = load(st, kind)
            md, _ = report(st, kind, df, res, trd, mk)
            out_md.append(md)
            base = DIAG / f"backtest_{st}_{kind}{a.tag}"
            res.to_csv(str(base) + "_events.csv", index=False)
            trd.to_csv(str(base) + "_trades.csv", index=False)
            (DIAG / f"backtest_{st}_{kind}{a.tag}.md").write_text(md, encoding="utf-8")
            log(f"backtest {st} {kind}: {res.date.nunique()} events scored -> {base}.md", "backtest")
            print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
