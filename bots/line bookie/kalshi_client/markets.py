"""markets.py - market reads + price helpers (ported from the OG _mkt_* helpers)."""
from datetime import datetime, timezone

from . import client


def by_series(series, status="open", limit=100):
    return client.get("/markets", {"series_ticker": series, "status": status, "limit": limit}).get("markets", [])


def events(series, status="open", limit=50):
    return client.get("/events", {"series_ticker": series, "status": status, "limit": limit,
                                  "with_nested_markets": "true"}).get("events", [])


def market(ticker):
    return client.get(f"/markets/{ticker}").get("market", {})


def orderbook(ticker):
    return client.get(f"/markets/{ticker}/orderbook")


def _px(m, k):
    for key in (k + "_dollars", k):
        v = m.get(key)
        if v not in (None, ""):
            v = float(v)
            return round(v * 100) if key.endswith("_dollars") else int(v)
    return None


def yes_bid(m): return _px(m, "yes_bid")
def yes_ask(m): return _px(m, "yes_ask")
def no_bid(m): return _px(m, "no_bid")
def no_ask(m): return _px(m, "no_ask")
def last(m): return _px(m, "last_price")


def hours_to_close(m):
    t = m.get("close_time") or m.get("expiration_time")
    if not t:
        return None
    dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    return (dt - datetime.now(timezone.utc)).total_seconds() / 3600


# Kalshi series per lane (sports only get coached; weather is coachless)
LANE_SERIES = {
    "nba": ["KXNBAGAME", "KXNBASPREAD", "KXNBATOTAL"],
    "soccer": ["KXEPLGAME", "KXLALIGAGAME", "KXSERIEAGAME", "KXBUNDESLIGAGAME", "KXLIGUE1GAME", "KXMLSGAME", "KXUCLGAME"],
    "weather": ["KXHIGHNY", "KXHIGHCHI", "KXHIGHMIA", "KXHIGHLAX", "KXHIGHAUS", "KXHIGHDEN", "KXHIGHPHIL"],
}
