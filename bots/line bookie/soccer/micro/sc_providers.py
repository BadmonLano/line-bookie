# -*- coding: utf-8 -*-
r"""
sc_providers.py - soccer coach matchups by provider (2026-10-17).

  gork           Grok vs Gork (Gork mode, both xAI) - default
  grok_claude    Grok vs Claude      } greyed out while their keys are removed from the env /
  grok_openai    Grok vs OpenAI      } .env (presence check only, keys never tested or printed)
  claude_claude  Claude vs Claude    }
  openai_openai  OpenAI vs OpenAI    }
  offline        Grok vs Gork offline heuristic (no API calls, used by diag tests)
settings.json coach_matchup holds the choice. The FIRST provider coaches the coin-flip 'grok side'.
A missing key or a failed Claude/OpenAI call falls back to Grok (logged).
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

PROVIDERS = {
    "grok":   {"label": "Grok",   "keys": ["XAI_API_KEY", "GROK_API_KEY", "THEXAIAPI_KEY"]},
    "claude": {"label": "Claude", "keys": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"]},
    "openai": {"label": "OpenAI", "keys": ["OPENAI_API_KEY"]},
}
MATCHUPS = [
    ("gork", "Grok vs Gork (Gork mode)", ("grok", "grok")),
    ("grok_claude", "Grok vs Claude", ("grok", "claude")),
    ("grok_openai", "Grok vs OpenAI", ("grok", "openai")),
    ("claude_claude", "Claude vs Claude", ("claude", "claude")),
    ("openai_openai", "OpenAI vs OpenAI", ("openai", "openai")),
    ("offline", "Grok vs Gork offline (heuristic, no API)", ("heuristic", "heuristic")),
]
DEFAULT = "gork"


def has_key(name):
    p = PROVIDERS.get(name)
    return bool(p and C.env_key(*p["keys"]))


def matchup(mid):
    return next((m for m in MATCHUPS if m[0] == mid), MATCHUPS[0])


def available(mid):
    pair = matchup(mid)[2]
    miss = [PROVIDERS[p]["label"] for p in set(pair) if p in ("claude", "openai") and not has_key(p)]
    return (False, f"{'/'.join(miss)} key removed") if miss else (True, "")


def menu_rows(current):
    rows = []
    for mid, label, _ in MATCHUPS:
        ok, note = available(mid)
        rows.append((mid, ("* " if mid == current else "  ") + label + ("" if ok else f"  (greyed out - {note})"), ok))
    return rows


def current():
    return C.settings().get("coach_matchup") or DEFAULT


def specs(mid, sides):
    """-> (home_spec, away_spec, info). spec = 'xai:grok' | 'xai:gork' | 'anthropic' | 'openai' | 'heuristic:<persona>'."""
    info = {"matchup": mid, "fallback": None}
    ok, note = available(mid)
    if not ok:
        info["fallback"] = f"{mid} unavailable ({note}) -> gork"
        mid = DEFAULT
    first, second = matchup(mid)[2]
    if first == "heuristic":
        a, b = "heuristic:grok", "heuristic:gork"
    else:
        a = "xai:grok" if first == "grok" else first
        b = ("xai:gork" if first == "grok" else "xai:grok") if second == "grok" else second
    info["matchup_used"] = mid
    return (a, b, info) if sides.get("grok_side") == "home" else (b, a, info)


def label(spec):
    s = str(spec or "")
    if s.endswith("gork"):
        return "Gork"
    if s.endswith("grok"):
        return "Grok"
    return {"anthropic": "Claude", "openai": "OpenAI"}.get(s.split(":")[0], s.title() or "Coach")
