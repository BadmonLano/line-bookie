# -*- coding: utf-8 -*-
r"""
sc_memory.py - one line per coach per club: last coached match levers + how it went (~20 tokens).
Written by sc_autopsy after the real result is in, read by sc_coach as 'LAST:'. Never has odds.
File: soccer\logs\autopsy\coach_memory.json  {"grok|epl/arsenal": {"date", "line", "event"}}
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

FILE = C.LOGS / "autopsy" / "coach_memory.json"
MAX = 90


def line_for(persona, club_key):
    d = C.read_json(FILE, {}) or {}
    r = d.get(f"{persona}|{club_key}")
    last = f"LAST: {r['line']}"[:MAX] if r and r.get("line") else ""
    st = stats_line(club_key)
    return (last + (" | " if last and st else "") + st) if (last or st) else ""


AUT = C.LOGS / "autopsy" / "matches"
SMAX = 110


def stats_line(club_key):
    """2026-10-23: the stat autopsy (sc_match_autopsy) feeds coach memory, like basketball's autopsy.
    Newest graded match for this club -> grade + the biggest sim-vs-real stat misses. ~25 tokens, no odds."""
    try:
        import json
        lg, club = club_key.split("/", 1)
        tj = C.read_json(C.DATA / lg / club / "team.json", {}) or {}
        names = {C.norm(x) for x in (tj.get("display_name"), tj.get("name"), club.replace("_", " ")) if x}
        best = None
        for f in sorted(AUT.glob("20*_*.json"), reverse=True)[:400]:
            a = json.loads(f.read_text(encoding="utf-8"))
            if a.get("league") != lg:
                continue
            side = "home" if C.norm(a.get("home")) in names else "away" if C.norm(a.get("away")) in names else None
            if side:
                best = (a, side); break
        if not best:
            return ""
        a, side = best
        sc = ((a.get("scores") or {}).get("sim") or {})
        ab = a.get("abbr") or ["H", "A"]
        me = ab[0] if side == "home" else ab[1]
        notes = [n for n in a.get("notes") or [] if not n.startswith("sim favourite")]
        mine = [n for n in notes if n.startswith(me)] + [n for n in notes if not n.startswith(me)]
        out = f"STATS {a.get('date', '')[5:]} {a.get('real_score')} grade {sc.get('grade', '?')}"
        if mine:
            out += ": " + "; ".join(mine[:2])
        return out[:SMAX]
    except Exception:                                   # noqa: BLE001
        return ""


def remember(persona, club_key, date, levers, result_txt, event=None):
    d = C.read_json(FILE, {}) or {}
    lv = ",".join(str(x)[:18] for x in levers[:3]) or "ride"
    d[f"{persona}|{club_key}"] = {"date": date, "event": event, "line": f"{date[5:10]} {lv} -> {result_txt}"[:MAX - 6]}
    C.write_json(FILE, d)
