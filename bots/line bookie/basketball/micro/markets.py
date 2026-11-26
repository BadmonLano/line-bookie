# -*- coding: utf-8 -*-
r"""
markets.py - game odds for the AGENT and the owner summary only (2026-10-17). Never for the
coaches: coach_brief / brain2 never import this, and nothing here is written into the sim
packet the coaches read.

  Kalshi       public market-data API (no key, read-only): series KXNBAGAME, one event per
               game (ticker KXNBAGAME-<YYMONDD><AWAY><HOME>), one market per team. Home win =
               mid of yes bid/ask on the home team's market (last price if no book).
               (The shared kalshi_client package is still a placeholder with no market code,
               so this uses the same public endpoint directly; no auth, nothing placed.)
  Polymarket   public gamma API (no key): NBA series 10345, event slug
               nba-<away>-<home>-<YYYY-MM-DD>; moneyline, spread and total markets.
gap = sim home win prob minus each market's home win prob (percentage points), plus sim
spread/total vs Polymarket's lines when listed.
"""
import json
import urllib.parse
import urllib.request
from datetime import date

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
GAMMA = "https://gamma-api.polymarket.com"
UA = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
MON = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


def _get(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def kalshi_game(home_abbr, away_abbr, day):
    import teamabbr as TA
    d = date.fromisoformat(day)
    code = f"{d.year % 100:02d}{MON[d.month - 1]}{d.day:02d}"
    hv, av = TA.variants(home_abbr), TA.variants(away_abbr)
    data = None
    for a in sorted(av):
        for h in sorted(hv):
            ev = f"KXNBAGAME-{code}{a}{h}"
            try:
                r = _get(f"{KALSHI}/markets?event_ticker={ev}&limit=10")
            except Exception:                        # noqa: BLE001
                continue
            if r.get("markets"):
                data, evt = r["markets"], ev
                break
        if data:
            break
    if not data:
        return {"ok": False, "note": f"no Kalshi game market for {away_abbr}@{home_abbr} {day}"}
    home = None
    for m in data:
        suf = str(m.get("ticker", "")).rsplit("-", 1)[-1]
        if suf in hv:
            home = m
    if not home:
        return {"ok": False, "note": "Kalshi market found but no home-team contract"}
    bid, ask, last = _f(home.get("yes_bid_dollars")), _f(home.get("yes_ask_dollars")), _f(home.get("last_price_dollars"))
    mid = (bid + ask) / 2 if bid and ask and ask > 0 else (last or None)
    return {"ok": mid is not None, "event": evt, "home_win": round(mid, 3) if mid else None,
            "bid": bid, "ask": ask, "last": last, "volume": _f(home.get("volume_fp")), "status": home.get("status")}


def _poly_event(home_abbr, away_abbr, day):
    import teamabbr as TA
    for a in sorted(TA.variants(away_abbr)):
        for h in sorted(TA.variants(home_abbr)):
            slug = f"nba-{a.lower()}-{h.lower()}-{day}"
            try:
                r = _get(f"{GAMMA}/events?slug={urllib.parse.quote(slug)}")
            except Exception:                        # noqa: BLE001
                continue
            if r:
                return r[0]
    return None


def polymarket_game(home_abbr, away_abbr, day, home_name=None):
    ev = _poly_event(home_abbr, away_abbr, day)
    if not ev:
        return {"ok": False, "note": f"no Polymarket game event for {away_abbr}@{home_abbr} {day}"}
    nick = str(home_name or "").split()[-1].lower() if home_name else None
    out = {"ok": False, "event": ev.get("slug")}
    sp, tl = [], []
    for m in ev.get("markets") or []:
        try:
            outs = json.loads(m.get("outcomes") or "[]")
            px = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
        except (ValueError, TypeError):
            continue
        kind = m.get("sportsMarketType")
        if kind == "moneyline" and len(outs) == 2 and len(px) == 2:
            i = next((k for k, o in enumerate(outs) if nick and o.lower().endswith(nick)), 1)
            out["home_win"], out["ok"] = round(px[i], 3), True
            out["volume"] = _f(m.get("volume"))
        elif kind == "spreads" and px:
            q = str(m.get("question") or "")
            try:
                fav, line = q.split("Spread:")[1].strip().rsplit("(", 1)
                line = float(line.strip(") "))
                sp.append((abs(px[0] - 0.5), {"team": fav.strip(), "line": line,
                                              "home_spread": line if nick and fav.strip().lower().endswith(nick) else -line}))
            except (IndexError, ValueError):
                pass
        elif kind == "totals" and px:
            try:
                tl.append((abs(px[0] - 0.5), float(str(m.get("question")).rsplit("O/U", 1)[1].strip())))
            except (IndexError, ValueError):
                pass
    # several alternate lines are listed: the main line is the one priced closest to 50/50
    if sp:
        out["spread_line"] = min(sp, key=lambda x: x[0])[1]
    if tl:
        out["total_line"] = min(tl, key=lambda x: x[0])[1]
    return out


def game_odds(pkt):
    """{'kalshi', 'polymarket', 'gap'} for this sim packet. Never raises."""
    ha, aa, day = pkt.get("home_abbr"), pkt.get("away_abbr"), pkt.get("date")
    res = {"for": "agent/owner only (never the coaches)"}
    for name, fn in (("kalshi", lambda: kalshi_game(ha, aa, day)),
                     ("polymarket", lambda: polymarket_game(ha, aa, day, pkt.get("home_name")))):
        try:
            res[name] = fn()
        except Exception as e:                       # noqa: BLE001
            res[name] = {"ok": False, "note": f"{type(e).__name__}: {e}"[:120]}
    sp = _f(pkt.get("win_prob_home"))
    gap = {}
    for name in ("kalshi", "polymarket"):
        mk = res[name]
        if mk.get("ok") and sp is not None and mk.get("home_win") is not None:
            gap[f"{name}_win_pp"] = round(100 * (sp - mk["home_win"]), 1)
    pm = res.get("polymarket") or {}
    if (pm.get("spread_line") or {}).get("home_spread") is not None and pkt.get("spread_home") is not None:
        gap["spread_pts"] = round(float(pkt["spread_home"]) - float(pm["spread_line"]["home_spread"]), 1)
    if pm.get("total_line") is not None and (pkt.get("total") or {}).get("mean") is not None:
        gap["total_pts"] = round(float(pkt["total"]["mean"]) - pm["total_line"], 1)
    res["gap"] = gap
    res["gap_note"] = "sim minus market: win in percentage points (home), spread/total in points"
    return res


def summary_line(odds, home_abbr):
    """'Market: Kalshi DET 48% | Polymarket DET 49%, O/U 222.5 | sim gap -2.1pp' or ''."""
    if not odds:
        return ""
    bits = []
    for name, lab in (("kalshi", "Kalshi"), ("polymarket", "Polymarket")):
        m = odds.get(name) or {}
        if m.get("ok"):
            s = f"{lab} {home_abbr} {m['home_win'] * 100:.0f}%"
            if name == "polymarket" and m.get("total_line"):
                s += f", O/U {m['total_line']}"
            if name == "polymarket" and (m.get("spread_line") or {}).get("home_spread") is not None:
                s += f", {home_abbr} {m['spread_line']['home_spread']:+.1f}"
            bits.append(s)
    if not bits:
        return ""
    g = odds.get("gap") or {}
    gp = ", ".join(f"{k.replace('_win_pp', '').replace('_pts', '')} {v:+.1f}" for k, v in g.items())
    return "Market: " + " | ".join(bits) + (f" | sim gap {gp}" if gp else "")
