# -*- coding: utf-8 -*-
r"""
sc_staff.py - the coach's staff, one short line each (2026-10-17). Fed into the brief as STAFF.
  analytics  xG / shot / set-piece edges vs this opponent (from sc_model team ratings)
  scout      opponent danger men + how they have been going (form, last 5)
  trainer    minutes load, rest days, congestion, players one booking from a ban
  bench      best impact subs (xG+xA per 90 off the bench)
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))

BAN_AT = {"epl": 5, "la_liga": 5, "bundesliga": 5, "ligue_1": 3, "mls": 5}


def _short(n):
    parts = str(n or "").split()
    return parts[-1] if parts else str(n)


def analytics(me, opp):
    a, o = me["rating"] or {}, opp["rating"] or {}
    bits = []
    edge = (a.get("att_xg", 1) / max(0.5, o.get("def_xg", 1)))
    bits.append(f"our attack vs their D x{edge:.2f}")
    if o.get("def_c", 1) > 1.08:
        bits.append("they concede corners (+set pieces)")
    if o.get("def_sh", 1) > 1.1:
        bits.append("they allow volume shots")
    if a.get("poss", 1) > 1.06:
        bits.append("we usually keep the ball")
    if o.get("fouls", 1) > 1.1:
        bits.append("they foul a lot")
    return "analytics: " + "; ".join(bits[:4])


def signings(club, n=3):
    """Window arrivals and how the coach uses them (starts / apps since arriving), from sc_squad."""
    try:
        import sc_squad as Q
        t = Q.transfers(club["league"], club["club"])
    except Exception:                               # noqa: BLE001
        return ""
    arr = sorted(t.get("arrivals") or [], key=lambda a: -(a.get("min_est") or 0))[:n]
    if not arr:
        return ""
    bits = [f"{_short(a['name'])} {a.get('starts', 0)}st/{a.get('apps', 0)}app" for a in arr]
    return f"new ({t.get('window')}): " + ", ".join(bits)


def scout(opp, xi_opp):
    top = sorted([p for p in xi_opp if p["pos"] != "G"], key=lambda p: -(p["xg90"] + p["xa90"]))[:3]
    s = ", ".join(f"{_short(p['name'])} {p['xg90'] + p['xa90']:.2f}xGI/90" + (" hot" if p.get("form", 1) >= 1.2 else " cold" if p.get("form", 1) <= 0.8 else "")
                  for p in top)
    sg = signings(opp, 2)
    return f"scout: {opp['abbr']} danger {s}; form {opp['rating'].get('form') or '-'}" + (f"; {sg}" if sg else "")


def trainer(me, xi, rest, league):
    bits = []
    if rest is not None:
        bits.append(f"{rest:.0f}d rest")
    heavy = [p for p in xi if p["share"] >= 0.9 and p["pos"] != "G"]
    if heavy and rest is not None and rest <= 3.5:
        bits.append("heavy load: " + ", ".join(_short(p["name"]) for p in heavy[:3]))
    try:                                         # fatigue meter (0-100) pre-match, from load vs own norm and rest
        import sc_fatigue as FT
        fm = [(FT.meter_pre(p), p) for p in xi]
        tired = sorted([x for x in fm if x[0] >= 8], key=lambda x: -x[0])[:4]
        if tired:
            bits.append("fatigue meter: " + ", ".join(f"{_short(p['name'])} {m}" for m, p in tired))
    except Exception:                            # noqa: BLE001
        pass
    lim = BAN_AT.get(league, 5)
    risk = [p for p in xi if p.get("season_yc", 0) == lim - 1]
    if risk:
        bits.append("1 yellow from ban: " + ", ".join(_short(p["name"]) for p in risk[:3]))
    sg = signings(me, 2)
    if sg:
        bits.append(sg)
    out = [p for p in me["players"] if p.get("out") and p["share"] >= 0.4]
    if out:
        bits.append("out: " + ", ".join(_short(p["name"]) for p in out[:4]))
    return "trainer: " + ("; ".join(bits) or "squad fresh")


def bench(bench_list):
    top = sorted([p for p in bench_list if p["pos"] != "G"], key=lambda p: -(p["xg90"] + p["xa90"]))[:3]
    return "bench: " + ", ".join(f"{_short(p['name'])} {p['pos']} {p['xg90'] + p['xa90']:.2f}" for p in top)


def lines(me, opp, xi, bench_list, xi_opp, rest, league):
    return [analytics(me, opp), scout(opp, xi_opp), trainer(me, xi, rest, league), bench(bench_list)]
