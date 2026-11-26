#!/usr/bin/env python3
r"""wx_net.py - nearby-station network nowcast layer. PAPER/backtest only, free IEM data, no keys.
For each Kalshi station: ASOS/AWOS neighbours within RADIUS km (IEM network metadata), hourly obs archive
(temp, dewpoint, sky, wind). Game-day features at 10am/1pm/4pm local: target max/min so far, forecast excess
(daily + rest-of-day hourly curve), target 3h temp rise rate, dewpoint change, cloud cover now and 3h change
(cloud breaks), wind shift; network: neighbours' max/min-so-far vs target, neighbours' 3h rate, neighbours now vs target.
Walk-forward monthly refit; BASE (no obs trends/network) vs NET; vs Kalshi hourly candles after fees.
    python wx_net.py neighbors                  build data\neighbors.json
    python wx_net.py fetch [--st NYC,BOS]       download obs to cache\net\
    python wx_net.py backtest [--st NYC] [--margin 0.05]
Not used: Synoptic/MesoWest (needs an API token), Weather Underground/CWOP (no free legal bulk history)."""
import argparse, json, math, time
from datetime import date, datetime, timedelta
from io import StringIO
import numpy as np, pandas as pd
import wx_backtest as B
from wx_common import CACHE, DATA, DIAG, db, get_json, get_text, kalshi_fee, local_to_utc, lst_day_window_utc, stations

NET = CACHE / "net"; NET.mkdir(exist_ok=True)
NB_PATH = DATA / "neighbors.json"
RADIUS, MAXNB = 70.0, 6
STATES = {"NYC": ["NY", "NJ", "CT"], "ATL": ["GA"], "SDF": ["KY", "IN"], "SFO": ["CA"], "SAN": ["CA"], "DEN": ["CO"], "PHX": ["AZ"],
          "BOS": ["MA", "NH", "RI"], "SEA": ["WA"], "HOU": ["TX"], "MSY": ["LA", "MS"], "AUS": ["TX"], "DFW": ["TX"], "SAT": ["TX"],
          "LAX": ["CA"], "LAS": ["NV"], "MDW": ["IL", "IN"], "MIA": ["FL"], "MSP": ["MN", "WI"], "OKC": ["OK"], "PHL": ["PA", "NJ", "DE"],
          "DCA": ["VA", "MD", "DC"], "EWR": ["NJ", "NY"], "TTN": ["NJ", "PA"]}
WAVE = [("NYC", "high"), ("ATL", "high"), ("SDF", "high"), ("SFO", "high"), ("SAN", "high"), ("DEN", "high"), ("PHX", "high"),
        ("BOS", "high"), ("SEA", "high"), ("HOU", "low"), ("MSY", "low")]
import os as _os
if _os.environ.get("WX_WAVE"):
    WAVE = [tuple(x.split(":")) for x in _os.environ["WX_WAVE"].split(",")]
_TAG = _os.environ.get("WX_TAG", "")
HOURS = [10, 13, 16]
SKY = {"CLR": 0, "SKC": 0, "NSC": 0, "NCD": 0, "FEW": 0.2, "SCT": 0.45, "BKN": 0.75, "OVC": 1, "VV": 1}
START = "2024-01-19"


def hav(a, b, c, d):
    p = math.pi / 180
    x = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def neighbors():
    S = stations()["stations"]; meta = {}
    for st in sorted({s for v in STATES.values() for s in v}):
        for net in (f"{st}_ASOS", f"{st}_AWOS" if st != "DC" else None):
            if not net:
                continue
            g = get_json(f"https://mesonet.agron.iastate.edu/geojson/network/{net}.geojson")
            for f in g.get("features") or []:
                p = f["properties"]; lon, lat = f["geometry"]["coordinates"]
                meta[p.get("sid") or f.get("id")] = (lat, lon, p.get("sname", ""), p.get("archive_end"))
    out = {}
    for st, s in S.items():
        c = []
        for sid, (lat, lon, nm, aend) in meta.items():
            if sid == s["asos_iem"] or aend:      # skip target and closed stations
                continue
            dk = hav(s["lat"], s["lon"], lat, lon)
            if dk <= RADIUS:
                c.append((round(dk, 1), sid, nm))
        out[st] = sorted(c)[:MAXNB]
    NB_PATH.write_text(json.dumps(out, indent=1))
    return out


def fetch(st):
    S = stations()["stations"][st]; nb = json.loads(NB_PATH.read_text())[st]
    ids = [S["asos_iem"]] + [x[1] for x in nb]
    frames = []
    d0 = date.fromisoformat(START)
    while d0 < date.today():
        d1 = min(d0 + timedelta(days=180), date.today() + timedelta(days=1))
        t = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py", {"station": ids, "data": ["tmpf", "dwpf", "skyc1", "skyc2", "skyc3", "drct", "sknt"],
                     "tz": "Etc/UTC", "format": "onlycomma", "report_type": ["3", "4"], "missing": "empty",
                     "year1": d0.year, "month1": d0.month, "day1": d0.day, "year2": d1.year, "month2": d1.month, "day2": d1.day}, timeout=600)
        frames.append(pd.read_csv(StringIO(t), low_memory=False)); d0 = d1; time.sleep(1)
    df = pd.concat(frames, ignore_index=True)
    df.to_csv(NET / f"{st}.csv.gz", index=False, compression="gzip")
    return len(df), ids


def sky(r):
    v = [SKY.get(str(x).strip(), np.nan) for x in (r.skyc1, r.skyc2, r.skyc3)]
    v = [x for x in v if not pd.isna(x)]
    return max(v) if v else np.nan


def load_obs(st):
    o = pd.read_csv(NET / f"{st}.csv.gz", low_memory=False)
    o["t"] = pd.to_datetime(o.valid, utc=True)
    for c in ("tmpf", "dwpf", "drct", "sknt"):
        o[c] = pd.to_numeric(o[c], errors="coerce")
    o["sky"] = [sky(r) for r in o[["skyc1", "skyc2", "skyc3"]].itertuples()]
    return {sid: g.dropna(subset=["tmpf"]).set_index("t").sort_index() for sid, g in o.groupby("station")}


def last(g, tau, h=0):
    x = g[g.index < pd.Timestamp(tau) - pd.Timedelta(hours=h)].tail(1)
    return x.iloc[0] if len(x) else None


def feat(obs, tid, nbs, D, tau, kind, fcv, hs, tz, detail=False):
    """Feature dict at time tau (UTC) for climate day D. Same features in backtest and live."""
    sgn = 1 if kind == "high" else -1
    tgt = obs.get(tid)
    if tgt is None:
        return None
    w0, w1 = lst_day_window_utc(D, tz)
    td = tgt[(tgt.index >= w0) & (tgt.index < w1)]
    so = td[td.index < tau]
    if len(so) < 3:
        return None
    ob = round(so.tmpf.max() if kind == "high" else so.tmpf.min())
    now, ago = last(td, tau), last(td, tau, 3)
    if now is None or ago is None:
        return None
    x = hs[(hs.index >= pd.Timestamp(tau)) & (hs.index < pd.Timestamp(w1))] if len(hs) else hs
    rest = (x.max() if kind == "high" else x.min()) if len(x) else np.nan
    dmx, rt, dn, nbd = [], [], [], {}
    for n in nbs:
        g = obs.get(n)
        if g is None:
            continue
        gd = g[(g.index >= w0) & (g.index < tau)]
        if len(gd) < 3:
            continue
        a, b = gd.iloc[-1], last(g, tau, 3)
        ext = gd.tmpf.max() if kind == "high" else gd.tmpf.min()
        dmx.append(ext - (so.tmpf.max() if kind == "high" else so.tmpf.min()))
        dn.append(a.tmpf - now.tmpf)
        if b is not None:
            rt.append(a.tmpf - b.tmpf)
        if detail:
            nbd[n] = {"now": float(a.tmpf), "at": str(gd.index[-1]), "so_far": float(ext), "rate3h": None if b is None else round(float(a.tmpf - b.tmpf), 1)}
    wd = (now.drct - ago.drct + 180) % 360 - 180 if not (pd.isna(now.drct) or pd.isna(ago.drct)) else 0.0
    rd = np.deg2rad(now.drct if not pd.isna(now.drct) else 0); sp = now.sknt if not pd.isna(now.sknt) else 0
    f = dict(ob=ob, exc=sgn * (fcv - ob), exr=sgn * ((rest if not pd.isna(rest) else ob) - ob),
             gap=sgn * (now.tmpf - ob), rate=sgn * (now.tmpf - ago.tmpf), ddew=(now.dwpf - ago.dwpf) if not (pd.isna(now.dwpf) or pd.isna(ago.dwpf)) else 0,
             sky=now.sky if not pd.isna(now.sky) else 0.5, dsky=(now.sky - ago.sky) if not (pd.isna(now.sky) or pd.isna(ago.sky)) else 0,
             u=-sp * math.sin(rd) / 10, v=-sp * math.cos(rd) / 10, wshift=abs(wd) / 90,
             nb_max=sgn * np.median(dmx) if dmx else 0, nb_rate=sgn * np.median(rt) if rt else 0, nb_now=sgn * np.median(dn) if dn else 0, nn=len(dmx))
    if detail:
        f["_detail"] = {"target_now": float(now.tmpf), "target_at": str(td[td.index < tau].index[-1]), "dewpt": None if pd.isna(now.dwpf) else float(now.dwpf),
                        "dew_3h_ago": None if pd.isna(ago.dwpf) else float(ago.dwpf), "sky_cover": None if pd.isna(now.sky) else float(now.sky),
                        "sky_3h_ago": None if pd.isna(ago.sky) else float(ago.sky), "wind_dir": None if pd.isna(now.drct) else float(now.drct),
                        "wind_kt": None if pd.isna(now.sknt) else float(now.sknt), "wind_shift_deg": float(wd), "temp_3h_ago": float(ago.tmpf),
                        "rest_of_day_curve": None if pd.isna(rest) else round(float(rest), 1), "neighbors": nbd}
    return f


def train_slot(st, kind, h):
    r"""NET ridge for one slot on all cached history; cached to cache\net\model_<st>_<kind>_<h>.json."""
    mp = NET / f"model_{st}_{kind}_{h}.json"
    if mp.exists() and time.time() - mp.stat().st_mtime < 7 * 86400:
        return json.loads(mp.read_text())
    sgn = 1 if kind == "high" else -1
    d = prep(rows(st, kind)); d = d[d.h == h]; d["rise"] = sgn * (d.y - d.ob)
    beta = ridge(d[NETF].values, d.rise.values)
    res = d.rise.values - np.column_stack([np.ones(len(d)), d[NETF].values]) @ beta
    m = {"beta": beta.tolist(), "res": res.round(3).tolist(), "n": len(d), "feats": NETF, "trained": date.today().isoformat()}
    mp.write_text(json.dumps(m)); return m


def live_obs_frames(st, D):
    S = stations()["stations"][st]; nb = json.loads(NB_PATH.read_text())[st]
    ids = [S["asos_iem"]] + [x[1] for x in nb]
    d0, d1 = D - timedelta(days=1), D + timedelta(days=2)
    t = get_text("https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py", {"station": ids, "data": ["tmpf", "dwpf", "skyc1", "skyc2", "skyc3", "drct", "sknt"],
                 "tz": "Etc/UTC", "format": "onlycomma", "report_type": ["3", "4"], "missing": "empty",
                 "year1": d0.year, "month1": d0.month, "day1": d0.day, "year2": d1.year, "month2": d1.month, "day2": d1.day}, timeout=120)
    o = pd.read_csv(StringIO(t), low_memory=False)
    o["t"] = pd.to_datetime(o.valid, utc=True)
    for c in ("tmpf", "dwpf", "drct", "sknt"):
        o[c] = pd.to_numeric(o[c], errors="coerce")
    o["sky"] = [sky(r) for r in o[["skyc1", "skyc2", "skyc3"]].itertuples()]
    return {sid: g.dropna(subset=["tmpf"]).set_index("t").sort_index() for sid, g in o.groupby("station")}, S["asos_iem"], ids[1:]


def rows(st, kind):
    S = stations()["stations"][st]; tz = S["tz"]; sgn = 1 if kind == "high" else -1
    obs = load_obs(st)
    nbs = [k for k in obs if k != S["asos_iem"]]
    c = db()
    cli = pd.read_sql_query("SELECT date, high, low FROM cli WHERE station=? AND date>=?", c, params=(st, START)).dropna()
    fc = pd.read_sql_query(f"SELECT date, AVG({'tmax' if kind == 'high' else 'tmin'}) v FROM fc_daily WHERE station=? AND lead=1 GROUP BY date", c, params=(st,)).set_index("date").v
    hp = CACHE / f"wx_live_hourly_{st}.csv"
    hs = pd.read_csv(hp, index_col=0, parse_dates=True).mean(axis=1).dropna() if hp.exists() else pd.Series(dtype=float)
    hs.index = pd.to_datetime(hs.index, utc=True)
    out = []
    for r in cli.itertuples():
        if r.date not in fc.index:
            continue
        D = date.fromisoformat(r.date)
        y = r.high if kind == "high" else r.low
        for h in HOURS:
            f = feat(obs, S["asos_iem"], nbs, D, local_to_utc(D, h, tz), kind, fc[r.date], hs, tz)
            if f:
                f.update(date=r.date, h=h, y=y); out.append(f)
    return pd.DataFrame(out)


BASE = ["exc", "exr", "exrp"]
NETF = BASE + ["gap", "rate", "ddew", "sky", "dsky", "u", "v", "wshift", "nb_max", "nb_rate", "nb_now", "nbmp"]


def prep(d):
    d = d.copy(); d["exc"] = d.exc.clip(-6, 20); d["exr"] = d.exr.clip(-15, 20); d["exrp"] = d.exr.clip(lower=0)
    d["nbmp"] = d.nb_max.clip(lower=0); d["rise"] = (d.y - d.ob) * np.where(d.exc.notna(), 1, 1)
    return d


def ridge(X, y, lam=3.0):
    X1 = np.column_stack([np.ones(len(X)), X]); I = np.eye(X1.shape[1]) * lam; I[0, 0] = 0
    return np.linalg.solve(X1.T @ X1 + I, X1.T @ y)


KS = np.arange(-40, 131)


def dist(pred, res, ob, sgn):
    rise = np.maximum(np.round(pred + res), 0)
    out = np.zeros(len(KS)); np.add.at(out, np.clip(ob + sgn * rise - KS[0], 0, len(KS) - 1).astype(int), 1.0)
    return out / out.sum()


def backtest(st, kind, margin):
    S = stations()["stations"][st]; tz = S["tz"]; sgn = 1 if kind == "high" else -1
    d = prep(rows(st, kind)); d["rise"] = sgn * (d.y - d.ob)
    test0 = (date.today() - timedelta(days=365)).isoformat()
    c = db()
    mk = B.fix_strikes(pd.read_sql_query("SELECT ticker, event, date, strike_type, floor, cap, result FROM markets WHERE station=? AND kind=? AND date>=? AND result IN ('yes','no')", c, params=(st, kind, test0)))
    cd = pd.read_sql_query(f"SELECT ticker, end_ts, yes_bid, yes_ask FROM candles WHERE ticker IN ({','.join('?'*len(mk))})", c, params=list(mk.ticker))
    cd = {t: g.sort_values("end_ts") for t, g in cd.groupby("ticker")}
    res = []
    for m_ in sorted({x[:7] for x in d.date if x >= test0}):
        tr = d[d.date < m_ + "-01"]; te = d[d.date.str.startswith(m_)]
        for h in HOURS:
            a, b = tr[tr.h == h], te[te.h == h]
            if len(a) < 120 or not len(b):
                continue
            for nm, F in (("BASE", BASE), ("NET", NETF)):
                beta = ridge(a[F].values, a.rise.values)
                pa = np.column_stack([np.ones(len(a)), a[F].values]) @ beta; rs = a.rise.values - pa
                pb = np.column_stack([np.ones(len(b)), b[F].values]) @ beta
                for r, p in zip(b.itertuples(), pb):
                    res.append((nm, r.date, h, r.ob, r.y, p, rs))
    rows_ = []
    for nm in ("BASE", "NET"):
        for h in HOURS:
            sub = [x for x in res if x[0] == nm and x[2] == h]
            miss, kmiss, fl, hits, khits, days = [], [], [], [], [], 0
            for _, D, _, ob, y, p, rs in sub:
                g = mk[mk.date == D]
                if not len(g):
                    continue
                tau = local_to_utc(date.fromisoformat(D), h, tz).timestamp()
                q = []
                for m in g.itertuples():
                    x = cd.get(m.ticker)
                    x = x[(x.end_ts <= tau) & (x.end_ts > tau - 3600)] if x is not None else None
                    if x is not None and len(x):
                        q.append((m, float(x.yes_bid.iloc[-1] or 0), float(x.yes_ask.iloc[-1] or 1)))
                if len(q) < 3:
                    continue
                days += 1
                P = dist(p, rs, ob, sgn); mu = float((P * KS).sum()); miss.append(abs(mu - y))
                mids = np.array([(b_ + a_) / 2 for _, b_, a_ in q]); cen = np.array([B_center(m) for m, _, _ in q])
                if mids.sum() > 0:
                    kmiss.append(abs((mids * cen).sum() / mids.sum() - y)); khits.append(q[int(mids.argmax())][0].result == "yes")
                ps = [float(P[B.in_bucket(KS, m.strike_type, m.floor, m.cap)].sum()) for m, _, _ in q]
                hits.append(q[int(np.argmax(ps))][0].result == "yes")
                for (m, bid, ask), pp in zip(q, ps):
                    for side, e, px in (("yes", pp - ask - kalshi_fee(ask) if 0 < ask < 1 else None, ask), ("no", (1 - pp) - (1 - bid) - kalshi_fee(1 - bid) if 0 < bid < 1 else None, 1 - bid)):
                        if e is not None and e > margin and 0.02 <= px <= 0.98:
                            fl.append((1.0 if m.result == side else 0.0) - px - kalshi_fee(px)); break
            f = np.array(fl)
            rows_.append(dict(station=st, kind=kind, model=nm, hour=h, days=days, miss_f=round(np.mean(miss), 2) if miss else None, kalshi_miss_f=round(np.mean(kmiss), 2) if kmiss else None,
                              fav_hit=round(np.mean(hits) * 100, 1) if hits else None, kalshi_fav_hit=round(np.mean(khits) * 100, 1) if khits else None,
                              n_flags=len(f), c_per_ct=round(f.mean() * 100, 2) if len(f) else None, total=round(f.sum(), 2)))
    return rows_


def B_center(m):
    return (m.floor + m.cap) / 2 if m.strike_type == "between" else (m.floor + 1.5 if m.strike_type == "greater" else m.cap - 1.5)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("job", choices=["neighbors", "fetch", "backtest"]); ap.add_argument("--st"); ap.add_argument("--margin", type=float, default=0.05)
    a = ap.parse_args()
    want = [x.strip().upper() for x in (a.st or "").split(",") if x.strip()]
    if a.job == "neighbors":
        for k, v in neighbors().items():
            print(k, len(v), [f"{s}({d}km)" for d, s, _ in v])
    elif a.job == "fetch":
        for st, _ in WAVE:
            if not want or st in want:
                print(st, *fetch(st), flush=True)
    else:
        allr = []
        for st, kind in WAVE:
            if want and st not in want:
                continue
            r = backtest(st, kind, a.margin); allr += r
            for x in r:
                print(f"{st} {kind} {x['model']} {x['hour']}h: days {x['days']} miss {x['miss_f']} (K {x['kalshi_miss_f']}) hit {x['fav_hit']}% (K {x['kalshi_fav_hit']}%) flags {x['n_flags']} {x['c_per_ct']}c/ct {x['total']:+}", flush=True)
        pd.DataFrame(allr).to_csv(DIAG / ("wx_net_backtest_20261025" + _TAG + ".csv"), index=False); print("saved", DIAG / ("wx_net_backtest_20261025" + _TAG + ".csv"))
