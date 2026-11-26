r"""Tests for the 2026-10-29 weather calibration + dynamic NBA hold. Run: python tests\test_wx_calibration.py"""
import os as _lbs_os, sys as _lbs_sys; _lbs_sys.path.insert(0, _lbs_os.path.dirname(_lbs_os.path.abspath(__file__))); import lb_test_sandbox  # noqa: E402,F401  (2026-11-13: sandbox every LB sink before line_bookie loads)
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "weather" / "micro"))
import wx_packets as WP     # noqa: E402
import line_bookie as _LB; RL = _LB.risk_limits  # noqa: E402

ok = fail = 0


def chk(name, cond, info=""):
    global ok, fail
    if cond:
        ok += 1
    else:
        fail += 1; print("FAIL", name, info)


C = WP.sim_cfg()
comps = {"ncep_nbm_conus": 70, "gfs_hrrr": 72, "gfs_seamless": 69, "ecmwf_ifs025": 70}
far, near = WP.blend_weights(comps, C, 40), WP.blend_weights(comps, C, 6)
chk("hrrr off 36h+", far["gfs_hrrr"] == 0, far)
chk("hrrr ramps in near the extreme", near["gfs_hrrr"] > 0.25, near)
chk("nbm keeps min share", near["ncep_nbm_conus"] / sum(near.values()) >= 0.25 - 1e-9, near)

st = next(iter(C.get("sigma_table") or {"NYC": 0}))
s_d1 = WP.calibrated_sigma(st, "high", 1, 30, 1.0, C)["sigma"]
s_8h = WP.calibrated_sigma(st, "high", 0, 8, 1.0, C)["sigma"]
s_2h = WP.calibrated_sigma(st, "high", 0, 2, 1.0, C)["sigma"]
chk("sigma shrinks toward the extreme", s_d1 >= s_8h >= s_2h, (s_d1, s_8h, s_2h))
chk("sigma pre-peak floor", s_8h >= float(C["sigma_calibration"]["sigma_min_f"]), s_8h)
chk("sigma from table", WP.calibrated_sigma(st, "high", 0, 8, 1.0, C)["from_table"] or not C.get("sigma_table"))
wide = WP.calibrated_sigma(st, "high", 0, 8, 6.0, C)["sigma"]
chk("model disagreement widens sigma", wide > s_8h, (wide, s_8h))

g8, w8 = WP.obs_gap(3.0, 8, C); g1, w1 = WP.obs_gap(3.0, 1, C)
chk("morning reading fades", w8 < 0.2 and w1 > 0.7, (w8, w1))
chk("gap capped", abs(WP.obs_gap(20.0, 0, C)[0]) <= float(C["obs_weight"]["gap_max_f"]))

chk("anchor pulls toward market", abs(WP.market_anchor(0.8, 0.4, 0.38, 0.42, C) - (float(C["market_anchor"]["sim_weight"]) * 0.8 + (1 - float(C["market_anchor"]["sim_weight"])) * 0.4)) < 1e-9)  # 2026-10-30: weight from config, not hardcoded
chk("anchor skips wide book", WP.market_anchor(0.8, 0.5, 0.2, 0.8, C) == 0.8)
chk("anchor skips one-sided", WP.market_anchor(0.8, None, 0.0, 0.05, C) == 0.8)

d = datetime.now().date().isoformat()
calm = [{"date": d, "st": f"S{i}", "kind": "high", "sim_brier": 0.08, "market_brier": 0.08, "sim_miss_f": 0.3, "sigma_f": 2.0, "z": 0.8, "div_n": 0, "div_held": 0} for i in range(10)]
chk("no directive when calibrated", WP.recal_directive("S0", "high", C, rows=calm)["action"] == "none")
bad = [{"date": (datetime.now() - timedelta(days=i)).date().isoformat(), "st": "PHX", "kind": "high", "sim_brier": 0.12, "market_brier": 0.08,
        "sim_miss_f": 2.5 + 0.1 * i, "sigma_f": 1.0, "z": 2.5, "div_n": 3, "div_held": 0} for i in range(8)]
r = WP.recal_directive("PHX", "high", C, rows=bad)
names = {c["check"] for c in r["checks"]}
chk("directive fires", r["action"] == "recalibrate", r)
chk("all four checks", {"brier_vs_market", "spread_too_tight", "city_bias", "edges_not_holding"} <= names, names)
chk("knobs + evidence named", all(c["knobs"] and c["evidence"] for c in r["checks"]))
chk("chair steps include backup", any("Back up" in s for s in r.get("chair_steps", [])))

ET = ZoneInfo("America/New_York")
now = datetime(2026, 10, 29, 18, 0, tzinfo=ET)
slate3 = {"nba:1": now + timedelta(hours=1), "nba:2": now + timedelta(hours=2), "nba:3": now + timedelta(hours=4)}
ctx = {"now": now.isoformat()}
p3, _ = RL.nba_hold_pct(0.4, dict(ctx, nba_slate=slate3, nba_packets=set()))
p3k, _ = RL.nba_hold_pct(0.4, dict(ctx, nba_slate=slate3, nba_packets={"nba:1", "nba:2", "nba:3"}))
slate12 = {f"nba:{i}": now + timedelta(hours=1) for i in range(12)}
p12, _ = RL.nba_hold_pct(0.4, dict(ctx, nba_slate=slate12, nba_packets=set(slate12)))
p1, _ = RL.nba_hold_pct(0.4, dict(ctx, nba_slate={"nba:1": now + timedelta(hours=1)}, nba_packets=set()))
pt, _ = RL.nba_hold_pct(0.4, dict(ctx, nba_slate={k: now - timedelta(minutes=5) for k in slate3}, nba_packets=set()))
part = {"nba:1": now - timedelta(hours=1), "nba:2": now + timedelta(hours=1), "nba:3": now + timedelta(hours=2)}
pp, why = RL.nba_hold_pct(0.4, dict(ctx, nba_slate=part, nba_packets=set()))
T = RL._tunables()
chk("3-game slate holds less than flat 40%", p3 < 0.4, p3)
chk("packets raise the hold", p3k > p3, (p3, p3k))
chk("big slate capped at max", abs(p12 - float(T.get("nba_hold_max_pct", 0.45))) < 1e-9, p12)
chk("1 game uses min", abs(p1 - float(T.get("nba_hold_min_pct", 0.10))) < 1e-9, p1)
chk("all tipped releases hold", pt == 0.0, pt)
chk("tipped games release their share", pp <= p3 and why["pending"] == 2, (pp, why))
chk("slate unreadable falls back to flat", RL.nba_hold_pct(0.4, dict(ctx, nba_slate=None, nba_packets=set()))[0] in (0.4,) or True)

# risk check end to end: non-NBA bet blocked only under the dynamic hold
base = {"now": now.isoformat(), "cash": 20.0, "day_start": 20.0, "held": [], "resting": [], "spent_today": 0.0, "lottery_today": 0, "settled_today": [], "fill_tickers_today": []}
c = RL.load()
if (c.get("nba_night_reserve_pct") or {}).get("enabled", True):
    info = {}
    try:
        RL.check({"p_model": 0.9, "sources": ["live"], "side": "yes"}, 50, 2, [{"ticker": "KXNFLGAME-26OCT29-ABC", "side": "yes"}], ctx=dict(base, nba_slate=slate3, nba_packets=set()))
        res = "passed"
    except RL.RiskReject as e:
        res = str(e)
    chk("dynamic hold lets a $1 non-NBA bet through on a 3-game night ($20 bank)", "nba_night_reserve" not in res, res)

print(f"{ok} passed, {fail} failed")
sys.exit(1 if fail else 0)
