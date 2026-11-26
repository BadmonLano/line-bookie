# -*- coding: utf-8 -*-
r"""
sc_availability.py - hard injury / suspension filter, applied FIRST when a club loads (2026-10-30).

  OUT (removed from XI, bench, props): suspended, status/injury text with an out word (out, suspended, surgery,
      season, ACL, fracture ...) or an injury with no readable type (unknown = out).
  PLAYS WITH A CHANCE (not a skip): day-to-day, doubtful, questionable, probable, knock, fitness test ...
      sc_injury.status_play turns the injury type + status into chance to play and minutes.
Words live in config\availability.json (hot reload). on=false -> sc_model's older absent() rule.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

DEF = {"on": True, "out_words": ["out", "suspend", "season", "surgery", "acl", "fracture", "broken", "rupture", "long-term", "unknown"],
       "play_words": ["day-to-day", "day to day", "doubtful", "questionable", "probable", "knock", "fitness test", "50-50",
                      "game-time", "75%", "50%", "25%", "active"], "news_out_override": True}
LONG = ("suspend", "season", "surgery", "acl", "rupture", "fracture")


def cfg():
    d = dict(DEF)
    d.update(C.read_json(C.CONFIG / "availability.json", {}) or {})
    return d


def _texts(p):
    out = [str(p.get("status") or "").lower()]
    for i in p.get("injuries") or []:
        if isinstance(i, dict):
            out.append(" ".join(str(i.get(k) or "") for k in ("status", "type", "detail", "long", "short")).lower().strip())
        else:
            out.append(str(i).lower())
    return [t for t in out if t]


def classify(p, k=None):
    """-> reason (out) or None (available; sc_injury may give a chance to play)."""
    k = k or cfg()
    if p.get("suspended"):
        return p["suspended"]
    ts = _texts(p)
    if not ts:
        return None
    if any(any(w in t for w in LONG) for t in ts):      # long injury / suspension always out
        return next(t for t in ts if any(w in t for w in LONG))
    if any(any(w in t for w in k["play_words"]) for t in ts):
        return None                                     # day-to-day / doubtful are NOT a skip
    for t in ts:
        if any(w in t for w in k["out_words"]) or "injur" in t:
            return t
    if (p.get("injuries") or []):
        return "injury, type unknown"                   # unknown injury = out
    return None


def summary(club):
    """For the packet: who was removed and who plays with a chance.

    A news override or a confirmed XI/bench clear is a play, never a removal. The 2026-10-31
    Palmer re-sim still listed him removed after the cup served the ban and the XI named him.
    """
    rem, dtd, plays = [], [], []
    for p in club.get("players") or []:
        name = p.get("name")
        cleared = p.get("lineup_cleared") or p.get("ban_cleared") or (p.get("news_override") and "news_override")
        if cleared:
            plays.append(f"{name} (plays, {cleared})")
            continue
        if p.get("out"):
            rem.append(f"{name} ({p['out']})")
        elif float(p.get("p_play") or 1) < 1:
            dtd.append(f"{name} ({p.get('status_tag') or p.get('status')}, plays {round(float(p.get('p_play') or 1) * 100)}%)")
    return {"removed": rem, "plays_with_chance": dtd, "plays": plays}
