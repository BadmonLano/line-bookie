# -*- coding: utf-8 -*-
r"""
memory.py - one line per coach per team: what levers he pulled last game and how it went
(2026-10-17). Written by autopsy.py after a real game; read by coach_brief.pregame(), which
adds it to the compact briefing as 'LAST:' (kept to ~20 tokens). Never contains odds.
File: logs\autopsy\coach_memory.json  {"grok|celtics": {...}, "seat:mistral:mistral-large-latest|celtics": {...}}
2026-11-13: also keyed by seat (provider + model), so a non-Grok coach in a seat never reads Grok's memory;
the persona key is kept only for xAI seats (back-compatible). Single mode (no coached MC) uses the coached
game's own margin vs the raw sim mean as the lever-effect equivalent.
"""
import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("BB_AUTOPSY_DIR") or (HERE.parent / "logs" / "autopsy"))
MAX_CHARS = 90                      # ~20 tokens


def path():
    return OUT / "coach_memory.json"


def load():
    try:
        return json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _short_lever(s):
    s = str(s or "")
    for a, b in (("minutes ", "min "), ("feature ", "feat "), ("ride_it_out", "ride"), (" -> ", ">")):
        s = s.replace(a, b)
    parts = s.split()
    # keep last names only
    return " ".join(p for p in parts if not (p[:1].isupper() and len(parts) > 2 and p is not parts[-1])) or s


def line_for_side(rec, c, side):
    """'LAST vs DET 10/20: avoid Spot; real W +8, sim -1, levers +0.4 (right way)'"""
    me_home = side == "home"
    opp = rec["away_abbr"] if me_home else rec["home_abbr"]
    sgn = 1 if me_home else -1
    real = sgn * rec["actual"]["margin_home"]
    lev = (c.get("levers") or {}).get(side) or []
    lev_txt = ", ".join(_short_lever(x) for x in lev[:2]) or "rode it out"
    sim_m = c.get("sim_margin_home")
    mc_m = c.get("mc_margin_home")
    if mc_m is None and c.get("coached_margin_home") is not None:   # single mode: the one coached game
        mc_m = c.get("coached_margin_home")
    bits = [f"real {'W' if real > 0 else 'L'} {real:+d}"]
    if sim_m is not None:
        bits.append(f"sim {sgn * float(sim_m):+.0f}")
    if sim_m is not None and mc_m is not None:
        eff = sgn * (float(mc_m) - float(sim_m))
        resid = real - sgn * float(sim_m)
        if abs(eff) >= 0.2:
            bits.append(f"levers {eff:+.1f} ({'right way' if (eff > 0) == (resid > 0) else 'wrong way'})")
    m, d = rec["date"][5:7], rec["date"][8:10]
    s = f"LAST vs {opp} {int(m)}/{int(d)}: {lev_txt}; " + ", ".join(bits)
    return s[:MAX_CHARS]


def seat_key(provider, model, persona=None):
    """'seat:<provider>:<model>:<persona>' (lower case), or '' when the provider is unknown."""
    p = str(provider or "").strip().lower()
    if not p or p in ("stub", "heuristic"):
        return ""
    return f"seat:{p}:{str(model or '').strip().lower() or 'default'}:{str(persona or '').strip().lower() or '-'}"


def update_from_autopsy(rec):
    mem = load()
    changed = False
    for c in rec.get("coached") or []:
        gs = (c.get("sides") or {}).get("grok_side")
        seats = c.get("seats") or {}
        for side in ("home", "away"):
            seat = seats.get(side) or {}
            keys = []
            sk = seat_key(seat.get("provider"), seat.get("model"), seat.get("persona"))
            if sk:
                keys.append(f"{sk}|{rec[side]}")
            if gs in ("home", "away") and str(seat.get("provider") or "xai").lower() == "xai":
                keys.append(f"{'grok' if side == gs else 'gork'}|{rec[side]}")   # legacy persona key, xAI seats only
            for key in keys:
                if (mem.get(key) or {}).get("date", "") > rec["date"]:
                    continue
                mem[key] = {"date": rec["date"], "event_id": rec.get("event_id"), "line": line_for_side(rec, c, side)}
                changed = True
    if changed:
        path().parent.mkdir(parents=True, exist_ok=True)
        tmp = path().with_suffix(".tmp")
        tmp.write_text(json.dumps(mem, indent=1), encoding="utf-8")
        tmp.replace(path())
    return changed


def line_for(persona, team, provider=None, model=None):
    """The memory line for this coach coaching this team, or ''. With a provider: the seat key first; the
    persona key is read only for xAI (or unknown) seats, so Mistral/OpenAI seats never inherit Grok's line."""
    if os.environ.get("KALSHI_COACH_MEMORY", "1") == "0":
        return ""
    mem = load()
    sk = seat_key(provider, model, persona)
    if sk and (mem.get(f"{sk}|{team}") or {}).get("line"):
        return str(mem[f"{sk}|{team}"]["line"])[:MAX_CHARS]
    if provider and str(provider).lower() not in ("xai",):
        return ""
    return str((mem.get(f"{str(persona).lower()}|{team}") or {}).get("line") or "")[:MAX_CHARS]
