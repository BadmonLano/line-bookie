r"""combos.py - Kalshi combos (multivariate event collections + RFQ quotes). 2026-10-26.

    collections()                          open combo collections (sports: KXMVESPORTSMULTIGAMEEXTENDED-R)
    sports_collection()                    the multi-game sports collection ticker
    create(legs, collection=None)          legs = [{"market_ticker", "event_ticker", "side"}] -> combo market
                                           (uses Kalshi's weekly creation cap of 5000; read-only otherwise)
    request_quote(combo_ticker, contracts) -> rfq_id     (an RFQ is a request, not a trade)
    quotes(rfq_id)                         quotes makers sent back
    cancel_rfq(rfq_id)
    accept(rfq_id, quote_id, side, confirm=fn)   menu path: needs the red Y confirm
Agent path (no keypress, kill-switch gated): orders.agent_execute_combo(packet).
Every create / RFQ / accept is logged to logs\kalshi\combos.jsonl."""
import json
import os
from datetime import datetime

from . import client

SPORTS = "KXMVESPORTSMULTIGAMEEXTENDED-R"


def _audit(row):
    client.LOG_DIR.mkdir(parents=True, exist_ok=True)
    row["ts"] = datetime.now().isoformat(timespec="seconds")
    with (client.LOG_DIR / "combos.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def collections(status="open"):
    return client.get("/multivariate_event_collections", {"status": status, "limit": 200}).get("multivariate_contracts", [])


def collection(ticker):
    d = client.get(f"/multivariate_event_collections/{ticker}")
    return d.get("multivariate_contract") or d


def sports_collection():
    for c in collections():
        if c.get("collection_ticker", "").startswith("KXMVESPORTSMULTIGAME"):
            return c["collection_ticker"]
    return SPORTS


def create(legs, collection=None):
    """Create/resolve the combo market for these legs. Returns {'market_ticker','event_ticker','market'}."""
    col = collection or sports_collection()
    body = {"selected_markets": [{"market_ticker": l["market_ticker"], "event_ticker": l["event_ticker"],
                                  "side": l.get("side", "yes")} for l in legs], "with_market_payload": True}
    try:
        r = client.post(f"/multivariate_event_collections/{col}", body)
    except client.KalshiError as e:
        _audit({"op": "create", "collection": col, "legs": body["selected_markets"], "error": str(e)}); raise
    _audit({"op": "create", "collection": col, "legs": body["selected_markets"], "combo": r.get("market_ticker")})
    return r


def request_quote(combo_ticker, contracts=1, rest_remainder=False):
    if os.environ.get("LB_ORDERS_LOCK") == "1" and os.environ.get("LB_ALLOW_RFQ") != "1":
        return None
    r = client.post("/communications/rfqs", {"market_ticker": combo_ticker, "contracts": int(contracts),
                                              "rest_remainder": bool(rest_remainder)})
    rid = r.get("id") or r.get("rfq_id")
    _audit({"op": "rfq", "combo": combo_ticker, "contracts": contracts, "rfq_id": rid})
    return rid


_COMMS_ID = None  # Kalshi now requires rfq_creator_user_id on GET quotes (fix 2026-10-30)


def quotes(rfq_id):
    global _COMMS_ID
    if not _COMMS_ID:
        _r = client.get(f"/communications/rfqs/{rfq_id}") or {}
        _COMMS_ID = (_r.get("rfq") or _r).get("creator_user_id")
    d = client.get("/communications/quotes", {"rfq_id": rfq_id, "rfq_creator_user_id": _COMMS_ID, "limit": 100})
    return d.get("quotes", [])


def best_quote(rfq_id, side="yes"):
    """Cheapest price to BUY `side`: a maker's no_bid is our yes price (1 - no_bid), and vice versa."""
    best = None
    for q in quotes(rfq_id):
        if q.get("status") not in (None, "open", "active"):
            continue
        other = float(q.get("no_bid_dollars") or q.get("no_bid") or 0) if side == "yes" else float(q.get("yes_bid_dollars") or q.get("yes_bid") or 0)
        if other <= 0:
            continue
        price = round(1 - other, 4)
        if best is None or price < best["price"]:
            best = {"quote_id": q.get("id") or q.get("quote_id"), "price": price, "raw": q}
    return best


def cancel_rfq(rfq_id):
    client.delete(f"/communications/rfqs/{rfq_id}")
    _audit({"op": "cancel_rfq", "rfq_id": rfq_id})


def _kalshi_side(buy_side):
    """FIX 2026-10-30 (chair): Kalshi's accepted_side names the MAKER's bid we hit. Accepting "yes" hits the
    maker's yes_bid, so the maker buys YES and WE get NO at 1 - yes_bid (Oct 30 19:12: accepted "yes" -> filled
    NO x3 @ 90.1c / 88.3c). To BUY `buy_side` we accept the opposite side, which matches best_quote's pricing
    (our YES price = 1 - no_bid)."""
    return "no" if str(buy_side).lower() == "yes" else "yes"


def _accept(rfq_id, quote_id, side, origin):
    r = client.put(f"/communications/rfqs/{rfq_id}/quotes/{quote_id}/accept", {"accepted_side": _kalshi_side(side)})
    _audit({"op": "accept", "origin": origin, "rfq_id": rfq_id, "quote_id": quote_id, "side": side,
            "accepted_side": _kalshi_side(side)})
    return r


def accept(rfq_id, quote_id, side, price, contracts, combo_ticker, confirm=None):
    """MENU path. confirm(ticket) must return True (the red Y screen)."""
    t = {"ticker": combo_ticker, "side": side, "action": "buy (accept quote)", "count": int(contracts),
         "price_cents": round(float(price) * 100), "cost_usd": round(float(price) * int(contracts), 2)}
    if os.environ.get("LB_ORDERS_LOCK") == "1":
        _audit(dict(t, op="accept", outcome="refused_lock")); return {"ok": False, "reason": "orders locked"}
    if not callable(confirm) or confirm(t) is not True:
        _audit(dict(t, op="accept", outcome="declined")); return {"ok": False, "reason": "declined"}
    try:
        _accept(rfq_id, quote_id, side, "menu"); return {"ok": True}
    except client.KalshiError as e:
        return {"ok": False, "reason": str(e)}


def _accept_quote_only(quote_id, side):
    """Accept by quote id alone (packets carry quote_id, not rfq_id). Agent path only, kill-switch gated upstream."""
    r = client.put(f"/communications/quotes/{quote_id}/accept", {"accepted_side": _kalshi_side(side)})
    _audit({"op": "accept", "origin": "agent", "quote_id": quote_id, "side": side, "accepted_side": _kalshi_side(side)})
    return r
