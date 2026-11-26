r"""confirm.py - the public build's per-ticket confirmation gate (v1.0.0).

PUBLIC BUILD RULE: Line Bookie never places, amends, sells, closes or accepts anything on Kalshi unless the user
confirmed THAT ticket at the keyboard. The agent suggests (box score, legs, combos, stake, prices); the user says yes.

How it works
  1. human_confirm(ticket) shows the ticket and asks the user to type a short random code printed on screen.
     It only works on an interactive terminal (sys.stdin.isatty()). A piped / scheduled / agent-run process can
     never confirm, so the scheduler (cadence), order intake, the chair, retries and boot recovery cannot send.
  2. A correct code issues a one-shot GRANT bound to this thread and to the ticket's fingerprint
     (ticker or legs, side, count, max price, ticket id). It expires after GRANT_TTL_S seconds.
  3. kalshi_client.client._req calls check_write() before every money-moving write (order create / amend /
     decrease / cancel, combo quote accept, cash transfers). No matching live grant -> ConfirmationRequired is
     raised BEFORE any network call, so the outcome is never "unknown": nothing was sent.
  4. The grant is consumed by the first order or accept it covers. A retry, a re-price, or a second ticket needs
     a new confirmation.

There is no config flag, env var or tunable that turns this off. agent_execution_enabled stays a kill switch on
top of it (false = refuse even confirmed agent tickets).
"""
import os
import secrets
import sys
import threading
import time

PUBLIC_BUILD = True          # hard-coded for the public repo; not read from config or env
GRANT_TTL_S = 180
_local = threading.local()
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class ConfirmationRequired(Exception):
    """Raised before any network call when a money-moving write has no matching user confirmation."""


def fingerprint(t):
    """Stable, comparable summary of a ticket (single, combo, sell/close, amend, cancel)."""
    t = dict(t or {})
    legs = t.get("legs") or []
    lt = tuple(sorted(str((l or {}).get("market_ticker") or (l or {}).get("ticker") or "") for l in legs if isinstance(l, dict)))
    price = t.get("price_cents", t.get("max_price_cents", t.get("limit_price_cents")))
    count = t.get("count", t.get("qty"))
    return {
        "id": str(t.get("packet_id") or t.get("id") or t.get("client_order_id") or ""),
        "ticker": str(t.get("ticker") or t.get("combo_ticker") or ""),
        "legs": lt,
        "side": str(t.get("side") or "").lower(),
        "action": str(t.get("action") or "buy").lower().split(" ")[0],
        "count": int(count) if str(count or "").strip().lstrip("-").isdigit() else None,
        "price_cents": int(price) if str(price or "").strip().lstrip("-").isdigit() else None,
        "kind": str(t.get("kind") or ("combo" if lt else "single")),
        "order_id": str(t.get("order_id") or t.get("cancel") or ""),
    }


def _interactive():
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _issue(t, source):
    _local.grant = {"fp": fingerprint(t), "ticket": dict(t), "at": time.time(), "uses": 0, "source": source}
    return _local.grant


def revoke():
    _local.grant = None


def active_grant():
    g = getattr(_local, "grant", None)
    if not g:
        return None
    if time.time() - g["at"] > GRANT_TTL_S:
        _local.grant = None
        return None
    return g


def render(t):
    fp = fingerprint(t)
    rows = [("Ticket", fp["id"] or "-"), ("Kind", fp["kind"]), ("Action", fp["action"].upper()), ("Side", fp["side"].upper() or "-")]
    if fp["ticker"]:
        rows.append(("Ticker", fp["ticker"]))
    for i, l in enumerate(fp["legs"]):
        rows.append((f"Leg {i + 1}", l))
    if fp["price_cents"] is not None:
        rows.append(("Max price" if fp["action"] == "buy" else "Price", f"{fp['price_cents']}c"))
    if fp["count"] is not None:
        rows.append(("Contracts", str(fp["count"])))
    if fp["price_cents"] is not None and fp["count"] is not None:
        rows.append(("Max cost", f"${fp['price_cents'] * fp['count'] / 100:.2f}"))
    if fp["order_id"]:
        rows.append(("Order id", fp["order_id"]))
    for k in ("reason", "stake_usd", "edge_c", "joint_p", "sim_p"):
        if t.get(k) is not None:
            rows.append((k, str(t.get(k))))
    return "\n".join(f"  {a:<11} {b}" for a, b in rows)


def human_confirm(t, input_fn=None, out=None, code=None):
    """Ask the user at the keyboard. True only when an interactive user types the code shown. Issues the grant.
    input_fn/out/code are for tests; input_fn is only honored on an interactive terminal."""
    out = out or print
    if not _interactive():
        out("Line Bookie: this ticket needs your confirmation at an interactive terminal; not sent.")
        return False
    code = code or "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    out("=" * 60)
    out("  LIVE KALSHI ORDER - YOUR CONFIRMATION IS REQUIRED")
    out(render(t))
    out(f"  Type {code} and press Enter to send. Anything else cancels.")
    out("=" * 60)
    try:
        typed = (input_fn or input)("  confirm code: ")
    except (EOFError, KeyboardInterrupt):
        return False
    if str(typed or "").strip().upper() != code:
        out("  cancelled: not sent.")
        return False
    _issue(t, "human_confirm")
    return True


_GATED_PREFIXES = ("/portfolio/orders", "/portfolio/events/orders", "/portfolio/intra_exchange_instance_transfer")


def is_gated(method, path):
    m = str(method).upper()
    p = str(path or "")
    if m in ("POST", "PUT", "DELETE") and p.startswith(_GATED_PREFIXES):
        return True
    if m == "PUT" and p.endswith("/accept") and p.startswith("/communications/"):
        return True
    return False


def check_write(method, path, body=None):
    """Called by client._req before every write. Raises ConfirmationRequired (nothing sent) unless a live grant
    from human_confirm covers this write. Order / accept writes consume the grant."""
    if not is_gated(method, path):
        return None
    g = active_grant()
    if not g:
        raise ConfirmationRequired(f"{method} {path} refused: no user confirmation for this ticket (public build, nothing sent)")
    fp = g["fp"]
    p = str(path)
    if p.startswith("/portfolio/intra_exchange_instance_transfer"):
        return g                                   # cash move inside a confirmed ticket; not an order
    b = body if isinstance(body, dict) else {}
    if p.endswith("/accept"):
        if fp["action"] != "buy":
            raise ConfirmationRequired(f"{path} refused: the confirmed ticket is not a buy")
    elif str(method).upper() == "DELETE" or p.endswith("/decrease") or p.endswith("/amend"):
        oid = p.rstrip("/").split("/")[-1] if str(method).upper() == "DELETE" else p.rstrip("/").split("/")[-2]
        if fp["order_id"] and fp["order_id"] != oid:
            raise ConfirmationRequired(f"{path} refused: confirmed order id {fp['order_id']} != {oid}")
    else:
        tk = str(b.get("ticker") or "")
        if fp["ticker"] and tk and tk != fp["ticker"]:
            raise ConfirmationRequired(f"order refused: ticker {tk} is not the confirmed {fp['ticker']}")
        n = b.get("count")
        try:
            n = int(float(n)) if n is not None else None
        except (TypeError, ValueError):
            n = None
        if fp["count"] is not None and n is not None and n > fp["count"]:
            raise ConfirmationRequired(f"order refused: count {n} is over the confirmed {fp['count']}")
        sd = str(b.get("side") or "")
        if sd in ("yes", "no") and fp["side"] in ("yes", "no") and sd != fp["side"]:
            raise ConfirmationRequired(f"order refused: side {sd} is not the confirmed {fp['side']}")
        pc = b.get(f"{sd}_price") if sd else None
        if pc is not None and fp["price_cents"] is not None:
            act = str(b.get("action") or "buy")
            if act == "buy" and int(pc) > fp["price_cents"]:
                raise ConfirmationRequired(f"order refused: price {pc}c is over the confirmed {fp['price_cents']}c")
            if act == "sell" and int(pc) < fp["price_cents"]:
                raise ConfirmationRequired(f"order refused: sell price {pc}c is under the confirmed {fp['price_cents']}c")
    g["uses"] += 1
    _local.grant = None                            # one write per confirmation
    return g
