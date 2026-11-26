#!/usr/bin/env python3
r"""wx_paper.py - PAPER log only. No orders, no Kalshi auth: public market data + public weather data.
At each decision time (D-1 11am, D-1 6pm, D0 8am, D0 1pm, D0 4pm station-local) for every station/kind:
  sim probabilities per strike (L1, L2, L3, L3o, L4; fits trained on the cached past 365 days),
  live Kalshi orderbook (best yes bid/ask, size at best, size within 2c), EV after fees for take/post both sides,
  signal flags (EV > edge). Graded after settlement: result, whether a post would plausibly have filled
  (later trades through our price), PnL per contract.
    python wx_paper.py log [--force] [--st NYC] [--dec "D0 4pm"]   log decisions due in the last 60 min (or --force: now)
    python wx_paper.py grade                                           grade settled rows
    python wx_paper.py report                                          summary
Live obs use METARs (1-min ASOS is not real-time) and the models are trained on METAR obs to match."""
import argparse, json, math, sys, time
from datetime import date, datetime, timedelta, timezone
import numpy as np, pandas as pd
import wx_backtest as B
from wx_collect import lst_agg, FC_MODELS
from wx_common import KALSHI, UTC, db, get_json, get_text, kalshi_fee, local_to_utc, log, lst_day_window_utc, lst_offset_hours, stations

EDGE = 0.03
WINDOW_MIN = 60


def init(c):
    c.execute("""CREATE TABLE IF NOT EXISTS paper(id INTEGER PRIMARY KEY, logged_utc TEXT, station TEXT, kind TEXT, date TEXT, dec TEXT,
        layer TEXT, ticker TEXT, p REAL, mu REAL, sig REAL, bid REAL, ask REAL, bid_sz REAL, ask_sz REAL, bid_sz2 REAL, ask_sz2 REAL,
        ev_take_yes REAL, ev_take_no REAL, ev_post_yes REAL, ev_post_no REAL, signal TEXT,
        result TEXT, post_filled INT, pnl_take REAL, pnl_post REAL, graded_utc TEXT)""")
    c.execute("CREATE TABLE IF NOT EXISTS paper_done(key TEXT PRIMARY KEY, at TEXT)")
    c.commit()


# ------------------------------------------------------------------ live features
def live_fc(S, D, lead):
    off = lst_offset_hours(S["tz"])
    d = get_json("https://previous-runs-api.open-meteo.com/v1/forecast", {
        "latitude": S["lat"], "longitude": S["lon"], "start_date": D.isoformat(), "end_date": (D + timedelta(days=1)).isoformat(),
        "hourly": f"temperature_2m_previous_day{lead}", "models": ",".join(FC_MODELS), "temperature_unit": "fahrenheit", "timezone": "GMT"})
    h = d.get("hourly") or {}
    out = {}
    for m in FC_MODELS:
        vals = h.get(f"temperature_2m_previous_day{lead}_{m}")
        if vals:
            a = lst_agg(h["time"], vals, off).get(D.isoformat())
            if a and a[2] >= 20:
                out[m] = (a[0], a[1])
    return out


def live_nbs(S, tau, D, kind):
    txt = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py", {
        "station": S["icao"], "model": "NBS", "sts": (tau - timedelta(hours=36)).strftime("%Y-%m-%dT%H:%MZ"),
        "ets": tau.strftime("%Y-%m-%dT%H:%MZ"), "format": "csv"})
    df = pd.read_csv(pd.io.common.StringIO(txt)) if txt.strip() else pd.DataFrame()
    if df.empty or "txn" not in df:
        return None
    df["rt"] = pd.to_datetime(df.runtime, utc=True); df["ft"] = pd.to_datetime(df.ftime, utc=True)
    f0 = pd.Timestamp(datetime(D.year, D.month, D.day, tzinfo=UTC) + timedelta(days=1)) if kind == "high" else pd.Timestamp(datetime(D.year, D.month, D.day, 12, tzinfo=UTC))
    sel = df[(df.rt <= pd.Timestamp(tau) - pd.Timedelta(minutes=90)) & (df.ft >= f0) & (df.ft <= f0 + pd.Timedelta(hours=6))].dropna(subset=["txn"])
    return float(sel.sort_values(["rt", "ft"]).iloc[-1].txn) if len(sel) else None


def live_obs(S, D, tau):
    w0, w1 = lst_day_window_utc(D, S["tz"])
    if tau <= w0:
        return None, None
    txt = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py", {
        "station": S["asos_iem"], "data": "tmpf", "tz": "Etc/UTC", "format": "onlycomma", "report_type": ["3", "4"],
        "year1": w0.year, "month1": w0.month, "day1": w0.day, "year2": (w1 + timedelta(days=1)).year,
        "month2": (w1 + timedelta(days=1)).month, "day2": (w1 + timedelta(days=1)).day})
    o = pd.read_csv(pd.io.common.StringIO(txt))
    o = o[pd.to_numeric(o.tmpf, errors="coerce").notna()]
    o["t"] = pd.to_datetime(o.valid, utc=True)
    o = o[(o.t >= w0) & (o.t < min(tau, w1))]
    return (float(o.tmpf.astype(float).max()), float(o.tmpf.astype(float).min())) if len(o) else (None, None)


def orderbook(t):
    ob = get_json(f"{KALSHI}/markets/{t}/orderbook").get("orderbook_fp") or {}
    yes = [(float(p), float(s)) for p, s in ob.get("yes_dollars") or []]
    no = [(float(p), float(s)) for p, s in ob.get("no_dollars") or []]
    bid = max(yes)[0] if yes else 0.0
    bid_sz = sum(s for p, s in yes if p == bid)
    nb = max(no)[0] if no else 0.0
    ask = round(1 - nb, 4) if no else 1.0
    ask_sz = sum(s for p, s in no if p == nb)
    return bid, ask, bid_sz, ask_sz, sum(s for p, s in yes if p >= bid - 0.02), sum(s for p, s in no if p >= nb - 0.02)


# ------------------------------------------------------------------ fit on the cached past
def fit(st, kind, dec, tz):
    cli, mk, fc, nbs, obs, cand = B.load(st, kind, obs_src="metar")
    mk = B.fix_strikes(mk)
    df = B.build_rows(st, kind, cli, mk, fc, nbs, obs, tz)
    df = B.add_tolerance(df)
    df["mm"] = df[B.MODELS].mean(axis=1, skipna=True)
    df["spread"] = df[B.MODELS].std(axis=1, skipna=True).fillna(0)
    cut = (date.today() - timedelta(days=365)).isoformat()
    tr = df[(df.dec == dec) & (df.date >= cut)].dropna(subset=["mm"])
    if len(tr) < 60:
        return None
    use_nbm = tr["nbm_txt"].notna().mean() > 0.9
    t2 = tr.dropna(subset=["nbm_txt"]) if use_nbm else tr
    F = {"use_nbm": use_nbm, "raw_sig": float(np.sqrt(np.mean((tr.y - tr.mm) ** 2))), "hist": df[df.dec == dec][["date", "raw_err"]]}
    for L in ("L2", "L3"):
        F[L] = B.fit_emos(B.design(t2, L, use_nbm), t2.y.values, t2.spread.values)
    oc = "obs_max" if kind == "high" else "obs_min"
    F["rise"] = None
    if oc in t2 and t2[oc].notna().sum() >= 60:
        t3 = t2.dropna(subset=[oc])
        mu2 = B.design(t3, "L2", use_nbm) @ F["L2"][0]
        sg = 1 if kind == "high" else -1
        F["rise"] = pd.DataFrame({"exc": np.clip(np.round(sg * (mu2 - t3[oc].values)), -3, 8),
                                  "rise": np.clip(sg * (t3.y.values - np.round(t3[oc].values)), -2, 20)})
    return F


def predict(F, r, kind, ks):
    out = {"L1": (r["mm"], F["raw_sig"])}
    for L in ("L2", "L3"):
        if F["use_nbm"] and r.get("nbm_txt") is None:
            continue
        beta, s0, s1 = F[L]
        x = B.design(pd.DataFrame([r]), L, F["use_nbm"])[0]
        out[L] = (float(x @ beta), math.sqrt(s0 ** 2 + s1 * r["spread"] ** 2))
    P = {L: B.probs_int(mu, max(sig, 0.6), ks) for L, (mu, sig) in out.items()}
    oc = "obs_max" if kind == "high" else "obs_min"
    if "L3" in P and r.get(oc) is not None and r["lead"] == 1:
        p = P["L3"].copy()
        cut = (ks < round(r[oc]) - 1) if kind == "high" else (ks > round(r[oc]) + 1)
        p = np.where(cut, p * 0.01, p); P["L3o"] = p / p.sum(); out["L3o"] = out["L3"]
        if "L2" in out and F["rise"] is not None:
            sg = 1 if kind == "high" else -1
            exc = float(np.clip(round(sg * (out["L2"][0] - r[oc])), -3, 8))
            sub = F["rise"][(F["rise"].exc - exc).abs() <= 1]
            sub = sub if len(sub) >= 25 else F["rise"]
            p = np.full(len(ks), 1e-6)
            for x in range(-2, 21):
                k = round(r[oc]) + sg * x
                if ks[0] <= k <= ks[-1]:
                    p[k - ks[0]] += (sub.rise == x).sum() + 0.2
            P["L4"] = p / p.sum(); out["L4"] = out["L2"]
    return out, P


def due(S, now, force, only_dec):
    """(dec, D, tau) pairs whose decision time is within the last WINDOW_MIN minutes (or now if forced)."""
    res = []
    for name, off, hr in B.DECISIONS:
        if only_dec and name != only_dec:
            continue
        for D in (date.today() - timedelta(days=1), date.today(), date.today() + timedelta(days=1)):
            tau = local_to_utc(D + timedelta(days=off), hr, S["tz"])
            if (force and abs((tau - now).total_seconds()) < 12 * 3600 and tau <= now) or (0 <= (now - tau).total_seconds() <= WINDOW_MIN * 60):
                res.append((name, D, tau))
    if force:  # one per decision: the most recent
        best = {}
        for x in res:
            if x[0] not in best or x[2] > best[x[0]][2]:
                best[x[0]] = x
        res = list(best.values())
    return res


def do_log(args):
    c = db(); init(c)
    Sall = stations()["stations"]
    now = datetime.now(UTC)
    ks = np.arange(-40, 131)
    want = [x.strip().upper() for x in (args.st or "").split(",") if x.strip()]
    n = 0
    for st, S in Sall.items():
        if want and st not in want:
            continue
        for kind in ("high", "low"):
            series = (S.get("series_high") if kind == "high" else S.get("series_low")) or []
            for dec, D, tau in due(S, now, args.force, args.dec):
                key = f"{st}|{kind}|{D}|{dec}"
                if not args.force and c.execute("SELECT 1 FROM paper_done WHERE key=?", (key,)).fetchone():
                    continue
                try:
                    from wx_collect import ev_date
                    mk = []
                    if True:
                        for ser in series:
                            mk += [m for m in get_json(f"{KALSHI}/markets", {"series_ticker": ser, "status": "open", "limit": 100}).get("markets") or []
                                   if ev_date(m["event_ticker"]) == D.isoformat()]
                    if not mk:
                        continue
                    mdf = B.fix_strikes(pd.DataFrame([{"ticker": m["ticker"], "event": m["event_ticker"], "strike_type": m.get("strike_type"),
                                                       "floor": m.get("floor_strike"), "cap": m.get("cap_strike")} for m in mk]))
                    F = fit(st, kind, dec, S["tz"])
                    if F is None:
                        continue
                    lead = 2 if dec.startswith("D-1") else 1
                    fcv = live_fc(S, D, lead)
                    r = {m: (fcv[m][0] if kind == "high" else fcv[m][1]) if m in fcv else np.nan for m in B.MODELS}
                    vals = [v for v in r.values() if not pd.isna(v)]
                    if not vals:
                        continue
                    r["mm"], r["spread"], r["lead"] = float(np.mean(vals)), float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0, lead
                    r["nbm_txt"] = live_nbs(S, tau, D, kind)
                    r["doy"] = D.timetuple().tm_yday
                    known = (D - timedelta(days=2 if (dec.startswith("D-1") or "8am" in dec) else 1)).isoformat()
                    h = F["hist"][F["hist"].date <= known].sort_values("date").raw_err.dropna()
                    r["res_last"] = h.iloc[-1] if len(h) else 0.0
                    r["res_7"] = h.iloc[-7:].mean() if len(h) >= 3 else 0.0
                    mx, mn = live_obs(S, D, tau) if lead == 1 else (None, None)
                    r["obs_max"], r["obs_min"] = mx, mn
                    out, P = predict(F, r, kind, ks)
                    rows = []
                    for m in mdf.itertuples():
                        bid, ask, bsz, asz, bsz2, asz2 = orderbook(m.ticker)
                        for L, p in P.items():
                            pp = float(p[B.in_bucket(ks, m.strike_type, m.floor, m.cap)].sum())
                            ety = pp - ask - kalshi_fee(ask) if ask < 1 else None
                            etn = (1 - pp) - (1 - bid) - kalshi_fee(1 - bid) if bid > 0 else None
                            epy = pp - bid - kalshi_fee(bid, 0.0175) if bid > 0 else None
                            epn = (1 - pp) - (1 - ask) - kalshi_fee(1 - ask, 0.0175) if ask < 1 else None
                            sig = [nm for nm, v in (("take_yes", ety), ("take_no", etn), ("post_yes", epy), ("post_no", epn)) if v is not None and v > EDGE]
                            rows.append((now.isoformat(timespec="seconds"), st, kind, D.isoformat(), dec, L, m.ticker, pp, out[L][0], out[L][1],
                                         bid, ask, bsz, asz, bsz2, asz2, ety, etn, epy, epn, ",".join(sig)))
                    c.executemany("""INSERT INTO paper(logged_utc,station,kind,date,dec,layer,ticker,p,mu,sig,bid,ask,bid_sz,ask_sz,bid_sz2,ask_sz2,
                                     ev_take_yes,ev_take_no,ev_post_yes,ev_post_no,signal) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
                    c.execute("INSERT OR REPLACE INTO paper_done VALUES(?,?)", (key, now.isoformat()))
                    c.commit()
                    n += len(rows)
                    log(f"paper {key}: {len(mdf)} strikes x {len(P)} layers, signals={sum(1 for x in rows if x[-1])}", "paper")
                except Exception as e:
                    msg = "skipped: no forecast history for this station in the local DB yet" if "are in the [columns]" in str(e) else f"failed: {e}"
                    log(f"paper {key} {msg}", "paper")
    return n


def do_grade(args):
    c = db(); init(c)
    rows = pd.read_sql_query("SELECT * FROM paper WHERE graded_utc IS NULL", c)
    for t, g in rows.groupby("ticker"):
        m = get_json(f"{KALSHI}/markets/{t}").get("market") or {}
        if m.get("result") not in ("yes", "no"):
            continue
        oc = 1.0 if m["result"] == "yes" else 0.0
        trades, cur = [], ""
        t0 = int(pd.Timestamp(g.logged_utc.min()).timestamp())
        for _ in range(20):
            d = get_json(f"{KALSHI}/markets/trades", {"ticker": t, "min_ts": t0, "limit": 1000, **({"cursor": cur} if cur else {})})
            trades += d.get("trades") or []
            cur = d.get("cursor")
            if not cur:
                break
        tr = pd.DataFrame(trades)
        if len(tr):
            tr["ts"] = pd.to_datetime(tr.created_time, utc=True)
            tr["yp"] = tr.yes_price_dollars.astype(float)
        for r in g.itertuples():
            lt = pd.Timestamp(r.logged_utc)
            after = tr[tr.ts > lt] if len(tr) else tr
            pt = pp = None
            sig = (r.signal or "").split(",")
            if "take_yes" in sig: pt = oc - r.ask - kalshi_fee(r.ask)
            elif "take_no" in sig: pt = (1 - oc) - (1 - r.bid) - kalshi_fee(1 - r.bid)
            filled = None
            if "post_yes" in sig:
                filled = int(len(after) > 0 and (after.yp < r.bid).any())
                pp = (oc - r.bid - kalshi_fee(r.bid, 0.0175)) if filled else 0.0
            elif "post_no" in sig:
                filled = int(len(after) > 0 and (after.yp > r.ask).any())
                pp = ((1 - oc) - (1 - r.ask) - kalshi_fee(1 - r.ask, 0.0175)) if filled else 0.0
            c.execute("UPDATE paper SET result=?, post_filled=?, pnl_take=?, pnl_post=?, graded_utc=? WHERE id=?",
                      (m["result"], filled, pt, pp, datetime.now(UTC).isoformat(timespec="seconds"), r.id))
        c.commit()
    log(f"paper grade: {c.execute('SELECT count(*) FROM paper WHERE graded_utc IS NOT NULL').fetchone()[0]} graded rows", "paper")


def do_report(args):
    c = db(); init(c)
    d = pd.read_sql_query("SELECT * FROM paper", c)
    print(f"rows {len(d)}, decisions {d[['station','kind','date','dec']].drop_duplicates().shape[0]}, graded {d.graded_utc.notna().sum()}")
    g = d[d.graded_utc.notna() & (d.signal.fillna("") != "")]
    if len(g):
        print(g.groupby(["dec", "layer"]).agg(n=("id", "size"), take=("pnl_take", "mean"), post=("pnl_post", "mean"), fill=("post_filled", "mean")).round(3))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("job"); ap.add_argument("--force", action="store_true"); ap.add_argument("--st"); ap.add_argument("--dec")
    a = ap.parse_args()
    {"log": do_log, "grade": do_grade, "report": do_report}[a.job](a)
