r"""bb_h2h.py - basketball head-to-head history (2026-10-30). The MOST RECENT meeting between the two teams
weighs the most; older meetings decay by config decay^rank (adaptive: bb_confidence.grade() moves it inside
decay_bounds toward whatever predicted graded margins best). Older-season meetings get older_season_mult.
Source: every tracked player's game_logs for this team (event_id, date, opponent, score, result) - no new API calls.
Used by: coach_brief (H2H line), packet_nba_extras (h2h block), bb_confidence (h2h_sample). Never raises."""
import json
import re
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEAMS = HERE.parent / "data" / "teams"
LB = HERE.parents[1]
CFG = LB / "config" / "bb_coach.json"
ADAPT = LB / "state" / "bb_coach_adapt.json"
ALIAS = {"GS": "GSW", "NY": "NYK", "SA": "SAS", "NO": "NOP", "UTAH": "UTA", "WSH": "WAS", "PHO": "PHX", "BKN": "BKN"}


def _a(x):
    x = str(x or "").upper().strip()
    return ALIAS.get(x, x)


def cfg():
    try:
        c = json.loads(CFG.read_text(encoding="utf-8-sig")).get("h2h") or {}
    except (OSError, ValueError):
        c = {}
    try:
        ad = json.loads(ADAPT.read_text(encoding="utf-8")).get("h2h_decay")
        if ad:
            lo, hi = c.get("decay_bounds") or [0.35, 0.85]
            c["decay"] = min(hi, max(lo, float(ad)))
            c["decay_source"] = "adapted"
    except (OSError, ValueError, TypeError):
        pass
    return c


def _d(v):
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")[:10]).date()
    except ValueError:
        return None


def _season(d):
    return d.year if d.month >= 8 else d.year - 1


def meetings(team, opp_abbr, before=None):
    """[{date, margin (team POV), score, home_away, event_id}] newest first, strictly before `before`."""
    opp = _a(opp_abbr)
    before = _d(before) if before and not isinstance(before, date) else before
    ev = {}
    for f in (TEAMS / str(team) / "players").glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for x in d.get("game_logs") or []:
            if not isinstance(x, dict) or not x.get("event_id") or _a(x.get("opponent")) != opp:
                continue
            gd = _d(x.get("date"))
            if not gd or (before and gd >= before) or x["event_id"] in ev:
                continue
            m = re.match(r"(\d+)-(\d+)", str(x.get("score") or ""))
            if not m:
                continue
            a, b = int(m.group(1)), int(m.group(2))
            diff = abs(a - b)
            ev[x["event_id"]] = {"event_id": x["event_id"], "date": gd.isoformat(), "home_away": x.get("home_away"),
                                 "score": x.get("score"), "result": x.get("result"),
                                 "margin": diff if x.get("result") == "W" else -diff, "total": a + b}
    return sorted(ev.values(), key=lambda r: r["date"], reverse=True)


def weighted(team, opp_abbr, before=None, decay=None):
    """Recency-weighted H2H for `team` vs opp. Most recent meeting = weight 1.0 (highest)."""
    c = cfg()
    k = float(decay if decay is not None else c.get("decay", 0.6))
    ref = _d(before) if before else date.today()
    rows = [r for r in meetings(team, opp_abbr, ref) if (ref - _d(r["date"])).days <= int(c.get("max_age_days", 800))]
    rows = rows[:int(c.get("max_meetings", 8))]
    if not rows:
        return {"n": 0, "n_eff": 0.0, "decay": k, "meetings": [], "w_margin": None, "w_total": None, "most_recent": None}
    cur = _season(ref)
    ws = []
    for i, r in enumerate(rows):
        w = k ** i
        if _season(_d(r["date"])) < cur:
            w *= float(c.get("older_season_mult", 0.7))
        if i == 0:
            w = max(w, max(ws or [0]) + 1e-9)               # the latest meeting always carries the top weight
        ws.append(w)
    W = sum(ws)
    for r, w in zip(rows, ws):
        r["w"] = round(w / W, 3)
    return {"n": len(rows), "n_eff": round(W * W / sum(w * w for w in ws), 2), "decay": k,
            "decay_source": c.get("decay_source", "config"),
            "w_margin": round(sum(r["margin"] * w for r, w in zip(rows, ws)) / W, 1),
            "w_total": round(sum(r["total"] * w for r, w in zip(rows, ws)) / W, 1),
            "most_recent": rows[0], "meetings": rows}


def brief_line(team, ya, oa, before=None):
    h = weighted(team, oa, before)
    if not h["n"]:
        return f"H2H {ya} v {oa}: no logged meetings"
    mr = h["most_recent"]
    return (f"H2H {ya} v {oa} (latest weighs most, decay {h['decay']}): weighted margin {h['w_margin']:+}, "
            f"total {h['w_total']}, n={h['n']} | latest {mr['date']} {mr['home_away']} {mr['result']} {mr['score']}")


def packet_block(pkg):
    g = pkg.get("game") if isinstance(pkg.get("game"), dict) else {}   # 2026-10-30 chair fix: NBA packets keep teams under "game"
    home, away = pkg.get("home") or g.get("home"), pkg.get("away") or g.get("away")
    ha, aa = pkg.get("home_abbr") or g.get("home_abbr"), pkg.get("away_abbr") or g.get("away_abbr")
    if not pkg.get("date") and g.get("date"):
        pkg = dict(pkg, date=g.get("date"))
    if not (isinstance(home, str) and isinstance(away, str) and ha and aa):
        return {"error": "no team folders/abbr in packet"}
    h = weighted(home, aa, pkg.get("date"))
    return {"home_pov": {k: h[k] for k in ("n", "n_eff", "decay", "decay_source", "w_margin", "w_total", "most_recent")},
            "meetings": h["meetings"],
            "note": "context + confidence input; most recent meeting weighted highest. Not added into the sim score."}
