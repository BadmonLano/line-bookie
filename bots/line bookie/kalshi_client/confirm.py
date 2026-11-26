r"""confirm.py - the public build's per-ticket owner approval gate (v1.0.2).

PUBLIC BUILD RULE: Line Bookie never writes to Kalshi (order, amend, decrease, cancel, sell/close, combo create,
RFQ, quote accept, cash move) unless the owner approved THAT ticket. The agent suggests (box score, legs, combos,
stake, prices), shows the ticket to the owner in chat and asks "Place this bet? yes/no". Only after an explicit yes
does it run `python line_bookie.py confirm <ticket_id> --yes`.

How it works
  1. Tickets wait in comms/pending. Nothing is written to Kalshi while a ticket is parked.
  2. `confirm <id> --yes` (or a yes at the menu's "Place this bet? yes/no" prompt) calls owner_approve(ticket),
     which issues a one-shot GRANT bound to this thread and to the ticket's fingerprint (ticker or legs, side,
     count, max price, ticket id). The grant expires after GRANT_TTL_S seconds.
  3. kalshi_client.client._req calls check_write() before every Kalshi write. No matching live grant ->
     ConfirmationRequired is raised BEFORE any network call, so nothing was sent.
  4. The grant is consumed by the first order or quote accept it covers. A retry, a re-price or a second ticket
     needs a new approval.

There is no config flag, env var or tunable that turns the gate off. agent_execution_enabled stays a kill switch
on top of it (false = refuse even approved agent tickets).
"""
import threading
import time

PUBLIC_BUILD = True          # hard-coded for the public repo; not read from config or env
GRANT_TTL_S = 180
_local = threading.local()


class ConfirmationRequired(Exception):
    """Raised before any network call when a Kalshi write has no matching owner approval."""


def fingerprint(t):
    """Stable, comparable summary of a ticket (single, combo, sell/close, amend, cancel, quote)."""
    t = dict(t or {})
    legs = t.get("legs") or []
    lt = tuple(sorted(str((l or {}).get("market_ticker") or (l or {}).get("ticker") or "") for l in legs if isinstance(l, dict)))
    price = t.get("price_cents", t.get("max_price_cents", t.get("limit_price_cents")))
    count = t.get("count", t.get("qty"))
    tk = str(t.get("ticker") or t.get("combo_ticker") or "")
    if not tk and len(lt) == 1:
        tk = lt[0]                                 # a single written as legs:[{ticker}] still binds the ticker
    return {
        "id": str(t.get("packet_id") or t.get("id") or t.get("client_order_id") or ""),
        "ticker": tk,
        "legs": lt,
        "side": str(t.get("side") or "").lower(),
        "action": str(t.get("action") or "buy").lower().split(" ")[0],
        "count": int(count) if str(count or "").strip().lstrip("-").isdigit() else None,
        "price_cents": int(price) if str(price or "").strip().lstrip("-").isdigit() else None,
        "kind": str(t.get("kind") or ("combo" if len(lt) > 1 else "single")),
        "order_id": str(t.get("order_id") or t.get("cancel") or ""),
    }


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
    for i, l in enumerate(fp["legs"] if len(fp["legs"]) > 1 else ()):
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


def owner_approve(t, source="owner_yes"):
    """The owner said yes to THIS ticket (confirm <id> --yes, or yes at the menu prompt). Issues the one-shot grant.
    Always True; the caller decides when a yes was given. Approval is per ticket and single-use."""
    _issue(t, source)
    return True


def ask_yes_no(t, input_fn=None, out=None):
    """Menu path: show the ticket and ask "Place this bet? yes/no". Only "y" or "yes" approves."""
    out = out or print
    out("=" * 60)
    out("  LIVE KALSHI WRITE - YOUR APPROVAL IS REQUIRED")
    out(render(t))
    out("=" * 60)
    try:
        typed = (input_fn or input)("  Place this bet? yes/no: ")
    except (EOFError, KeyboardInterrupt):
        return False
    if str(typed or "").strip().lower() not in ("y", "yes"):
        out("  not approved: not sent.")
        return False
    return owner_approve(t, "menu_yes")


_GATED_PREFIXES = ("/portfolio/orders", "/portfolio/events/orders", "/portfolio/intra_exchange_instance_transfer")
# Combo create, RFQ create and RFQ cancel: writes to the account that move no money on their own. They need an approved
# ticket too, but they do not use up its grant (the order or quote accept that follows does).
_SOFT_PREFIXES = ("/multivariate_event_collections/", "/communications/rfqs")


def is_gated(method, path):
    m = str(method).upper()
    p = str(path or "")
    if m in ("POST", "PUT", "DELETE") and p.startswith(_GATED_PREFIXES):
        return True
    if m == "PUT" and p.endswith("/accept") and p.startswith("/communications/"):
        return True
    if m in ("POST", "PUT", "DELETE") and p.startswith(_SOFT_PREFIXES):
        return True
    return False


def _is_soft(method, path):
    p = str(path or "")
    return p.startswith(_SOFT_PREFIXES) and not p.endswith("/accept")


def check_write(method, path, body=None):
    """Called by client._req before every write. Raises ConfirmationRequired (nothing sent) unless a live grant from
    an owner approval covers this write. Order / accept writes consume the grant."""
    if not is_gated(method, path):
        return None
    g = active_grant()
    if not g:
        raise ConfirmationRequired(f"{method} {path} refused: the owner has not approved this ticket (public build, nothing sent)")
    if _is_soft(method, path):
        return g                                   # combo create / RFQ inside an approved ticket; not an order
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
