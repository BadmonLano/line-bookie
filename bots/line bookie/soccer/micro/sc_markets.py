# -*- coding: utf-8 -*-
r"""
sc_markets.py - Kalshi + Polymarket 3-way odds for a soccer fixture (2026-10-17).

AGENT ONLY: the result goes into the agent game package (send_to_agent). It is never shown
to the coaches and never printed on cards or in the owner inbox.
Public read-only endpoints, no keys:
  Kalshi      api.elections.kalshi.com/trade-api/v2/events?series_ticker=KX<LEAGUE>GAME
  Polymarket  gamma-api.polymarket.com/events?tag_slug=<league>
Matching: team names (fuzzy) + kickoff date. Returns {"kalshi":{home,draw,away}|None,
"polymarket":{...}|None, "error":...}; never raises.
"""
import difflib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import sc_common as C

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
GAMMA = "https://gamma-api.polymarket.com"
SERIES = {"epl": "KXEPLGAME", "la_liga": "KXLALIGAGAME", "bundesliga": "KXBUNDESLIGAGAME", "ligue_1": "KXLIGUE1GAME",
          "mls": "KXMLSGAME", "serie_a": "KXSERIEAGAME", "Champions League": "KXUCLGAME", "Europa League": "KXUEFAGAME",
          "Carabao Cup": "KXEFLCUPGAME", "FA Cup": "KXFACUPGAME", "DFB-Pokal": "KXDFBPOKALGAME", "Copa del Rey": "KXCOPADELREYGAME",
          "Coppa Italia": "KXCOPPAITALIAGAME"}   # 2026-10-28 cup ties
POLY_TAG = {"epl": "epl", "la_liga": "la-liga", "bundesliga": "bundesliga", "ligue_1": "ligue-1", "mls": "mls", "serie_a": "serie-a",
            "Champions League": "ucl", "Europa League": "uel"}
_STOP = {"fc", "cf", "afc", "sc", "ac", "as", "club", "de", "real", "city", "united", "sv", "1", "the", "ud", "rc"}


def _toks(s):
    return {w for w in C.norm(s).split() if w not in _STOP and len(w) > 2}


def _same(a, b):
    ta, tb = _toks(a), _toks(b)
    if ta & tb:
        return True
    return difflib.SequenceMatcher(None, C.norm(a), C.norm(b)).ratio() >= 0.75


def _side(nm, home_part, away_part):
    """2026-10-28: pick the CLOSER team, not the first loose match ('New' made New York RB look like New England -> home)."""
    def sc(a, b):
        ta, tb = _toks(a), _toks(b)
        return len(ta & tb) / max(1, len(ta | tb)) + difflib.SequenceMatcher(None, C.norm(a), C.norm(b)).ratio()
    return "home" if sc(nm, home_part) >= sc(nm, away_part) else "away"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def kalshi(league, comp, home, away, date_et):
    series = SERIES.get(comp) or SERIES.get(league)
    if not series:
        return None
    d = C.get_json(f"{KALSHI}/events?series_ticker={series}&status=open&limit=200&with_nested_markets=true")
    tag = date_et.strftime("%y%b%d").upper() if date_et else ""
    for e in d.get("events") or []:
        title = e.get("title") or ""
        parts = title.split(" vs ")
        if len(parts) != 2 or not (_same(parts[0], home) and _same(parts[1], away)):
            continue
        if tag and tag not in (e.get("event_ticker") or ""):
            continue
        out = {"event": e.get("event_ticker")}
        for m in e.get("markets") or []:
            nm = m.get("yes_sub_title") or ""
            bid, ask, last = _f(m.get("yes_bid_dollars")), _f(m.get("yes_ask_dollars")), _f(m.get("last_price_dollars"))
            mid = (bid + ask) / 2 if bid and ask else last
            key = "draw" if nm.lower() in ("tie", "draw") else _side(nm, parts[0], parts[1])
            out[key] = {"mid": mid, "bid": bid, "ask": ask, "ticker": m.get("ticker")}
        return out
    return None


def polymarket(league, comp, home, away, date_et):
    tag = POLY_TAG.get(comp) or POLY_TAG.get(league)
    if not tag:
        return None
    d = C.get_json(f"{GAMMA}/events?tag_slug={tag}&closed=false&limit=300")
    day = date_et.strftime("%Y-%m-%d") if date_et else ""
    for e in d or []:
        title = e.get("title") or ""
        if " vs" not in title or " - " in title:
            continue
        parts = [p.strip(" .") for p in title.replace("vs.", "vs").split(" vs ")]
        if len(parts) != 2 or not (_same(parts[0], home) and _same(parts[1], away)):
            continue
        if date_et:                                 # 2026-10-28: same teams 3 days later (cup tie vs league game) is NOT this match
            import re as _re
            from datetime import date as _d
            ds = _re.findall(r"\d{4}-\d{2}-\d{2}", e.get("slug") or "") + [str(e.get(k) or "")[:10] for k in ("endDate", "startTime", "eventDate")]
            ok = False
            for x in ds:
                try:
                    ok = ok or abs((_d.fromisoformat(x) - date_et.date()).days) <= 1
                except ValueError:
                    pass
            if not ok:
                continue
        out = {"slug": e.get("slug")}
        for m in e.get("markets") or []:
            nm = m.get("groupItemTitle") or ""
            try:
                p = float(__import__("json").loads(m.get("outcomePrices") or "[]")[0])
            except (ValueError, IndexError, TypeError):
                p = None
            key = "draw" if nm.lower().startswith("draw") else _side(nm, parts[0], parts[1])
            out[key] = {"mid": p}
        return out
    return None


def odds(league, home_name, away_name, date_et=None, comp=None):
    res = {"kalshi": None, "polymarket": None, "error": None, "fetched": C.now_et().isoformat()}
    errs = []
    for k, fn in (("kalshi", kalshi), ("polymarket", polymarket)):
        try:
            res[k] = fn(league, comp, home_name, away_name, date_et)
        except Exception as e:                      # noqa: BLE001
            errs.append(f"{k}: {type(e).__name__}")
    res["error"] = "; ".join(errs) or None
    return res


if __name__ == "__main__":
    a = sys.argv[1:]
    print(odds(a[0], a[1], a[2], C.to_et(a[3]) if len(a) > 3 else None))
