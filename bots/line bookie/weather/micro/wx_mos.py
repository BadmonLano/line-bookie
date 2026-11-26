#!/usr/bin/env python3
r"""wx_mos.py - per-station correction engine (MOS-style), PAPER/backtest only. See ..\PLAN.md.
Base = 5-model forecast mean (GFS, ECMWF, ICON, GEM, NBM; day-ahead runs) with the model range as spread.
Layers stacked one at a time, each a ridge fit on the base residual, refit monthly walk-forward:
  L1 bias   season (sin/cos day-of-year) + intercept
  L2 sky    forecast cloud cover (+ cloud x summer-ness)
  L3 marine dewpoint depression, depression x cloud (fog / marine layer)
  L4 wind   wind u/v components (off-water flow)
  L5 afd    SI read of NWS AFD - not run here (see report)
Evaluated vs Kalshi at day-before 6pm local: miss F, bracket hit, cents/contract after fees (first flag per bracket).
    python wx_mos.py [--st NYC,BOS] [--kind high] [--margin 0.05]"""
import argparse, json, math
from datetime import date, timedelta
import numpy as np, pandas as pd
import wx_backtest as B
from wx_common import DIAG, db, kalshi_fee, local_to_utc, stations

WAVE = [("NYC", "high"), ("BOS", "high"), ("ATL", "high"), ("SDF", "high"), ("SFO", "high"), ("SEA", "high"), ("SAN", "high"), ("MSY", "low"), ("HOU", "low")]
import os as _os
if _os.environ.get("WX_WAVE"):
    WAVE = [tuple(x.split(":")) for x in _os.environ["WX_WAVE"].split(",")]
_TAG = _os.environ.get("WX_TAG", "")
LAYERS = ["L0", "L1", "L2", "L3", "L4", "L5"]
FEATS = {"L0": [], "L1": ["s1", "c1"], "L2": ["s1", "c1", "cl", "clsum"], "L3": ["s1", "c1", "cl", "clsum", "dep", "depcl"],
         "L4": ["s1", "c1", "cl", "clsum", "dep", "depcl", "u", "v"]}


def afd_signal(st, kind):
    from wx_common import CACHE
    path = CACHE / "afd" / f"signals_{st}_{kind}.jsonl"
    if not path.exists():
        return {}
    out = {}
    for l in path.open(encoding="utf-8"):
        r = json.loads(l); out[r["date"]] = float(r.get("lean_f") or 0) * float(min(1, max(0, r.get("confidence") or 0)))
    return out


def load(st, kind):
    c = db()
    col = "tmax" if kind == "high" else "tmin"
    fc = pd.read_sql_query(f"SELECT date, model, {col} v FROM fc_daily WHERE station=? AND lead=1", c, params=(st,)).pivot_table(index="date", columns="model", values="v")
    ft = pd.read_sql_query("SELECT date, cloud, dewpt, wspd, wdir FROM fc_feat WHERE station=? AND lead=1", c, params=(st,)).set_index("date")
    cli = pd.read_sql_query("SELECT date, high, low FROM cli WHERE station=?", c, params=(st,)).set_index("date")
    d = pd.DataFrame({"base": fc.mean(axis=1), "spread": fc.max(axis=1) - fc.min(axis=1), "nm": fc.notna().sum(axis=1)}).join(ft, how="inner").join(cli[[kind]].rename(columns={kind: "y"}), how="inner")
    d = d[(d.nm >= 3)].dropna(subset=["y", "base", "cloud", "dewpt", "wspd", "wdir"])
    doy = pd.to_datetime(d.index).dayofyear
    d["s1"], d["c1"] = np.sin(2 * np.pi * doy / 365.25), np.cos(2 * np.pi * doy / 365.25)
    d["cl"] = d.cloud / 100.0
    d["clsum"] = d.cl * (-d.c1)
    d["dep"] = np.clip(d.base - d.dewpt, 0, 40) / 10.0
    d["depcl"] = d.dep * d.cl
    r = np.deg2rad(d.wdir)
    d["u"], d["v"] = -d.wspd * np.sin(r) / 10.0, -d.wspd * np.cos(r) / 10.0
    sig = afd_signal(st, kind)
    d["afd"] = [sig.get(x, np.nan) for x in d.index]
    return d.sort_index()


def ridge(X, y, lam=3.0):
    X1 = np.column_stack([np.ones(len(X)), X]); I = np.eye(X1.shape[1]) * lam; I[0, 0] = 0
    return np.linalg.solve(X1.T @ X1 + I, X1.T @ y)


def walk(d, test_start):
    out = []
    for m in sorted({x[:7] for x in d.index if x >= test_start}):
        tr = d[d.index < m + "-01"].iloc[-730:]
        te = d[d.index.str.startswith(m)]
        if len(tr) < 200 or not len(te):
            continue
        res_tr = (tr.y - tr.base).values
        row = {"date": te.index, "y": te.y.values, "spread": te.spread.values}
        for L, f in FEATS.items():
            if f:
                b = ridge(tr[f].values, res_tr)
                mu_tr = tr.base.values + np.column_stack([np.ones(len(tr)), tr[f].values]) @ b
                mu = te.base.values + np.column_stack([np.ones(len(te)), te[f].values]) @ b
            else:
                mu_tr, mu = tr.base.values, te.base.values
            e = tr.y.values - mu_tr
            k = ridge(tr.spread.values[:, None], np.abs(e), 1.0)   # spread -> sigma
            row[L + "_mu"] = mu
            row[L + "_sig"] = np.maximum(1.0, (k[0] + k[1] * te.spread.values) * math.sqrt(math.pi / 2))
            if L == "L4":   # L5 = L4 + k * (AFD lean x confidence), k fit on earlier days that have an AFD read
                m4 = tr.afd.notna().values
                x, rr = tr.afd.values[m4], e[m4]
                kk = float((x * rr).sum() / ((x * x).sum() + 2.0)) if m4.sum() >= 20 else 0.0
                row["L5_mu"] = mu + kk * np.nan_to_num(te.afd.values)
                row["L5_sig"] = row["L4_sig"]; row["k5"] = np.full(len(te), kk); row["afd"] = te.afd.values
        out.append(pd.DataFrame(row))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


ONLY_AFD = [False]
KS = np.arange(-40, 131)
EDGES = np.append(KS - 0.5, KS[-1] + 0.5)


def bprob(mu, sig, m):
    cdf = 0.5 * (1 + np.array([math.erf((x - mu) / (sig * math.sqrt(2))) for x in EDGES]))
    return float(np.diff(cdf)[B.in_bucket(KS, m.strike_type, m.floor, m.cap)].sum())


def market(st, kind, tz, dates):
    c = db()
    mk = B.fix_strikes(pd.read_sql_query("SELECT ticker, event, date, strike_type, floor, cap, result FROM markets WHERE station=? AND kind=? AND result IN ('yes','no')", c, params=(st, kind)))
    mk = mk[mk.date.isin(dates)]
    if not len(mk):
        return mk, {}
    cd = pd.read_sql_query(f"SELECT ticker, end_ts, yes_bid, yes_ask FROM candles WHERE ticker IN ({','.join('?'*len(mk))})", c, params=list(mk.ticker))
    dmap = dict(zip(mk.ticker, mk.date)); snap = {}
    for t, g in cd.groupby("ticker"):
        tau = local_to_utc(date.fromisoformat(dmap[t]) - timedelta(days=1), 18, tz).timestamp()
        g = g[(g.end_ts <= tau) & (g.end_ts > tau - 3 * 3600)].sort_values("end_ts")
        if len(g):
            snap[t] = (float(g.yes_bid.iloc[-1] or 0), float(g.yes_ask.iloc[-1] or 1))
    return mk, snap


def center(m):
    return (m.floor + m.cap) / 2 if m.strike_type == "between" else (m.floor + 1.5 if m.strike_type == "greater" else m.cap - 1.5)


def evaluate(st, kind, margin):
    S = stations()["stations"][st]
    d = load(st, kind)
    w = walk(d, (date.today() - timedelta(days=365)).isoformat())
    if not len(w):
        return []
    mk, snap = market(st, kind, S["tz"], set(w.date))
    kal = {}
    for D, g in mk.groupby("date"):
        g = g[g.ticker.isin(snap)]
        if len(g) < 3:
            continue
        mids = np.array([(snap[t][0] + snap[t][1]) / 2 for t in g.ticker]); s = mids.sum()
        if s <= 0:
            continue
        cen = np.array([center(m) for m in g.itertuples()])
        kal[D] = (float((mids * cen).sum() / s), g.iloc[int(mids.argmax())].result == "yes")
    w = w[w.date.isin(kal)]
    if ONLY_AFD[0]:
        w = w[w.afd.notna() & (w.k5 != 0)]
    if not len(w):
        return []
    kmiss = np.mean([abs(kal[D][0] - y) for D, y in zip(w.date, w.y)]); khit = np.mean([kal[D][1] for D in w.date])
    rows = []
    for L in LAYERS:
        miss = np.abs(w[L + "_mu"] - w.y).mean()
        flags, hits = [], []
        for r in w.itertuples():
            mu, sg = getattr(r, L + "_mu"), getattr(r, L + "_sig")
            g = mk[(mk.date == r.date) & mk.ticker.isin(snap)]
            ps = [bprob(mu, sg, m) for m in g.itertuples()]
            hits.append(g.iloc[int(np.argmax(ps))].result == "yes")
            for m, p in zip(g.itertuples(), ps):
                bid, ask = snap[m.ticker]
                for side, e, px in (("yes", p - ask - kalshi_fee(ask) if 0 < ask < 1 else None, ask),
                                    ("no", (1 - p) - (1 - bid) - kalshi_fee(1 - bid) if 0 < bid < 1 else None, 1 - bid)):
                    if e is not None and e > margin and 0.02 <= px <= 0.98:
                        flags.append((1.0 if m.result == side else 0.0) - px - kalshi_fee(px))
                        break
        f = np.array(flags)
        rows.append(dict(station=st, kind=kind, layer=L, days=len(w), miss_f=round(miss, 2), kalshi_miss_f=round(kmiss, 2),
                         our_fav_hit=round(np.mean(hits) * 100, 1), kalshi_fav_hit=round(khit * 100, 1), n_flags=len(f),
                         flag_hit=round((f > 0).mean() * 100, 1) if len(f) else None, c_per_ct=round(f.mean() * 100, 2) if len(f) else None,
                         total=round(f.sum(), 2) if len(f) else 0))
    return rows


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--st"); ap.add_argument("--kind"); ap.add_argument("--margin", type=float, default=0.05); ap.add_argument("--only-afd", action="store_true")
    a = ap.parse_args(); ONLY_AFD[0] = a.only_afd
    todo = [(s, k) for s, k in WAVE if (not a.st or s in a.st.upper().split(",")) and (not a.kind or k == a.kind)]
    allr = []
    for st, kind in todo:
        r = evaluate(st, kind, a.margin); allr += r
        for x in r:
            print(f"{x['station']} {x['kind']} {x['layer']}: days {x['days']} miss {x['miss_f']}F (K {x['kalshi_miss_f']}) favhit {x['our_fav_hit']}% (K {x['kalshi_fav_hit']}%) "
                  f"flags {x['n_flags']} hit {x['flag_hit']}% {x['c_per_ct']}c/ct tot {x['total']:+}", flush=True)
    outp = DIAG / ("wx_mos_L5_afd_sample.csv" if a.only_afd else "wx_mos_layers_20261025" + _TAG + ".csv")
    pd.DataFrame(allr).to_csv(outp, index=False)
    print("saved", outp)
