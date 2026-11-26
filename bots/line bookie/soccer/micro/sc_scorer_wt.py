# -*- coding: utf-8 -*-
r"""
sc_scorer_wt.py - scorer odds weighted by expected start / minutes (2026-10-22, the owner approved).

Why: the match sim samples one projected XI per run; a domestic-rotation starter (Ferran Torres at PSG,
Oct 20) was projected 82 min and 40% anytime for a UCL night he spent on the bench. This re-weights each
player's anytime probability by his expected minutes:
  confirmed XI on file   -> starter p_start 1, listed sub 0, else out
  otherwise              -> p_start = 0.5 * starts in the club's last 3 matches of the SAME competition type
                            (UCL/UEL/UECL vs domestic) + 0.3 * starts in the last 3 matches (any comp)
                            + 0.2 * season minutes share   (missing parts drop out, weights renormalised)
  expected minutes       = p_start * START_MIN + (1 - p_start) * SUB_P * SUB_MIN   (bench = sub-minute share only)
  p_adj = 1 - (1 - p_sim) ** (m_exp / m_sim)   (scoring hazard scales with minutes)
Then each side's total hazard (sum -ln(1-p)) is rescaled to the sim's, so team goals are unchanged; only the
split between players moves. Raw sim values stay in "anytime_raw". SC_SCORER_WT=0 turns it off.
"""
import math
import os
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

ON = os.environ.get("SC_SCORER_WT", "1") != "0"
START_MIN = 80.0
SUB_MIN = 22.0
SUB_P = 0.55
EURO = ("uefa.champions", "uefa.europa", "uefa.europa.conf")


@lru_cache(maxsize=4)
def _hist(_key):
    out = {}
    for f in sorted(C.SHARED.glob("lineups_*.json")):
        for r in (C.read_json(f, {}) or {}).values():
            for sd in ("home", "away"):
                t = r.get(sd) or {}
                if not t.get("pl") or not r.get("date"):
                    continue
                euro = str(r.get("slug") or "").startswith("uefa.")
                st = {C.norm(p[1]) for p in t["pl"] if len(p) > 4 and p[4]}
                out.setdefault(str(t.get("id")), []).append((r["date"], euro, st))
    for k in out:
        out[k].sort(key=lambda x: x[0])
    return out


def _starts(team_id, cut_iso, euro=None, n=3):
    key = tuple((f.name, f.stat().st_mtime) for f in sorted(C.SHARED.glob("lineups_*.json")))
    h = [x for x in (_hist(key).get(str(team_id)) or []) if x[0] < cut_iso and (euro is None or x[1] == euro)][-n:]
    c = {}
    for _d, _e, names in h:
        for nm in names:
            c[nm] = c.get(nm, 0) + 1
    return c, len(h)


def p_start(name, club, cut_iso, euro, lineup=None):
    nm = C.norm(name)
    if lineup and lineup.get("xi"):
        if nm in {C.norm(x) for x in lineup["xi"]}:
            return 1.0, "confirmed_xi"
        return 0.0, ("confirmed_bench" if nm in {C.norm(x) for x in lineup.get("bench") or []} else "not_in_squad")
    parts = []
    tid = club.get("espn_id")
    if tid:
        c, n = _starts(tid, cut_iso, euro=euro)
        if n:
            parts.append((0.5, c.get(nm, 0) / n))
        c, n = _starts(tid, cut_iso)
        if n:
            parts.append((0.3, c.get(nm, 0) / n))
    share = next((p.get("share") for p in club.get("players") or [] if C.norm(p.get("name")) == nm), None)
    if share is not None:
        parts.append((0.2, float(share)))
    if not parts:
        return None, "no_data"
    w = sum(a for a, _ in parts)
    return sum(a * b for a, b in parts) / w, "recent+share"


def adjust(mc, prep, slug=None):
    """In place: mc['players'][side][i]['anytime'] re-weighted; returns a small summary."""
    if not ON or not mc or not mc.get("players"):
        return {"on": ON}
    when = prep.get("when")
    cut = when.astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if when else "9999"
    euro = str(slug or "").startswith("uefa.") or bool(prep.get("comp"))
    out = {"on": True, "euro": euro, "moved": {}}
    for s in ("home", "away"):
        rows = mc["players"].get(s) or []
        club = prep.get(s) or {}
        lu = (prep.get("lineups") or {}).get(s)
        h0 = sum(-math.log(max(1e-9, 1 - min(0.999, r.get("anytime") or 0))) for r in rows)
        adj = []
        for r in rows:
            p = min(0.999, r.get("anytime") or 0.0)
            r["anytime_raw"] = p
            ps, why = p_start(r["name"], club, cut, euro, lu)
            m_sim = max(5.0, r.get("min") or 0.0)
            if ps is None:
                adj.append(-math.log(1 - p)); continue
            m_exp = ps * START_MIN + (1 - ps) * SUB_P * SUB_MIN
            r["p_start"], r["exp_min"], r["start_src"] = round(ps, 3), round(m_exp, 1), why
            adj.append(-math.log(1 - p) * m_exp / m_sim)
        h1 = sum(adj)
        k = h0 / h1 if h1 > 0 else 1.0
        for r, hz in zip(rows, adj):
            r["anytime"] = round(1 - math.exp(-hz * k), 4)
            if abs(r["anytime"] - r["anytime_raw"]) >= 0.05:
                out["moved"][r["name"]] = [round(r["anytime_raw"], 3), r["anytime"]]
    mc["scorer_weight"] = out
    return out
