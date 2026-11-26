r"""orders.py - the ONLY way Line Bookie sends an order.

PUBLIC BUILD (v1.0.2): NOTHING IS SENT WITHOUT THE OWNER'S YES FOR THAT TICKET.
  The agent suggests (box score, legs, combos, stake, prices) and asks the owner "Place this bet? yes/no". A yes
  is recorded with `python line_bookie.py confirm <id> --yes` (kalshi_client/confirm.py). Every money-moving write is checked again
  at the transport (client._req) and refused before any network call without a matching one-shot grant.

TWO PATHS:
  place(..., confirm=fn)      MENU orders. fn is the menu's confirm screen, which asks "Place this bet?" and calls confirm.owner_approve on a yes.
  place_agent(packet, confirm=None)
                              AGENT tickets. Without a live grant for this ticket it returns
                              {"ok": False, "awaiting_confirmation": True} and sends nothing. The scheduler,
                              order intake, the chair, retries and boot recovery never hold a grant, so they can
                              only queue tickets for you. `python line_bookie.py confirm <id> --yes` re-checks one
                              queued ticket and sends it once. agent_execution_enabled
                              (config\bookie_tunables.json, public default true) is a kill switch on top: false
                              refuses even an approved agent ticket.

RETRY IDEMPOTENCY: one client_order_id per ticket (uuid5 of the ticket id), kept across retries in
logs\kalshi\order_attempts.json. A write whose outcome is unknown (client.KalshiOutcomeUnknown: timeout, network
error, 5xx) is reconciled (orders by client_order_id, /historical/orders, fills by order_id, position vs the
pre-send baseline) before anything is resent. Landed -> success, never resent. Unconfirmable -> hard stop (reason
contains "reconcile failed"), never resent. A resend after a confirmed "nothing landed" needs a NEW confirmation.
A 'sending' row is written to agent_exec.jsonl before every POST and finalized after. recover_unfinished() runs at
boot: it only READS Kalshi to resolve sending / outcome_unknown / unknown / accepting rows and never sends.
Every menu ticket (confirmed, declined, refused, sent, error) goes to logs\kalshi\orders.jsonl.
LB_ORDERS_LOCK=1 refuses every write (used by tests)."""
import json
import os
import uuid
from datetime import datetime

from . import client
from . import confirm as _confirm


def _audit(row):
    client.LOG_DIR.mkdir(parents=True, exist_ok=True)
    row["ts"] = datetime.now().isoformat(timespec="seconds")
    with (client.LOG_DIR / "orders.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def ticket(ticker, side, price_cents, count, action="buy"):
    side, action = side.lower(), action.lower()
    if side not in ("yes", "no") or action not in ("buy", "sell"):
        raise ValueError("side must be yes/no, action buy/sell")
    price_cents, count = int(price_cents), int(count)
    if not 1 <= price_cents <= 99 or count < 1:
        raise ValueError("price 1-99c, count >= 1")
    return {"ticker": ticker, "side": side, "action": action, "count": count, "price_cents": price_cents,
            "cost_usd": round(price_cents * count / 100, 2), "client_order_id": str(uuid.uuid4())}


def _menu_key(coid):
    return f"menu:{coid}"


def _menu_prior(t):
    """Newest unresolved menu attempt with the same ticker/side/action/price/count (last 6 h), or None."""
    best = None
    cutoff = datetime.now().timestamp() - 6 * 3600
    for k, rec in _ledger_all().items():
        if not str(k).startswith("menu:") or rec.get("state") not in UNRESOLVED_STATES + ("clear",):
            continue
        if (rec.get("ticker"), rec.get("side"), rec.get("action"), rec.get("limit_price_cents"), rec.get("count")) != \
                (t["ticker"], t["side"], t["action"], t["price_cents"], t["count"]):
            continue
        try:
            if datetime.fromisoformat(str(rec.get("updated"))).timestamp() < cutoff:
                continue
        except ValueError:
            continue
        if best is None or str(rec.get("updated")) > str(best[1].get("updated")):
            best = (k, rec)
    return best


def place(ticker, side, price_cents, count, action="buy", confirm=None):
    """Menu order (keypress confirm required). 2026-11-13: an identical unresolved earlier menu ticket is
    reconciled first (landed -> not resent; unknown -> refused; clear -> its client_order_id is reused), and an
    outcome-unknown POST is reconciled before anything is reported."""
    t = ticket(ticker, side, price_cents, count, action)
    if os.environ.get("LB_ORDERS_LOCK") == "1":
        _audit(dict(t, outcome="refused_lock")); return {"ok": False, "reason": "orders locked (LB_ORDERS_LOCK=1)"}
    if not callable(confirm):
        _audit(dict(t, outcome="refused_no_confirm")); return {"ok": False, "reason": "no confirm prompt"}
    if confirm(t) is not True:
        _audit(dict(t, outcome="declined")); return {"ok": False, "reason": "declined"}
    if _confirm.PUBLIC_BUILD and not _confirm.active_grant():
        _audit(dict(t, outcome="refused_no_user_confirmation"))
        return {"ok": False, "reason": "not approved (public build: the owner must say yes to this ticket)"}
    pm = _menu_prior(t)
    if pm is not None:
        pkey, prec = pm
        rc = reconcile(pkey)
        if rc["landed"] is True:
            _ledger_put(pkey, state="landed", reconciled=rc["checked"])
            _audit(dict(t, outcome="prior_landed", prior_client_order_id=prec.get("client_order_id"), reconcile=rc))
            return {"ok": True, "order": rc.get("order") or {}, "reconciled": "landed",
                    "reason": "an identical earlier menu order already landed; not resent"}
        if rc["landed"] is None:
            _ledger_put(pkey, state="unknown", reconciled=rc["checked"])
            _audit(dict(t, outcome="prior_unknown", prior_client_order_id=prec.get("client_order_id"), reconcile=rc))
            return {"ok": False, "reason": f"an identical earlier menu order is unconfirmed; reconcile failed ({rc.get('error') or 'unconfirmed'}): not resending", "reconcile": rc}
        _ledger_put(pkey, state="clear", reconciled=rc["checked"])
        t["client_order_id"] = prec.get("client_order_id") or t["client_order_id"]   # same order, same id
    body = {"ticker": t["ticker"], "side": t["side"], "action": t["action"], "count": t["count"],
            "type": "limit", "client_order_id": t["client_order_id"], f"{t['side']}_price": t["price_cents"]}
    if t["action"] == "buy":                                 # 2026-10-28 move cash to the market's engine first
        f = _fund(t["ticker"], t["price_cents"], t["count"], ref=t["client_order_id"])
        if not f.get("ok"):
            _audit(dict(t, outcome="refused_funding", funding=f)); return {"ok": False, "reason": f.get("reason"), "funding": f}
    mkey = _menu_key(t["client_order_id"])
    prev = ledger_get(mkey) or {}
    bl = prev.get("baseline_position")
    if bl is None:
        bl = _baseline(t["ticker"])
    _ledger_put(mkey, kind="single", source="menu", ticker=t["ticker"], side=t["side"], action=t["action"],
                client_order_id=t["client_order_id"], limit_price_cents=t["price_cents"], count=t["count"],
                baseline_position=bl, state="sending", pid=os.getpid(), attempts=int(prev.get("attempts") or 0) + 1)
    _audit(dict(t, outcome="sending"))
    try:
        r = client.post("/portfolio/orders", body)
        o = r.get("order", {})
        _ledger_put(mkey, state="landed", order_id=o.get("order_id"))
        _audit(dict(t, outcome="sent", order_id=o.get("order_id"), status=o.get("status")))
        return {"ok": True, "order": o}
    except client.KalshiOutcomeUnknown as e:
        _ledger_put(mkey, state="outcome_unknown", last_error=str(e))
        rc = reconcile(mkey)
        if rc["landed"] is True:
            _ledger_put(mkey, state="landed", reconciled=rc["checked"])
            _audit(dict(t, outcome="reconciled_landed", error=str(e), reconcile=rc))
            return {"ok": True, "order": rc.get("order") or {}, "reconciled": "landed"}
        if rc["landed"] is None:
            _ledger_put(mkey, state="unknown", reconciled=rc["checked"])
            _audit(dict(t, outcome="reconcile_failed", error=str(e), reconcile=rc))
            return {"ok": False, "reason": f"{e}; reconcile failed ({rc.get('error') or 'unconfirmed'}): not resending", "reconcile": rc}
        _ledger_put(mkey, state="clear", reconciled=rc["checked"])
        _audit(dict(t, outcome="reconciled_clear", error=str(e), reconcile=rc))
        return {"ok": False, "reason": f"{e}; reconciled: nothing landed (safe to retry; the same ticket keeps its client_order_id)", "reconciled": "clear"}
    except client.KalshiError as e:
        _ledger_put(mkey, state="rejected", last_error=str(e))
        _audit(dict(t, outcome="error", error=str(e))); return {"ok": False, "reason": str(e)}


def cancel(order_id, confirm=None):
    if not callable(confirm) or confirm({"cancel": order_id, "order_id": order_id, "action": "cancel"}) is not True:
        return {"ok": False, "reason": "declined"}
    if _confirm.PUBLIC_BUILD and not _confirm.active_grant():
        return {"ok": False, "reason": "not approved (public build)"}
    client.delete(f"/portfolio/orders/{order_id}")
    _audit({"cancel": order_id, "outcome": "sent"})
    return {"ok": True}


# ---- agent execution path (kill-switch gated, no keypress) -------------------------------------
from pathlib import Path as _P
import threading as _threading
import time as _time

TUNABLES = _P(__file__).resolve().parents[1] / "config" / "bookie_tunables.json"
COID_NS = uuid.UUID("5b0f6a52-7c1e-4d2a-9a3b-6c2b1e0d4f11")   # fixed: same packet id -> same client_order_id, forever
RECONCILE_WAIT_S = float(os.environ.get("LB_RECONCILE_WAIT_S", "2"))
RECONCILE_MAX_PAGES = 5
UNRESOLVED_STATES = ("sending", "outcome_unknown", "unknown", "accepting")
_LEDGER_LOCK = _threading.Lock()


def agent_enabled():
    """Kill switch. BOM-safe read (utf-8-sig, 2026-11-13: a stray BOM made json fail -> silently refused)."""
    if os.environ.get("LB_ORDERS_LOCK") == "1":
        return False
    try:
        t = json.loads(TUNABLES.read_text(encoding="utf-8-sig"))
        v = t.get("agent_execution_enabled")
        return (v.get("value") if isinstance(v, dict) else v) is True
    except (OSError, ValueError) as e:
        client.log(f"kill switch unreadable ({type(e).__name__}): treating as off")
        return False


def _fund(ticker, price_cents, count, ref=None, dry=False):
    from . import funding
    return funding.ensure_funds(ticker, price_cents, count, dry=dry, ref=ref)


def _quote_ticker(quote_id):
    try:
        q = client._req("GET", f"/communications/quotes/{quote_id}") or {}
        q = q.get("quote", q)
        return q.get("market_ticker") or q.get("ticker")
    except client.KalshiError:
        return None


def _agent_log(row):
    d = client._kalshi_log_dir()
    d.mkdir(parents=True, exist_ok=True)
    row["ts"] = datetime.now().isoformat(timespec="seconds")
    with (d / "agent_exec.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


# ---- client_order_id + attempt ledger (retry idempotency) ----------------------------------------
def client_order_id_for(packet_id, kind="single"):
    """One client_order_id per request, stable across retries and restarts. No packet id -> random (menu)."""
    if not packet_id:
        return str(uuid.uuid4())
    return str(uuid.uuid5(COID_NS, f"line_bookie:{kind}:{packet_id}"))


def _ledger_path():
    return client._kalshi_log_dir() / "order_attempts.json"


def _ledger_all():
    try:
        return json.loads(_ledger_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def ledger_get(packet_id):
    return _ledger_all().get(str(packet_id)) if packet_id else None


def _ledger_put(packet_id, **kw):
    """Atomic read-modify-write (tmp + os.replace). Keeps the last 2000 packets."""
    if not packet_id:
        return {}
    with _LEDGER_LOCK:
        d = _ledger_all()
        rec = dict(d.get(str(packet_id)) or {})
        for k, v in kw.items():
            if k in ("quote_ids", "combos", "rfq_ids") and v:
                rec[k] = list(dict.fromkeys(list(rec.get(k) or []) + list(v)))
            else:
                rec[k] = v
        rec["updated"] = datetime.now().isoformat(timespec="seconds")
        d[str(packet_id)] = rec
        if len(d) > 2000:
            for k in sorted(d, key=lambda x: str(d[x].get("updated") or ""))[:len(d) - 2000]:
                d.pop(k, None)
        p = _ledger_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, p)
        return rec


def _position(ticker):
    """Signed position on one ticker (contracts). Raises KalshiError on a failed read."""
    d = client.get("/portfolio/positions", {"ticker": ticker, "count_filter": "position", "limit": 50})
    for x in d.get("market_positions") or []:
        if x.get("ticker") == ticker:
            try:
                return float(x.get("position_fp") if x.get("position_fp") not in (None, "") else x.get("position") or 0)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


def _baseline(ticker):
    try:
        return _position(ticker)
    except client.KalshiError as e:
        client.log(f"baseline position read failed for {ticker}: {e}")
        return None


def _paged(path, params, key, max_pages=None):
    """Read every page (cursor) of a list endpoint, up to RECONCILE_MAX_PAGES. Raises KalshiError on a failed read."""
    rows, cur = [], None
    for _ in range(int(max_pages or RECONCILE_MAX_PAGES)):
        q = dict(params)
        if cur:
            q["cursor"] = cur
        d = client.get(path, q) or {}
        rows += list(d.get(key) or [])
        cur = d.get("cursor")
        if not cur:
            break
    return rows


def reconcile(packet_id):
    """Did an earlier send for this packet land? Never sends anything.
    Returns {"landed": True|False|None, "order": {...}|None, "checked": [...], "error": str|None}.
    True = found by client_order_id / fill / accepted quote / position moved. False = every read came back
    and nothing landed. None = could not tell (a read failed, or a position moved without a matching order)."""
    rec = ledger_get(packet_id) or {}
    out = {"landed": False, "order": None, "checked": [], "error": None}
    if not rec:
        out["checked"].append("no_prior_attempt")
        return out
    if RECONCILE_WAIT_S > 0:
        _time.sleep(RECONCILE_WAIT_S)          # let an in-flight order surface before reading
    try:
        if rec.get("kind") == "combo":
            for qid in rec.get("quote_ids") or []:
                q = client._req("GET", f"/communications/quotes/{qid}") or {}
                q = q.get("quote", q)
                st = str(q.get("status") or "").lower()
                out["checked"].append(f"quote {qid}: {st or '?'}")
                if st in ("accepted", "executed", "confirmed", "filled"):
                    out.update(landed=True, order={"quote_id": qid, "status": st, "market_ticker": q.get("market_ticker")})
                    return out
            for tk in rec.get("combos") or []:
                base = (rec.get("baselines") or {}).get(tk)
                cur = _position(tk)
                out["checked"].append(f"position {tk}: {cur} (baseline {base})")
                if base is None and cur:
                    out["landed"] = None
                    out["error"] = f"combo position {tk} held and no baseline to compare"
                elif base is not None and abs(cur) > abs(base) + 1e-9:
                    out.update(landed=True, order={"combo": tk, "position": cur, "baseline": base})
                    return out
            return out
        tk, coid = rec.get("ticker"), rec.get("client_order_id")
        orders_ = _paged("/portfolio/orders", {"ticker": tk, "limit": 200}, "orders")
        mine = [o for o in orders_ if o.get("client_order_id") == coid]
        out["checked"].append(f"orders {tk}: {len(orders_)} read, {len(mine)} match client_order_id")
        if mine:
            out.update(landed=True, order=mine[0])
            return out
        # 2026-11-13: executed / canceled orders past Kalshi's historical cutoff only show in /historical/orders
        hist = _paged("/historical/orders", {"ticker": tk, "limit": 200}, "orders")
        hm = [o for o in hist if o.get("client_order_id") == coid]
        out["checked"].append(f"historical orders {tk}: {len(hist)} read, {len(hm)} match client_order_id")
        if hm:
            out.update(landed=True, order=dict(hm[0], from_historical=True))
            return out
        # fills rows carry no client_order_id: match on the order_id of an order that matched (ledger order_id)
        oids = {o.get("order_id") for o in mine + hm if o.get("order_id")}
        if rec.get("order_id"):
            oids.add(rec.get("order_id"))
        if oids:
            fills_ = _paged("/portfolio/fills", {"ticker": tk, "limit": 200}, "fills")
            fm = [f for f in fills_ if f.get("order_id") in oids]
            out["checked"].append(f"fills {tk}: {len(fills_)} read, {len(fm)} match order_id {sorted(oids)}")
            if fm:
                out.update(landed=True, order={"order_id": fm[0].get("order_id"), "status": "executed", "ticker": tk, "from_fill": True})
                return out
        else:
            out["checked"].append(f"fills {tk}: skipped (no order_id known to match fills on)")
        base = rec.get("baseline_position")
        cur = _position(tk)
        out["checked"].append(f"position {tk}: {cur} (baseline {base})")
        if base is None:
            if cur:
                out["landed"] = None
                out["error"] = "position held and no baseline to compare; cannot prove nothing landed"
        elif abs(cur - base) > 1e-9:
            out["landed"] = None
            out["error"] = f"position moved {base} -> {cur} with no matching client_order_id"
        return out
    except client.KalshiError as e:
        out.update(landed=None, error=f"reconcile read failed: {e}")
        return out


def _reconcile_result(p, base, why):
    """Run reconcile and turn it into a place_agent result. Logged either way."""
    pid = p.get("packet_id")
    rc = reconcile(pid)
    if rc["landed"] is True:
        _ledger_put(pid, state="landed", reconciled=rc["checked"])
        _agent_log(dict(base, outcome="reconciled_landed", why=why, reconcile=rc))
        o = dict(rc.get("order") or {})
        if o.get("status") not in ("resting", "executed"):
            o.setdefault("status", "resting" if o.get("remaining_count") else "executed")
        return {"ok": True, "order": o, "reconciled": "landed"}
    if rc["landed"] is None:
        _ledger_put(pid, state="unknown", reconciled=rc["checked"])
        _agent_log(dict(base, outcome="reconcile_failed", why=why, reconcile=rc))
        return {"ok": False, "reason": f"{why}; reconcile failed ({rc.get('error') or 'unconfirmed'}): not resending", "reconcile": rc}
    _ledger_put(pid, state="clear", reconciled=rc["checked"])
    _agent_log(dict(base, outcome="reconciled_clear", why=why, reconcile=rc))
    return None


def _norm(p):
    """Accept the v2 skill field names (limit_price_cents, count) and the older ones (max_price_cents, qty)."""
    p = dict(p)
    p.setdefault("packet_id", p.get("id"))
    p.setdefault("max_price_cents", p.get("limit_price_cents"))
    p.setdefault("qty", p.get("count"))
    if not p.get("kind"):
        p["kind"] = "combo" if p.get("legs") else "single"
    return p


def validate_packet(p):
    """Returns an error string or None. Packet fields:
    single: decision='BET', ticker, side, limit_price_cents, count, packet_id
    combo:  decision='BET', legs=[{market_ticker,event_ticker,side}], side, limit_price_cents, count, collection,
            packet_id, quote_wait_s (optional, default 20)"""
    k = p.get("kind")
    if k not in ("single", "combo"):
        return "kind must be single or combo"
    if p.get("side") not in ("yes", "no"):
        return "side must be yes/no"
    try:
        if not 1 <= int(p["max_price_cents"]) <= 99 or int(p["qty"]) < 1:
            return "max_price_cents 1-99 and qty >= 1"
    except (KeyError, ValueError, TypeError):
        return "max_price_cents and qty required"
    if k == "single" and not p.get("ticker"):
        return "ticker required"
    if k == "combo" and (len(p.get("legs") or []) < 2 or any(not (l.get("market_ticker") and l.get("event_ticker")) for l in p["legs"])):
        return "combo needs >= 2 legs with market_ticker + event_ticker"
    return None


def _prior_needs_reconcile(rec):
    return bool(rec) and rec.get("state") in ("sending", "outcome_unknown", "unknown", "clear", "accepting")


def agent_ticket(p):
    """The ticket the user is asked to confirm for an agent packet (also what the grant is bound to)."""
    p = _norm(p)
    return {"packet_id": p.get("packet_id"), "id": p.get("packet_id"), "kind": p.get("kind"), "ticker": p.get("ticker"),
            "legs": p.get("legs"), "side": p.get("side"), "action": "buy", "max_price_cents": p.get("max_price_cents"),
            "qty": p.get("qty"), "joint_p": p.get("joint_p"), "quote_id": p.get("quote_id")}


def _grant_covers(p):
    g = _confirm.active_grant()
    if not g:
        return False
    fp, want = g["fp"], _confirm.fingerprint(agent_ticket(p))
    return all(fp[k] == want[k] for k in ("id", "ticker", "legs", "side", "count", "price_cents"))


def place_agent(p, confirm=None):
    """Place an agent ticket. PUBLIC BUILD: only with the user's confirmation for THIS ticket (a live grant from
    confirm.owner_approve after the owner said yes, or confirm(ticket) returning True here). Otherwise nothing is sent
    and the result is {"ok": False, "awaiting_confirmation": True}. Refused when agent_execution_enabled is false.
    Idempotent per packet id: a retry first reconciles any earlier attempt and never double-sends."""
    p = _norm(p)
    if p.get("decision") not in (None, "BET"):
        _agent_log({"packet_id": p.get("packet_id"), "outcome": "skipped_pass"}); return {"ok": False, "reason": "decision is not BET"}
    base = {"packet_id": p.get("packet_id"), "kind": p.get("kind"), "side": p.get("side"),
            "max_price_cents": p.get("max_price_cents"), "qty": p.get("qty"), "ticker": p.get("ticker"),
            "legs": p.get("legs"), "source": p.get("source")}
    err = validate_packet(p)
    if err:
        _agent_log(dict(base, outcome="invalid", error=err)); return {"ok": False, "reason": err}
    if not agent_enabled():
        _agent_log(dict(base, outcome="refused_kill_switch")); return {"ok": False, "reason": "agent_execution_enabled is false", "kill_switch": True}
    if _confirm.PUBLIC_BUILD and not _grant_covers(p):
        if not (callable(confirm) and confirm(agent_ticket(p)) is True and _grant_covers(p)):
            _confirm.revoke()
            _agent_log(dict(base, outcome="awaiting_confirmation"))
            return {"ok": False, "awaiting_confirmation": True,
                    "reason": "awaiting your confirmation (public build: run `python line_bookie.py confirm`)"}
    pid = p.get("packet_id")
    prior = ledger_get(pid)
    if prior and prior.get("state") == "landed":
        _agent_log(dict(base, outcome="duplicate_suppressed", prior=prior.get("client_order_id") or prior.get("quote_ids")))
        return {"ok": True, "order": {"status": "resting", "client_order_id": prior.get("client_order_id"), "duplicate_suppressed": True}, "reconciled": "already_landed"}
    if _prior_needs_reconcile(prior):
        r = _reconcile_result(p, base, f"retry of {pid} (prior state {prior.get('state')})")
        if r is not None:
            return r
    attempts = int((prior or {}).get("attempts") or 0) + 1
    try:
        if p["kind"] == "single":
            coid = client_order_id_for(pid, "single")
            body = {"ticker": p["ticker"], "side": p["side"], "action": "buy", "count": int(p["qty"]), "type": "limit",
                    "client_order_id": coid, f"{p['side']}_price": int(p["max_price_cents"])}
            f = _fund(p["ticker"], int(p["max_price_cents"]), int(p["qty"]), ref=pid)
            if not f.get("ok"):
                _agent_log(dict(base, outcome="refused_funding", funding=f)); return {"ok": False, "reason": f.get("reason"), "funding": f}
            if f.get("transfers"):
                _agent_log(dict(base, outcome="funded", funding=f))
            bl = (prior or {}).get("baseline_position")
            if bl is None:
                bl = _baseline(p["ticker"])
            _ledger_put(pid, kind="single", ticker=p["ticker"], side=p["side"], client_order_id=coid, attempts=attempts,
                        state="sending", baseline_position=bl, limit_price_cents=int(p["max_price_cents"]), count=int(p["qty"]),
                        pid=os.getpid())
            _agent_log(dict(base, outcome="sending", client_order_id=coid, attempt=attempts))   # write-ahead row
            try:
                o = client.post("/portfolio/orders", body).get("order", {})
            except client.KalshiOutcomeUnknown as e:
                _ledger_put(pid, state="outcome_unknown", last_error=str(e))
                _agent_log(dict(base, outcome="outcome_unknown", client_order_id=coid, error=str(e)))
                r = _reconcile_result(p, base, str(e))
                if r is not None:
                    return r
                return {"ok": False, "reason": f"{e}; reconciled: nothing landed (safe to retry)", "reconciled": "clear"}
            except client.KalshiError as e:
                _ledger_put(pid, state="rejected")
                _agent_log(dict(base, outcome="rejected", client_order_id=coid, error=str(e)))
                raise
            _ledger_put(pid, state="landed", order_id=o.get("order_id"))
            _agent_log(dict(base, outcome="sent", order_id=o.get("order_id"), status=o.get("status"), client_order_id=coid, attempt=attempts))
            return {"ok": True, "order": o, "funding": f if f.get("transfers") else None}
        from . import combos
        if p.get("quote_id"):                                    # quote already in hand (packet writer RFQ'd it)
            try:
                qtk = _quote_ticker(p["quote_id"]) or p["legs"][0]["market_ticker"]
                f = _fund(qtk, int(p["max_price_cents"]), int(p["qty"]), ref=pid)
                if not f.get("ok"):
                    _agent_log(dict(base, outcome="refused_funding", funding=f)); return {"ok": False, "reason": f.get("reason"), "funding": f}
                bl = _baseline(qtk)
                _ledger_put(pid, kind="combo", attempts=attempts, state="accepting", quote_ids=[p["quote_id"]], combos=[qtk],
                            baselines=dict((prior or {}).get("baselines") or {}, **{qtk: bl}), pid=os.getpid())
                _agent_log(dict(base, outcome="sending", quote_id=p["quote_id"], attempt=attempts))   # write-ahead row
                try:
                    combos._accept_quote_only(p["quote_id"], p["side"])
                except client.KalshiOutcomeUnknown as e:
                    _ledger_put(pid, state="outcome_unknown", last_error=str(e))
                    _agent_log(dict(base, outcome="outcome_unknown", quote_id=p["quote_id"], error=str(e)))
                    r = _reconcile_result(p, base, str(e))
                    if r is not None:
                        return r
                    return {"ok": False, "reason": f"{e}; reconciled: nothing landed (safe to retry)", "reconciled": "clear"}
                _ledger_put(pid, state="landed")
                _agent_log(dict(base, outcome="accepted", quote_id=p["quote_id"], joint_p=p.get("joint_p")))
                return {"ok": True, "quote_id": p["quote_id"], "funding": f if f.get("transfers") else None}
            except client.KalshiOutcomeUnknown:
                raise
            except client.KalshiError as e:                      # expired / gone -> re-quote from legs below
                _ledger_put(pid, state="clear")
                _agent_log(dict(base, outcome="quote_stale_requoting", quote_id=p["quote_id"], error=str(e)))
        c = combos.create(p["legs"], p.get("collection"))
        tk = c.get("market_ticker")
        rid = combos.request_quote(tk, int(p["qty"]))
        best, waited = None, 0
        while waited < int(p.get("quote_wait_s", 20)):
            best = combos.best_quote(rid, p["side"])
            if best and best["price"] * 100 <= int(p["max_price_cents"]):
                break
            _time.sleep(2); waited += 2
        if not best or best["price"] * 100 > int(p["max_price_cents"]):
            try:
                combos.cancel_rfq(rid)
            except client.KalshiError as e:
                client.log(f"cancel_rfq {rid} failed: {e}")
            _agent_log(dict(base, outcome="no_quote_at_price", combo=tk, rfq_id=rid, best=best and best["price"]))
            return {"ok": False, "reason": "no quote at or under max price", "combo": tk}
        f = _fund(tk, int(p["max_price_cents"]), int(p["qty"]), ref=pid)
        if not f.get("ok"):
            try:
                combos.cancel_rfq(rid)
            except client.KalshiError as e:
                client.log(f"cancel_rfq {rid} failed: {e}")
            _agent_log(dict(base, outcome="refused_funding", combo=tk, funding=f)); return {"ok": False, "reason": f.get("reason"), "funding": f}
        bl = (((prior or {}).get("baselines") or {}).get(tk))
        if bl is None:
            bl = _baseline(tk)
        _ledger_put(pid, kind="combo", attempts=attempts, state="accepting", quote_ids=[best["quote_id"]], rfq_ids=[rid], combos=[tk],
                    baselines=dict((ledger_get(pid) or {}).get("baselines") or {}, **{tk: bl}), pid=os.getpid())
        _agent_log(dict(base, outcome="sending", combo=tk, rfq_id=rid, quote_id=best["quote_id"], attempt=attempts))   # write-ahead row
        try:
            combos._accept(rid, best["quote_id"], p["side"], "agent")
        except client.KalshiOutcomeUnknown as e:
            _ledger_put(pid, state="outcome_unknown", last_error=str(e))
            _agent_log(dict(base, outcome="outcome_unknown", combo=tk, rfq_id=rid, quote_id=best["quote_id"], error=str(e)))
            r = _reconcile_result(p, base, str(e))
            if r is not None:
                return r
            return {"ok": False, "reason": f"{e}; reconciled: nothing landed (safe to retry)", "reconciled": "clear", "combo": tk}
        _ledger_put(pid, state="landed")
        _agent_log(dict(base, outcome="accepted", combo=tk, rfq_id=rid, quote_id=best["quote_id"], price=best["price"]))
        return {"ok": True, "combo": tk, "price": best["price"], "funding": f if f.get("transfers") else None}
    except client.KalshiOutcomeUnknown as e:
        _ledger_put(pid, state="outcome_unknown", last_error=str(e))
        _agent_log(dict(base, outcome="outcome_unknown", error=str(e)))
        r = _reconcile_result(p, base, str(e))
        return r if r is not None else {"ok": False, "reason": f"{e}; reconciled: nothing landed (safe to retry)", "reconciled": "clear"}
    except client.KalshiError as e:
        _agent_log(dict(base, outcome="error", error=str(e))); return {"ok": False, "reason": str(e)}


agent_execute = place_agent      # alias


def _pid_alive(pid):
    """True when pid is a running process (unknown -> True, never take over a live sender)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil
        if not psutil.pid_exists(pid):
            return False
        try:                    # a recycled pid that is not a python Line Bookie process is not the sender
            cmd = " ".join(psutil.Process(pid).cmdline()).lower()
        except Exception:
            return True
        return "python" in cmd and any(k in cmd for k in ("line_bookie", "bookie", "cadence", "agent", "kalshi"))
    except ImportError:
        pass
    except Exception:
        return True
    if os.name == "nt":
        return True             # no psutil on Windows: cannot tell, assume alive
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def recover_unfinished(skip_own=False):
    """Boot recovery (2026-11-13). Reconcile every sending / outcome_unknown / unknown / accepting row in
    order_attempts.json whose sender process is gone. Never sends anything.
    Landed -> state landed (never resent). Nothing landed -> state clear (the normal bounded retry may resend with
    the same client_order_id). Could not tell -> state unknown (refused until a human checks Kalshi).
    Returns {"checked": n, "landed": [...], "clear": [...], "unknown": [{"packet_id", "error"}...], "skipped_live": [...]}."""
    out = {"checked": 0, "landed": [], "clear": [], "unknown": [], "skipped_live": []}
    for key, rec in list(_ledger_all().items()):
        if (rec or {}).get("state") not in UNRESOLVED_STATES:
            continue
        owner = rec.get("pid")
        try:
            own = int(owner) == os.getpid()
        except (TypeError, ValueError):
            own = False
        # at boot a row stamped with OUR pid is a recycled pid from a dead process: reconcile it (skip_own=False)
        if (own and skip_own) or (owner and not own and _pid_alive(owner)):
            out["skipped_live"].append(key)
            continue
        out["checked"] += 1
        try:
            rc = reconcile(key)
        except Exception as e:                 # reconcile never raises on Kalshi errors; anything else = unknown
            rc = {"landed": None, "checked": [], "error": f"{type(e).__name__}: {e}"}
        base = {"packet_id": key, "kind": rec.get("kind"), "ticker": rec.get("ticker"), "source": rec.get("source") or "boot_recovery"}
        if rc.get("landed") is True:
            o = rc.get("order") or {}
            _ledger_put(key, state="landed", reconciled=rc.get("checked"), order_id=o.get("order_id") or rec.get("order_id"), recovered_at_boot=True)
            _agent_log(dict(base, outcome="boot_reconciled_landed", prior_state=rec.get("state"), reconcile=rc))
            out["landed"].append(key)
        elif rc.get("landed") is False:
            _ledger_put(key, state="clear", reconciled=rc.get("checked"), recovered_at_boot=True)
            _agent_log(dict(base, outcome="boot_reconciled_clear", prior_state=rec.get("state"), reconcile=rc))
            out["clear"].append(key)
        else:
            _ledger_put(key, state="unknown", reconciled=rc.get("checked"), last_error=rc.get("error"), recovered_at_boot=True)
            _agent_log(dict(base, outcome="boot_reconcile_failed", prior_state=rec.get("state"), reconcile=rc))
            out["unknown"].append({"packet_id": key, "error": rc.get("error") or "unconfirmed", "client_order_id": rec.get("client_order_id"), "ticker": rec.get("ticker")})
    return out
