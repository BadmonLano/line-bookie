#!/usr/bin/env python3
r"""wx_calibrate.py - fit the weather sim's spread (sigma) from history and score it. Added 2026-10-29.

What it does
  1. Rebuilds the sim's model blend (config blend_weights, per-model rolling bias x bias_shrink, same as the live sim)
     for every station / kind / lead (lead1 = same-day morning forecast, lead2 = day-before) from fc_daily vs CLI.
  2. sigma_table[st][kind][lead] = SD of (blend - CLI) over the fit window, plus MAE / bias / mean model spread / n.
  3. Walk-forward check on settled Kalshi brackets (markets table): fit on data BEFORE the eval window, then
     Brier + reliability (ECE) of the OLD sigma formula vs the NEW calibrated sigma, and how many fake edges each makes.
  --write saves sigma_table (fit on everything) into weather\config\wx_sim_config.json (backup the config first).
    python wx_calibrate.py [--fit-days 365] [--eval-days 90] [--write]
"""
import argparse, json, math, os, sys
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from wx_common import db

HERE = Path(__file__).resolve().parent
CFG = Path(os.environ.get("WX_SIM_CFG") or HERE.parent / "config" / "wx_sim_config.json")
OM = ["ncep_nbm_conus", "gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless"]


def t6_cdf(x):
    """Student-t(6) CDF scaled to unit variance (same tails as the live sim)."""
    from scipy.stats import t
    return t.cdf(np.asarray(x) / math.sqrt(4 / 6), 6)


def bracket_p(mu, sig, st, fl, cp):
    if st == "greater":
        return 1 - t6_cdf((fl + 0.5 - mu) / sig)
    if st == "less":
        return t6_cdf((cp - 0.5 - mu) / sig)
    return t6_cdf((cp + 0.5 - mu) / sig) - t6_cdf((fl - 0.5 - mu) / sig)


def load_cfg():
    return json.loads(CFG.read_text(encoding="utf-8-sig"))


def blend_rows(c, C, since):
    W = C.get("blend_weights") or {}
    shr = float(C.get("bias_shrink", 0.5)); win = int(C.get("bias_window_days", 21)); mn = int(C.get("bias_min_days", 7))
    fc = pd.read_sql_query("SELECT station, date, model, lead, tmax, tmin FROM fc_daily WHERE lead IN (1,2) AND date>=?", c, params=(since,))
    cli = pd.read_sql_query("SELECT station, date, high, low FROM cli WHERE date>=?", c, params=(since,))
    fc = fc[fc.model.isin(OM)]
    out = []
    for kind, col in (("high", "tmax"), ("low", "tmin")):
        f = fc.merge(cli[["station", "date", kind]], on=["station", "date"]).dropna(subset=[col, kind])
        f["err"] = f[col] - f[kind]
        f = f.sort_values("date")
        # rolling per-model bias from the previous `win` days only (shifted: no leakage), like model_bias() live
        f["d"] = pd.to_datetime(f["date"])
        parts = []
        for (st, m, ld), g in f.groupby(["station", "model", "lead"]):
            g = g.set_index("d").sort_index()
            r = g["err"].shift(1).rolling(f"{win}D", min_periods=mn)
            g["mbias"] = r.mean().fillna(0.0) * shr
            parts.append(g.reset_index())
        f = pd.concat(parts)
        f["w"] = f.model.map(lambda m: float(W.get(m, 0.05)))
        f["corr"] = f[col] - f["mbias"]
        g = f.groupby(["station", "date", "lead"])
        agg = g.apply(lambda x: pd.Series({"blend": np.average(x["corr"], weights=x["w"]), "raw": np.average(x[col], weights=x["w"]),
                                           "mstd": float(x[col].std(ddof=0)), "nm": len(x), "actual": x[kind].iloc[0]}), include_groups=False).reset_index()
        agg["kind"] = kind
        out.append(agg)
    df = pd.concat(out)
    df["res"] = df["blend"] - df["actual"]
    df = df.sort_values("date")
    # rolling 21d MAE of the raw blend (what the OLD sigma formula used via recent_bias)
    df["d"] = pd.to_datetime(df["date"])
    parts = []
    for _, g in df.groupby(["station", "kind", "lead"]):
        g = g.set_index("d").sort_index()
        g["mae21"] = (g["raw"] - g["actual"]).abs().shift(1).rolling("21D", min_periods=7).mean().fillna(2.0)
        parts.append(g.reset_index())
    return pd.concat(parts)


def fit_table(df):
    tab = {}
    for (st, kind, ld), g in df.groupby(["station", "kind", "lead"]):
        if len(g) < 30:
            continue
        r = g["res"].values
        tab.setdefault(st, {}).setdefault(kind, {})[f"lead{int(ld)}"] = {
            "sd": round(float(np.std(r)), 2), "mae": round(float(np.mean(np.abs(r))), 2), "bias": round(float(np.mean(r)), 2),
            "mstd": round(float(g["mstd"].mean()), 2), "n": int(len(r))}
    return tab


def old_sigma(row):
    mae, ms = row.mae21, row.mstd
    if row.lead == 1:
        return max(1.5, max(1.4, math.sqrt((0.95 * mae) ** 2 + (0.3 * ms) ** 2)))
    return max(2.3, math.sqrt((1.25 * mae) ** 2 + (0.5 * ms) ** 2))


def new_sigma(row, tab, C):
    """Mirror of wx_packets.calibrated_sigma for a forecast made before the extreme (no obs yet)."""
    S = C.get("sigma_calibration") or {}
    e = ((tab.get(row.station) or {}).get(row.kind) or {}).get(f"lead{int(row.lead)}")
    base = e["sd"] if e else float((S.get("default_sd_f") or {}).get(f"lead{int(row.lead)}", 2.5))
    k = float(S.get("spread_k", 0.3)); ref = (e or {}).get("mstd") or row.mstd or 1.0
    adj = min(float(S.get("spread_adj_max", 1.3)), max(float(S.get("spread_adj_min", 0.85)), 1 + k * ((row.mstd + 0.5) / (ref + 0.5) - 1)))
    return max(float(S.get("sigma_min_f", 1.5)), base * float(S.get("inflate", 1.0)) * adj)


def score(df, mk, sig_fn):
    rows = []
    m = mk.merge(df, left_on=["station", "date", "kind"], right_on=["station", "date", "kind"])
    for r in m.itertuples():
        s = sig_fn(r)
        p = float(np.clip(bracket_p(r.blend, s, r.strike_type, r.floor, r.cap), 0.02, 0.98))
        rows.append((r.lead, p, 1 if r.result == "yes" else 0, s))
    a = pd.DataFrame(rows, columns=["lead", "p", "y", "sig"])
    out = {}
    for ld, g in a.groupby("lead"):
        bins = np.clip((g.p * 10).astype(int), 0, 9)
        ece = sum(abs(g.p[bins == b].mean() - g.y[bins == b].mean()) * (bins == b).sum() for b in range(10) if (bins == b).any()) / len(g)
        out[f"lead{int(ld)}"] = {"brier": round(float(((g.p - g.y) ** 2).mean()), 4), "ece": round(float(ece), 4), "n": int(len(g)),
                                 "mean_sigma_f": round(float(g.sig.mean()), 2),
                                 "p_ge_0.9_hit": round(float(g.y[g.p >= 0.9].mean()), 3) if (g.p >= 0.9).any() else None,
                                 "p_le_0.1_hit": round(float(g.y[g.p <= 0.1].mean()), 3) if (g.p <= 0.1).any() else None}
    return out


def main(a=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--fit-days", type=int, default=365); ap.add_argument("--eval-days", type=int, default=90)
    ap.add_argument("--write", action="store_true"); ap.add_argument("--out", default=None)
    a = ap.parse_args(a)
    C = load_cfg(); c = db()
    today = date.today(); ev0 = today - timedelta(days=a.eval_days)
    since = (ev0 - timedelta(days=a.fit_days + 30)).isoformat()
    df = blend_rows(c, C, since)
    fit = fit_table(df[(df.date < ev0.isoformat()) & (df.date >= (ev0 - timedelta(days=a.fit_days)).isoformat())])
    mk = pd.read_sql_query("SELECT station, kind, date, strike_type, floor, cap, result FROM markets WHERE result IN ('yes','no') AND date>=?", c, params=(ev0.isoformat(),))
    ev = df[df.date >= ev0.isoformat()]
    rep = {"eval_window": [ev0.isoformat(), today.isoformat()], "fit_window_days": a.fit_days,
           "old": score(ev, mk, old_sigma), "new": score(ev, mk, lambda r: new_sigma(r, fit, C))}
    full = fit_table(df[df.date >= (today - timedelta(days=a.fit_days)).isoformat()])
    rep["table_cities"] = len(full)
    if a.write:
        C2 = load_cfg(); C2["sigma_table"] = full; C2["sigma_table_fitted"] = today.isoformat()
        CFG.write_text(json.dumps(C2, indent=1), encoding="utf-8")
    js = json.dumps(rep, indent=1); print(js)
    if a.out:
        Path(a.out).write_text(json.dumps({**rep, "table": full}, indent=1), encoding="utf-8")
    return rep


if __name__ == "__main__":
    main(sys.argv[1:])
