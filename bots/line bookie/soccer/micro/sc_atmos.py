# -*- coding: utf-8 -*-
r"""
sc_atmos.py - fans and atmosphere: per-club home factor (2026-10-17, Phase 4b).

home factor (per side xG multiplier, relative to the league base the engine already applies):
  club edge   multi-season home-vs-away differential (Understat xG for/against home vs away, last
              season + this season; MLS: shots for/against as the proxy), relative to the league's own
              home/away split, shrunk toward the league (k = 40 home matches)
  atmosphere  crowd fill (mean / best attendance, ESPN gameInfo) and crowd size vs the league mean
  normalised so the league's mean club factor is 1.0 (league H/D/A splits stay on target), capped
              to [0.95, 1.05]
matchday modifiers (small): derby +1%, European night (UCL/UEL/UECL at home) +1%, long away trip
  (MLS >= 1,500 mi or >= 2 time zones) +1%; neutral venue -> no home edge; closed / partial stadium /
  boycott reported in news -> crowd part cut by 50-100%. Total capped at +-6%.
referee crowd pressure: league data (away vs home yellows per foul) -> card multipliers per side,
  scaled by crowd fill, capped at +-10%.
ATMOS note only when notable. Reusable in basketball: same inputs (home/away splits, attendance, fill).
"""
import math
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C
import sc_data as D

K_HOME = 40.0
CAP_CLUB, CAP_TOTAL, CAP_REF = 0.05, 0.06, 0.10
CLOSED_RX = r"(behind closed doors|closed stadium|stadium closure|partial closure|stand(s)? closed|fan boycott|boycott|empty stadium)"


def _ids(league):
    out = {}
    for club in C.clubs(league):
        tj = C.read_json(C.DATA / league / club / "team.json", {}) or {}
        out[str(tj.get("espn_team_id"))] = (club, tj.get("display_name") or club)
    return out


@lru_cache(maxsize=8)
def table(league):
    import sc_model as M
    import sc_squad as Q
    prior, cur = M.season_pair(league)
    ids = _ids(league)
    # club split from ESPN matches (shots) and Understat xG
    acc = {cid: {"h": [0.0, 0.0, 0], "a": [0.0, 0.0, 0]} for cid in ids}
    lg_h, lg_a = [0.0, 0.0, 0], [0.0, 0.0, 0]
    yc = {"home": 0.0, "away": 0.0, "fh": 0.0, "fa": 0.0}
    us_name = C.LEAGUES[league]["us"]
    for s in (prior, cur):
        for m in M._league_rows(league, s):
            h, a = m["home"], m["away"]
            yc["home"] += h.get("yc") or 0; yc["away"] += a.get("yc") or 0
            yc["fh"] += h.get("fouls") or 0; yc["fa"] += a.get("fouls") or 0
            if not us_name:
                for cid, side, f_, a_ in ((str(h["id"]), "h", h.get("shots"), a.get("shots")), (str(a["id"]), "a", a.get("shots"), h.get("shots"))):
                    if cid in acc and f_ is not None and a_ is not None:
                        acc[cid][side][0] += f_; acc[cid][side][1] += a_; acc[cid][side][2] += 1
                if h.get("shots") is not None and a.get("shots") is not None:
                    lg_h[0] += h["shots"]; lg_h[1] += a["shots"]; lg_h[2] += 1
    if us_name:
        for yr in {int(prior[:4]), int(cur[:4])}:
            us = (C.read_json(D.us_file(us_name, yr), {}) or {}).get("teams") or {}
            for cid, (club, name) in ids.items():
                t = M.match_team(name, list(us))
                for hst in (us.get(t) or []):
                    side = "h" if hst["h_a"] == "h" else "a"
                    acc[cid][side][0] += float(hst["xG"]); acc[cid][side][1] += float(hst["xGA"]); acc[cid][side][2] += 1
                    if side == "h":
                        lg_h[0] += float(hst["xG"]); lg_h[1] += float(hst["xGA"]); lg_h[2] += 1
    # league per-side split: sqrt(home for / home against)
    lg_split = math.sqrt(max(0.1, lg_h[0]) / max(0.1, lg_h[1])) if lg_h[2] else 1.1
    att = {}
    for s in (prior, cur):
        for cid, rows in Q.attendance(league, s).items():
            att.setdefault(cid, []).extend([r[0] for r in rows if r[0] and not r[1]])
    all_att = [x for v in att.values() for x in v]
    lg_att = (sum(all_att) / len(all_att)) if all_att else None
    out = {}
    for cid, (club, name) in ids.items():
        h, a = acc[cid]["h"], acc[cid]["a"]
        n = h[2]
        if n >= 5 and a[2] >= 5 and h[1] > 0 and a[0] > 0:
            # club split = sqrt((hf/af) * (aa/ha)) ^ 0.5 per side
            ratio = math.sqrt((h[0] / n) / max(0.05, a[0] / a[2]) * (a[1] / a[2]) / max(0.05, h[1] / n))
            ratio = math.sqrt(ratio)
            edge = math.exp(math.log(ratio / lg_split) * n / (n + K_HOME))
        else:
            edge = 1.0
        xs = att.get(cid) or []
        fill = (sum(xs) / len(xs)) / max(xs) if xs and max(xs) > 0 else None
        size = (sum(xs) / len(xs)) if xs else None
        crowd = 1.0
        if fill is not None and lg_att:
            crowd = 1.0 + 0.04 * (fill - 0.9) + 0.008 * math.log(max(1.0, size) / lg_att)
        out[cid] = {"club": club, "edge": edge, "crowd": crowd, "fill": fill, "att": round(size) if size else None,
                    "best": max(xs) if xs else None, "n_home": n}
    # normalise (geometric mean 1 across the league), cap
    vals = [math.log(v["edge"] * v["crowd"]) for v in out.values()]
    mu = sum(vals) / len(vals) if vals else 0.0
    for v in out.values():
        f = math.exp(math.log(v["edge"] * v["crowd"]) - mu)
        v["factor"] = round(min(1 + CAP_CLUB, max(1 - CAP_CLUB, f)), 4)
        v["edge"] = round(v["edge"], 4); v["crowd"] = round(v["crowd"], 4)
        v["fill"] = round(v["fill"], 3) if v["fill"] is not None else None
    ycpf_h = yc["home"] / max(1.0, yc["fh"]); ycpf_a = yc["away"] / max(1.0, yc["fa"])
    ref = {"yc_home": yc["home"], "yc_away": yc["away"], "ycpf_home": round(ycpf_h, 4), "ycpf_away": round(ycpf_a, 4),
           "away_bias": round((ycpf_a / max(1e-6, ycpf_h)) if ycpf_h else 1.0, 3)}
    return {"league": league, "lg_split": round(lg_split, 4), "lg_att": round(lg_att) if lg_att else None, "clubs": out, "ref": ref}


def matchday(league, home, away, ctx=None, comp=None, neutral=False, travel_mi=0.0, tz_diff=0, news_closed=None):
    """-> {home_mult, away_mult (xG/shots per side vs league base), card_home, card_away, note, parts}."""
    if C.is_light(league):                              # Phase 4c light tiers: no crowd table; EPL ref bias
        try:
            t = {"clubs": {}, "ref": table("epl")["ref"]}
        except Exception:                               # noqa: BLE001
            t = {"clubs": {}, "ref": {"away_bias": 1.1}}
    else:
        t = table(league)
    c = t["clubs"].get(str(home.get("espn_id"))) or {"factor": 1.0, "fill": None, "att": None, "crowd": 1.0, "edge": 1.0}
    f = c["factor"]
    parts = {"club": f}
    tags = []
    if neutral:
        return {"home_mult": 1.0, "away_mult": 1.0, "neutral": True, "card_home": 1.0, "card_away": 1.0,
                "note": "ATMOS neutral venue (no home edge)", "parts": {"neutral": True}, "club": c}
    crowd_part = c.get("crowd", 1.0)
    if news_closed:
        cut = 1.0 if "closed" in news_closed else 0.5
        f = f / (crowd_part ** cut)
        parts["closed"] = news_closed
        tags.append(news_closed)
    if (ctx or {}).get("derby"):
        f *= 1.01; parts["derby"] = 1.01; tags.append("derby night")
    if comp and any(k in str(comp) for k in ("Champions", "Europa", "Conference")):
        f *= 1.01; parts["euro"] = 1.01; tags.append("European night")
    if (league == "mls" and travel_mi >= 1500) or abs(tz_diff) >= 2:
        f *= 1.01; parts["trip"] = 1.01
    f = min(1 + CAP_TOTAL, max(1 - CAP_TOTAL, f))
    # referee crowd pressure: league away bias scaled by fill
    bias = t["ref"]["away_bias"]
    fill = c.get("fill") or 0.85
    lean = max(-CAP_REF, min(CAP_REF, (bias - 1.0) / 2 * (0.5 + fill / 2)))
    card_home, card_away = 1.0 - lean, 1.0 + lean
    note = None
    stad = None
    try:
        import sc_venues as V
        stad = (V.get(home.get("club")) or {}).get("stadium")
    except Exception:                                   # noqa: BLE001
        pass
    notable = (c.get("fill") or 0) >= 0.97 and (c.get("att") or 0) >= 30000
    if tags or notable or abs(f - 1) >= 0.03:
        bits = []
        if c.get("fill") is not None and (notable or tags):
            bits.append(f"{stad or home.get('abbr')} {c['fill'] * 100:.0f}% full")
        bits += tags
        if abs(f - 1) >= 0.03:
            bits.append(f"home edge {'+' if f > 1 else ''}{(f - 1) * 100:.0f}%")
        note = "ATMOS " + ", ".join(bits) if bits else None
    return {"home_mult": round(f, 4), "away_mult": round(1.0 / f, 4), "neutral": False, "card_home": round(card_home, 3),
            "card_away": round(card_away, 3), "note": note, "parts": parts, "club": c}
