# -*- coding: utf-8 -*-
"""teamabbr.py - one place for NBA team abbreviation aliases.

ESPN, stats.nba.com, basketball-reference and older feeds spell some teams differently
(NO/NOP, UTAH/UTA, GS/GSW, NY/NYK, SA/SAS, PHO/PHX, WSH/WAS, BKN/BRK, CHA/CHO). Each
module used to carry its own partial alias dict (most missed BRK/PHO/CHO), so a string
compare like 'NO' == 'NOP' said "different team" (the fidelity 'new team' tag misfired on
Pelicans/Jazz players). Use canon() / same() / expand() instead of raw compares.
"""
from __future__ import annotations

# canonical (stats.nba.com) first, ESPN spelling second when it differs, then legacy
GROUPS = [
    ("ATL",), ("BOS",), ("BKN", "BKN", "BRK", "NJN"), ("CHA", "CHA", "CHO", "CHH"), ("CHI",),
    ("CLE",), ("DAL",), ("DEN",), ("DET",), ("GSW", "GS"), ("HOU",), ("IND",), ("LAC",),
    ("LAL",), ("MEM", "MEM", "VAN"), ("MIA",), ("MIL",), ("MIN",), ("NOP", "NO", "NOH", "NOK"),
    ("NYK", "NY"), ("OKC",), ("ORL",), ("PHI",), ("PHX", "PHX", "PHO"), ("POR",), ("SAC",),
    ("SAS", "SA"), ("TOR",), ("UTA", "UTAH"), ("WAS", "WSH"),
]
TO_CANON = {a: g[0] for g in GROUPS for a in g}
TO_ESPN = {a: (g[1] if len(g) > 1 else g[0]) for g in GROUPS for a in g}
VARIANTS = {g[0]: tuple(dict.fromkeys(g)) for g in GROUPS}


def canon(abbr) -> str:
    a = str(abbr or "").strip().upper()
    return TO_CANON.get(a, a)


def espn(abbr) -> str:
    a = str(abbr or "").strip().upper()
    return TO_ESPN.get(a, a)


def same(a, b) -> bool:
    return bool(a) and bool(b) and canon(a) == canon(b)


def variants(abbr) -> set:
    c = canon(abbr)
    return set(VARIANTS.get(c, (c,))) if c else set()


def expand(abbr_map: dict) -> dict:
    """In place: every alias of a key already present maps to the same value. Returns it."""
    for k, v in list(abbr_map.items()):
        for a in variants(k):
            abbr_map.setdefault(a, v)
    return abbr_map
