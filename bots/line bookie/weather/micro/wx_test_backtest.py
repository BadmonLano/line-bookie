#!/usr/bin/env python3
r"""wx_test_backtest.py - unit + data audits for the weather backtest harness.
    python wx_test_backtest.py [--st NYC]"""
import sys, json
from datetime import date, datetime
import numpy as np, pandas as pd
import wx_backtest as B
from wx_common import UTC, lst_day_window_utc, local_to_utc, db

FAIL = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  {info}" if info else ""))
    if not cond:
        FAIL.append(name)


def unit():
    # LST window: NYC summer day = 05:00Z..05:00Z (1am-1am EDT); winter = 05:00Z too (midnight EST)
    s, e = lst_day_window_utc(date(2026, 7, 4), "America/New_York")
    check("LST window summer NYC", s == datetime(2026, 7, 4, 5, tzinfo=UTC) and e == datetime(2026, 7, 5, 5, tzinfo=UTC), f"{s}..{e}")
    s, e = lst_day_window_utc(date(2026, 1, 4), "America/Los_Angeles")
    check("LST window winter LA", s == datetime(2026, 1, 4, 8, tzinfo=UTC))
    s, _ = lst_day_window_utc(date(2026, 7, 4), "America/Phoenix")
    check("LST window Phoenix (no DST)", s == datetime(2026, 7, 4, 7, tzinfo=UTC))
    # decision time 4pm EDT = 20Z
    check("decision tz", local_to_utc(date(2026, 7, 4), 16, "America/New_York") == datetime(2026, 7, 4, 20, tzinfo=UTC))
    # strike mapping: Kalshi fields
    ks = np.arange(50, 80)
    check("greater floor=67 -> 68+", list(ks[B.in_bucket(ks, "greater", 67, None)])[:1] == [68])
    check("less cap=60 -> 59-", list(ks[B.in_bucket(ks, "less", None, 60)])[-1:] == [59])
    check("between 64..65 inclusive", list(ks[B.in_bucket(ks, "between", 64, 65)]) == [64, 65])
    # integer rounding: mu=64.4 sig tiny -> all mass on 64
    p = B.probs_int(64.4, 0.2, ks)
    check("rounding 64.4 -> 64", ks[np.argmax(p)] == 64 and abs(p.sum() - 1) < 1e-9)
    p = B.probs_int(64.6, 0.2, ks)
    check("rounding 64.6 -> 65", ks[np.argmax(p)] == 65)
    # partition validation
    ev = pd.DataFrame([dict(strike_type="less", floor=None, cap=60, result="no"), dict(strike_type="between", floor=60, cap=61, result="yes"),
                       dict(strike_type="between", floor=62, cap=63, result="no"), dict(strike_type="greater", floor=63, cap=None, result="no")])
    check("partition valid", B.valid_event(ev, 61)[0])
    check("truth outside YES rejected", not B.valid_event(ev, 62)[0])
    ev2 = ev.copy(); ev2.loc[3, "floor"] = 64
    check("gap (64 uncovered) rejected", not B.valid_event(ev2, 61)[0])
    # NULL strike fix from tickers
    mk = pd.DataFrame({"ticker": ["X-25JUN18-T80", "X-25JUN18-B80.5", "X-25JUN18-B82.5", "X-25JUN18-T83"], "event": ["X-25JUN18"] * 4,
                       "strike_type": [None, "between", None, "greater"], "floor": [None, 80, None, 83], "cap": [None, 81, None, None]})
    f = B.fix_strikes(mk)
    check("NULL T low -> less cap", f.loc[0, "strike_type"] == "less" and f.loc[0, "cap"] == 80)
    check("NULL B -> between", f.loc[2, "strike_type"] == "between" and (f.loc[2, "floor"], f.loc[2, "cap"]) == (82, 83))


def data(st):
    c = db()
    mk = B.fix_strikes(pd.read_sql_query("SELECT * FROM markets WHERE station=? AND result IN ('yes','no')", c, params=(st,)))
    cli = pd.read_sql_query("SELECT date, high, low FROM cli WHERE station=?", c, params=(st,)).set_index("date")
    # CLI vs Kalshi settlement
    e = mk.drop_duplicates("event").join(cli, on="date")
    e["cli"] = np.where(e.kind == "high", e.high, e.low)
    mm = e.dropna(subset=["exp_value", "cli"])
    check("CLI == Kalshi final value", (mm.exp_value != mm.cli).mean() < 0.01, f"mismatch {int((mm.exp_value != mm.cli).sum())}/{len(mm)}")
    # 1-min obs max vs CLI (floor safety): CLI max >= round(1-min max) within LST day
    o = pd.read_sql_query("SELECT valid_utc, tmpf FROM obs1 WHERE station=?", c, params=(st,))
    if len(o):
        o["t"] = pd.to_datetime(o.valid_utc, utc=True)
        o = o.set_index("t").sort_index()
        r5 = o.tmpf.rolling("5min", min_periods=4).mean().to_frame("tmpf")
        r5["lst"] = (r5.index - pd.Timedelta(hours=5)).strftime("%Y-%m-%d")
        g = r5.groupby("lst").tmpf.agg(["max", "min", "size"])
        g = g[g["size"] > 1300].join(cli, how="inner")
        hi_v = (g["high"] < g["max"].round()).mean(); lo_v = (g["low"] > g["min"].round()).mean()
        hi_v = (g["high"] < g["max"].round()).mean(); lo_v = (g["low"] > g["min"].round()).mean()
        check("CLI high >= round(max 5-min mean) (floor safe)", hi_v < 0.05, f"violations {hi_v:.3%}; exact match {(g['high']==g['max'].round()).mean():.1%} of {len(g)} days")
        check("CLI low <= round(min 5-min mean) (ceiling safe)", lo_v < 0.05, f"violations {lo_v:.3%}; exact match {(g['low']==g['min'].round()).mean():.1%}")
    # hourly METAR undercount
    m = pd.read_sql_query("SELECT valid_utc, tmpf FROM obs WHERE station=?", c, params=(st,))
    m["lst"] = (pd.to_datetime(m.valid_utc, utc=True) - pd.Timedelta(hours=5)).dt.strftime("%Y-%m-%d")
    gm = m.groupby("lst").tmpf.max().to_frame("mmax").join(cli, how="inner")
    print(f"INFO METAR max below CLI high on {(gm.mmax.round() < gm.high).mean():.1%} of days (why 1-min is needed)")
    # market structure
    bad = {}
    for ev, g in mk.groupby("event"):
        y = g.exp_value.dropna()
        ok, why = B.valid_event(g, float(y.iloc[0]) if len(y) else np.nan)
        if not ok:
            bad[why] = bad.get(why, 0) + 1
    print(f"INFO events {mk.event.nunique()}, dropped by validation: {bad}")
    # quotes: one-sided books
    cd = pd.read_sql_query("SELECT yes_bid, yes_ask FROM candles c JOIN markets m ON m.ticker=c.ticker WHERE m.station=?", c, params=(st,))
    print(f"INFO candles with no ask: {cd.yes_ask.isna().mean():.1%}, no bid: {cd.yes_bid.isna().mean():.1%}, spread>0.2: {((cd.yes_ask-cd.yes_bid)>0.2).mean():.1%}")


def hand_days(st, kind="high", dec="D0 4pm", layer="L3o", n=4):
    try:
        d = pd.read_csv(B.DIAG / f"backtest_{st}_{kind}_events.csv")
    except FileNotFoundError:
        return
    c = db()
    x = d[(d.dec == dec) & (d.layer == layer)].sample(n, random_state=3)
    for r in x.itertuples():
        tk = json.loads(r.tickers)
        m = B.fix_strikes(pd.read_sql_query(f"SELECT * FROM markets WHERE ticker IN ({','.join('?'*len(tk))})", c, params=tk)).set_index("ticker").loc[tk]
        lab = [(f"<{int(a.cap)}" if a.strike_type == "less" else (f">{int(a.floor)}" if a.strike_type == "greater" else f"{int(a.floor)}-{int(a.cap)}")) for a in m.itertuples()]
        print(f"\n{r.date} {kind} {dec} {layer}: actual {r.y:.0f}  our mu {r.mu:.1f} sd {r.sig:.2f}")
        for L, p, q, res in zip(lab, json.loads(r.probs), json.loads(r.mkt), m.result):
            print(f"   {L:>7}  ours {p:5.3f}  mkt {q:5.3f}  {'<= YES' if res == 'yes' else ''}")


if __name__ == "__main__":
    st = sys.argv[sys.argv.index("--st") + 1] if "--st" in sys.argv else "NYC"
    unit(); data(st); hand_days(st)
    print("\nFAILED:" if FAIL else "\nALL PASS", FAIL or "")
