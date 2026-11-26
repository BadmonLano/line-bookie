r"""Unit checks for the 2026-10-29 weather rules (fake ctx + a fake packet; no Kalshi). Run: python tests\test_weather_rules.py"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import os as _os  # 2026-10-30: weather-rule tests run on a neutral adaptive-edge history (no live track record)
_os.environ['LB_ADAPTIVE_STATE'] = _os.path.join(_os.environ.get('TEMP', '.'), 'lb_adaptive_none.json')
import json, sys, tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import line_bookie as RL

tmp = Path(tempfile.mkdtemp()); RL.WX_SENT = tmp
now = datetime(2026, 10, 30, 15, 30, tzinfo=ZoneInfo("America/Phoenix"))   # 15:30 local, after 2 PM
TK = "KXHIGHTPHX-26OCT30-B86.5"
(tmp / "line_bookie - weather_PHX_high_packet_update_20261030_1500.json").write_text(json.dumps(
    {"id": "pk1", "made_at": (now - timedelta(minutes=30)).isoformat(), "lines": [{"ticker": TK, "sim_p": 0.60}]}), encoding="utf-8")
LIVE = {"station": "KPHX", "value_f": 84.9, "at": (now - timedelta(minutes=10)).isoformat()}


def ctx(held=(), fills=()):
    return {"now": now.isoformat(), "cash": 100, "day_start": 100, "held": [{"ticker": t, "side": s, "cost": 1} for t, s in held], "resting": [],
            "spent_today": 0, "lottery_today": 0, "settled_today": [], "fill_tickers_today": list(fills)}


def order(**k):
    r = {"id": "t", "type": "order", "legs": [{"ticker": TK, "side": "yes"}], "limit_price_cents": 40, "count": 2, "p_model": 0.60, "live_obs": LIVE, "reason": "sim"}
    r.update(k); return r


def chk(name, r, c=None, want=None):
    try:
        RL.check(r, int(r["limit_price_cents"]), int(r["count"]), r["legs"], ctx=c or ctx()); got = "PASS"
    except RL.RiskReject as e:
        got = str(e).split(":")[0]
    ok = got == want
    print(("ok  " if ok else "FAIL"), name, "->", got); return ok


res = [
    chk("clean order at sim p", order(), want="PASS"),
    chk("edge_c without p_model", order(p_model=None, edge_c=20), want="weather_p_model"),
    chk("+8pp adjust with reason", order(p_model=0.68, p_adjust_reason="HRRR 12z 87F and NBM 86F both up 1F"), want="PASS"),
    chk("+8pp adjust no reason", order(p_model=0.68), want="weather_p_model"),
    chk("+15pp adjust", order(p_model=0.75, p_adjust_reason="I just feel it is running hot today"), want="weather_p_model"),
    chk("4c lottery", order(limit_price_cents=4, count=20), want="weather_min_price"),
    chk("no live obs value", order(live_obs=None, sources=["api.weather.gov live obs"]), want="weather_live_obs"),
    chk("stale live obs", order(live_obs=dict(LIVE, at=(now - timedelta(hours=3)).isoformat())), want="weather_live_obs"),
    chk("2nd bracket same city", order(), ctx(held=[("KXHIGHTPHX-26OCT30-B88.5", "yes")]), want="one_bracket_per_city"),
    chk("4th city", order(), ctx(held=[("KXHIGHTATL-26OCT30-B76.5", "yes"), ("KXHIGHLAX-26OCT30-T76", "yes"), ("KXHIGHTSEA-26OCT30-B51.5", "yes")]), want="weather_max_cities"),
    chk("3rd city ok", order(), ctx(held=[("KXHIGHTATL-26OCT30-B76.5", "yes"), ("KXHIGHLAX-26OCT30-T76", "yes")]), want="PASS"),
    chk("no against own yes", order(legs=[{"ticker": TK, "side": "no"}], p_model=0.40, limit_price_cents=20, count=3), ctx(held=[(TK, "yes")]), want="no_self_hedge")  # 2026-10-30: 20c so the adaptive bar (~12-14) clears and the hedge rule is what refuses,
]
early = datetime(2026, 10, 30, 11, 0, tzinfo=ZoneInfo("America/Phoenix"))
(tmp / "line_bookie - weather_PHX_high_game_package_20261030_1000.json").write_text(json.dumps(
    {"id": "pk0", "made_at": (early - timedelta(minutes=30)).isoformat(), "lines": [{"ticker": TK, "sim_p": 0.60}]}), encoding="utf-8")
ce = dict(ctx(), now=early.isoformat()); le = dict(LIVE, at=(early - timedelta(minutes=5)).isoformat())
res += [
    chk("11am 'running 2F ahead of NWS', no model", order(live_obs=le, reason="KPHX running 2F ahead of NWS"), ce, want="weather_obs_extrapolation"),
    chk("11am ahead + HRRR agrees", order(live_obs=le, reason="KPHX running 2F ahead of NWS", model_check={"model": "HRRR", "value_f": 87, "run": "15z", "agrees": True}), ce, want="PASS"),
]
print("ALL OK" if all(res) else "SOME FAILED"); sys.exit(0 if all(res) else 1)
